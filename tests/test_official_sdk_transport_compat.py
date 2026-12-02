"""Official-SDK observer controls. In-memory sockets only; no TWS acquisition."""
from importlib import import_module, metadata
import json
import threading

import pytest

pytestmark = pytest.mark.skipif(metadata.version('ibapi') != '10.50.2', reason='official SDK profile')


def proto_frame(message_id, name, **values):
    from ibapi import comm
    message = getattr(import_module('ibapi.protobuf.' + name + '_pb2'), name)(**values)
    return comm.make_msg_proto(message_id + 200, message.SerializeToString())


class MemorySocket:
    def __init__(self):
        self.sent, self.chunks = [], []
        self.closed = False
    def send(self, data, *args, **kwargs):
        self.sent.append(bytes(data))
        return len(data)
    def recv(self, size, *args, **kwargs):
        return self.chunks.pop(0) if self.chunks else b''
    def close(self):
        self.closed = True


@pytest.fixture
def prepare(monkeypatch, tmp_path):
    from ibapi import client as sdk, comm
    from ibapi.wrapper import EWrapper
    from ibapi.connection import Connection
    from src.ibkr.quote_diagnostics import QuoteDiagnostics
    from src.ibkr.transport_diagnostic import TransportDiagnostic
    created = []
    class Client(sdk.EClient, EWrapper):
        def __init__(self):
            sdk.EClient.__init__(self, self)
            self._quote_trace = QuoteDiagnostics(71)
            self._stop_event = threading.Event()
            self._thread = None
            self.events = []
        def _run_loop(self):
            return sdk.EClient.run(self)
        def tickPrice(self, request, tick, value, attributes):
            self.events.append(('price', request, tick))
            self._quote_trace.callback(request, 'tickPrice', 'accepted', owner='MARKET_DATA', tick_type=tick)
        def tickSize(self, request, tick, value):
            self.events.append(('size', request, tick))
            self._quote_trace.callback(request, 'tickSize', 'accepted', owner='MARKET_DATA', tick_type=tick)
        def marketDataType(self, request, returned):
            self.events.append(('type', request, returned))
            self._quote_trace.callback(request, 'marketDataType', 'accepted', owner='MARKET_DATA', returned_type=returned)
        def tickSnapshotEnd(self, request):
            self.events.append(('end', request))
            self._quote_trace.callback(request, 'tickSnapshotEnd', 'accepted', owner='MARKET_DATA')
        def openOrderEnd(self):
            self.events.append(('orders_end',))
        def error(self, request, error_time, code, text, advanced_json=''):
            self.events.append(('error', request, code))
    def factory(profile='quotes', server_version=219, quote_request_limit=1, *, native=False):
        if native:
            from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
            monkeypatch.setenv('IBKR_ORDER_ID_STATE_PATH', str(tmp_path / 'order-id.json'))
            client = IbkrClient('127.0.0.1', 7497, 71, 5, 'LIVE', True)
        else:
            client = Client()
        raw = MemorySocket()
        monkeypatch.setattr(Connection, 'connect', lambda connection: setattr(connection, 'socket', raw))
        owner = TransportDiagnostic(client, profile=profile, quote_request_limit=quote_request_limit)
        original = (sdk.Connection, sdk.decoder.Decoder, sdk.reader.EReader, comm.read_msg)
        owner.__enter__()
        client.conn = sdk.Connection('unused', 0)
        client.conn.connect()
        client.serverVersion_ = server_version
        client.setConnState(sdk.EClient.CONNECTED)
        client.decoder = sdk.decoder.Decoder(client, server_version)
        created.append((client, owner, original))
        return client, owner, raw
    yield factory
    for client, owner, original in reversed(created):
        client.disconnect()
        owner.close()
        assert (sdk.Connection, sdk.decoder.Decoder, sdk.reader.EReader, comm.read_msg) == original
        assert 'put' not in vars(client.msg_queue) and '_emit' not in vars(client._quote_trace)


def quote_contract():
    from ibapi.contract import Contract
    contract = Contract()
    contract.conId, contract.symbol, contract.secType = 123, 'SYNTH', 'STK'
    contract.exchange, contract.primaryExchange, contract.currency = 'SMART', 'NASDAQ', 'USD'
    return contract


def request_quote(client, request_id=41, *, register=True):
    contract = quote_contract()
    if register:
        client._quote_trace.start(request_id, contract, 'LIVE', '', True, False, [])
    client.reqMktData(request_id, contract, '', True, False, [])
    return contract


def drain(client, raw, payload):
    from ibapi import client as sdk
    raw.chunks = [payload[:2], payload[2:7], payload[7:], b'']
    reader = sdk.reader.EReader(client.conn, client.msg_queue)
    reader.start()
    reader.join(2)
    assert not reader.is_alive()
    client._run_loop()


def dispatch_proto_frames(client, pending):
    from ibapi import comm

    while pending:
        _, body, pending = comm.read_msg(pending)
        client.msg_queue.put(body)
        queued = client.msg_queue.get_nowait()
        message_id = int.from_bytes(queued[:4], 'big') - 200
        client.decoder.processProtoBuf(queued[4:], message_id)


def test_actual_protobuf_send_reader_queue_decoder_and_callbacks(prepare):
    client, owner, raw = prepare()
    contract = request_quote(client)
    assert len(raw.sent) == 1
    # Compare the observed bytes with an untouched SDK sender, not a second
    # serializer or an observer-generated frame. No socket is opened.
    from ibapi.client import EClient
    from ibapi.wrapper import EWrapper
    from types import SimpleNamespace
    baseline = EClient(EWrapper())
    direct = []
    baseline.conn = SimpleNamespace(isConnected=lambda: True, sendMsg=direct.append)
    baseline.serverVersion_ = 219
    baseline.setConnState(EClient.CONNECTED)
    baseline.reqMktData(41, contract, '', True, False, [])
    assert direct == raw.sent
    serialized = next(row for row in owner.records if row['event'] == 'serialized_quote')
    assert serialized['schema_verified'] and serialized['fields']['request_id'] == '41'
    assert serialized['fields']['snapshot'] == '1' and serialized['fields']['regulatory_snapshot'] == '0'
    assert serialized['bytes'] == len(raw.sent[0])
    data = b''.join([
        proto_frame(58, 'MarketDataType', reqId=41, marketDataType=1),
        proto_frame(1, 'TickPrice', reqId=41, tickType=4, price=4.051234, size='0.5', attrMask=0),
        proto_frame(2, 'TickSize', reqId=41, tickType=8, size='1000000.25'),
        proto_frame(57, 'TickSnapshotEnd', reqId=41),
    ])
    drain(client, raw, data)
    assert ('end', 41) in client.events and ('size', 41, 8) in client.events
    assert owner.counters['decoder_entry'] == owner.counters['decoder_return'] == 4
    assert owner.counters['queue_put'] == owner.counters['queue_get'] == 4
    assert owner.counters['quote_socket_calls'] == owner.counters['serialized_quotes_verified'] == 1
    assert owner.counters['quote_send_requested'] == owner.counters['quote_send_returned'] == len(raw.sent[0])
    owner.close()
    snapshot = owner.snapshot()
    assert snapshot['coverage_verified'] and snapshot['absence_claims_valid']
    from src.ibkr.sdk_profile import OFFICIAL_SDK_SOURCE_SHA256
    assert snapshot['source_hashes']['official_sdk_source_tree'] == OFFICIAL_SDK_SOURCE_SHA256
    text = json.dumps(snapshot)
    assert '4.051234' not in text and '1000000.25' not in text
    assert '"size":' not in text and '"price":' not in text


def test_two_sequential_snapshots_preserve_bounded_transport_coverage(prepare):
    client, owner, raw = prepare(quote_request_limit=2)
    for request_id in (41, 42):
        request_quote(client, request_id)
        pending = b''.join([
            proto_frame(58, 'MarketDataType', reqId=request_id, marketDataType=1),
            proto_frame(1, 'TickPrice', reqId=request_id, tickType=4, price=4.051234, size='0.5', attrMask=0),
            proto_frame(2, 'TickSize', reqId=request_id, tickType=8, size='1000000.25'),
            proto_frame(57, 'TickSnapshotEnd', reqId=request_id),
        ])
        # Keep the same memory connection across both requests while exercising
        # the SDK framing, queue hooks, and real decoder for each quote.
        dispatch_proto_frames(client, pending)
        assert ('end', request_id) in client.events
        assert ('size', request_id, 8) in client.events
        client._quote_trace.finish(request_id, 'snapshot_end')
        client._quote_trace.cleanup(request_id, 'NOT_SENT_ALREADY_COMPLETE',
                                    active=False, ticker_present=False, event_present=False)

    client.disconnect()
    owner.close()
    observation = owner.snapshot()
    assert observation['coverage_verified'], observation['counters']
    assert not observation['absence_claims_valid']
    assert observation['target_request_id'] == 41
    assert observation['target_request_ids'] == [41, 42]
    assert observation['coverage_scope'] != 'single_target_lifecycle_with_aggregate_stages'
    counts = observation['counters']
    assert counts['serialized_quotes_verified'] == counts['quote_socket_calls'] == len(raw.sent) == 2
    assert counts['queue_put'] == counts['queue_get'] == counts['decoder_entry'] == counts['decoder_return'] == 8
    assert counts['records_dropped'] == 0
    for request_id in (41, 42):
        stages = {row['event'] for row in observation['records'] if row.get('request_id') == request_id}
        assert {'serialized_quote', 'socket_send', 'frame_progress', 'queue_put', 'queue_get',
                'decoder_entry', 'decoder_return', 'wrapper_completion', 'wrapper_cleanup'} <= stages
    evidence = json.dumps(observation)
    assert '4.051234' not in evidence and '1000000.25' not in evidence


def test_native_live_stream_keeps_transport_bounded_and_cancels_once(prepare):
    from ibapi import comm
    from ibapi.common import PROTOBUF_MSG_ID
    from ibapi.message import OUT
    from ibapi.protobuf.CancelMarketData_pb2 import CancelMarketData

    client, owner, raw = prepare(quote_request_limit=2, native=True)
    ticker = client.reqMktData(quote_contract(), snapshot=False)
    request_id = ticker.reqId
    updates = 96
    dispatch_proto_frames(client, b''.join((
        proto_frame(58, 'MarketDataType', reqId=request_id, marketDataType=1),
        *(proto_frame(1, 'TickPrice', reqId=request_id, tickType=tick, price=4.051234,
                      size='0.5', attrMask=0) for tick in (1, 2, 9)),
    )))
    for update in range(updates):
        dispatch_proto_frames(client, b''.join((
            proto_frame(1, 'TickPrice', reqId=request_id, tickType=4, price=4.051234,
                        size='0.5', attrMask=0),
            proto_frame(46, 'TickString', reqId=request_id, tickType=45, value=str(1796230800 + update)),
            proto_frame(2, 'TickSize', reqId=request_id, tickType=8, size='1000000.25'),
        )))
    assert ticker.marketDataTypeConfirmed and ticker.marketDataType == 1
    assert ticker.volumeTickType == 8 and ticker.timestampInput['tick_type'] == 45
    assert not ticker.snapshotEnd

    client.record_quote_completion(request_id, 'stream_fresh_sample')
    client.cancelMktData(request_id)
    assert request_id not in client._active_market_req_ids
    assert request_id not in client._ticker_by_req_id and request_id not in client._market_events
    assert request_id not in client._request_type_by_req_id
    request = client._quote_trace.requests[request_id]
    for tick in (4, 8, 45):
        assert request['tick_counts'][f'{tick}:accepted'] == updates
    assert request['cleanup'] == {
        'cancel_outcome': 'SDK_CANCEL_RETURNED_NOT_BROKER_ACK',
        'active_after': False,
        'ticker_present_after': False,
        'event_present_after': False,
        'broker_cancel_acknowledged': False,
    }

    client.disconnect()
    owner.close()
    observation = owner.snapshot()
    assert len(raw.sent) == 2  # One stream acquisition and its local cancellation.
    size, body, remaining = comm.read_msg(raw.sent[1])
    assert not remaining and size == len(body)
    assert int.from_bytes(body[:4], 'big') == OUT.CANCEL_MKT_DATA + PROTOBUF_MSG_ID
    assert CancelMarketData.FromString(body[4:]).reqId == request_id

    assert observation['coverage_verified'], observation['counters']
    assert observation['target_request_ids'] == [request_id]
    counters = observation['counters']
    assert counters['quote_socket_calls'] == counters['serialized_quotes_verified'] == 1
    assert counters['decoder_entry'] == counters['decoder_return'] == 3 * updates + 4
    assert counters['records_dropped'] == 0
    assert len(observation['records']) < 64
    serialized = next(row for row in observation['records'] if row['event'] == 'serialized_quote')
    assert serialized['fields']['snapshot'] == serialized['fields']['regulatory_snapshot'] == '0'
    evidence = json.dumps(observation)
    assert '4.051234' not in evidence and '1000000.25' not in evidence


@pytest.mark.parametrize('invalid_sequence', [
    'overlap', 'missing_cleanup', 'missing_completion', 'unclean_retirement', 'unknown_retirement',
    'reused_id', 'third_request',
])
def test_bounded_snapshot_retry_refuses_unverified_lifecycles(prepare, invalid_sequence):
    client, owner, raw = prepare(quote_request_limit=2)
    request_quote(client, 41)
    if invalid_sequence not in ('overlap', 'missing_completion'):
        client._quote_trace.finish(41, 'snapshot_end')
    if invalid_sequence not in ('overlap', 'missing_cleanup'):
        active_after = {'unclean_retirement': True, 'unknown_retirement': None}.get(invalid_sequence, False)
        client._quote_trace.cleanup(41, 'NOT_SENT_ALREADY_COMPLETE', active=active_after,
                                    ticker_present=False, event_present=False)
    request_quote(client, 41 if invalid_sequence == 'reused_id' else 42)
    if invalid_sequence == 'third_request':
        client._quote_trace.finish(42, 'snapshot_end')
        client._quote_trace.cleanup(42, 'NOT_SENT_ALREADY_COMPLETE',
                                    active=False, ticker_present=False, event_present=False)
        request_quote(client, 43)

    client.disconnect()
    owner.close()
    observation = owner.snapshot()
    assert not observation['coverage_verified'] and not observation['absence_claims_valid']
    assert observation['target_request_ids'] == ([41, 42] if invalid_sequence == 'third_request' else [41])
    assert len(raw.sent) == (3 if invalid_sequence == 'third_request' else 2)


def test_bounded_snapshot_retry_cannot_cover_a_quote_without_wrapper_registration(prepare):
    client, owner, raw = prepare(quote_request_limit=2)
    request_quote(client, register=False)
    client.disconnect()
    owner.close()
    observation = owner.snapshot()
    assert observation['target_request_ids'] == []
    assert observation['counters']['serialized_quotes_verified'] == len(raw.sent) == 1
    assert not observation['coverage_verified'] and not observation['absence_claims_valid']


def test_modern_sdk_legacy_decoder_branch_is_observed_without_replacing_dispatch(prepare):
    from ibapi import comm
    client, owner, raw = prepare(server_version=190)
    request_quote(client)
    wire = next(row for row in owner.records if row['event'] == 'serialized_quote')
    assert wire['schema_verified'] and wire['bytes'] == len(raw.sent[0])
    client.decoder.interpret([b'1', b'41', b'1'], 58)
    client.decoder.interpret([b'1', b'41'], 57)
    assert ('type', 41, 1) in client.events and ('end', 41) in client.events
    assert owner.counters['decoder_entry'] == owner.counters['decoder_return'] == 2
    assert owner.counters['hook_errors'] == 0


def test_modern_binary_nonprotobuf_frame_uses_physical_size(prepare):
    from ibapi import comm
    client, owner, raw = prepare(server_version=201)
    # Market-data protobuf starts at206, so201 still serializes legacy fields
    # under the modern raw-int message-ID envelope.
    request_quote(client)
    wire = next(row for row in owner.records if row['event'] == 'serialized_quote')
    assert wire['schema_verified'] and wire['bytes'] == len(raw.sent[0])
    assert int.from_bytes(raw.sent[0][4:8], 'big') == 1
    assert owner.counters['serialized_quotes_verified'] == 1


def test_unknown_or_malformed_protobuf_invalidates_coverage_without_private_text(prepare):
    from src.ibkr.transport_diagnostic import _modern_message
    client, owner, raw = prepare()
    request_quote(client)
    valid = proto_frame(57, 'TickSnapshotEnd', reqId=41)[4:]
    unknown = valid + b'\xf8\x07\x01'  # Unknown field127, not a guessed supported schema.
    facts = owner._facts(unknown)
    assert facts['schema_known'] is False
    assert owner.counters['unverified_quote_schema'] == 1
    invalid = owner._facts((257).to_bytes(4, 'big') + b'PRIVATE_BROKER_ACCOUNT_PRICE')
    assert invalid['schema_known'] is False
    assert _modern_message((999).to_bytes(4, 'big') + b'PRIVATE_BROKER_ACCOUNT_PRICE') == {'kind': 'OTHER'}
    client.disconnect(); owner.close()
    assert not owner.snapshot()['coverage_verified']
    assert 'PRIVATE' not in json.dumps(owner.snapshot())


def test_actual_protobuf_order_end_coverage_and_error_code_position(prepare):
    client, owner, raw = prepare(profile='final-orders')
    client.reqAllOpenOrders()
    assert len(raw.sent) == 1
    assert owner.counters['order_serialized'] == owner.counters['order_socket_calls'] == 1
    data = b''.join([
        proto_frame(4, 'ErrorMessage', id=-1, errorTime=1234567890, errorCode=2104,
                    errorMsg='PRIVATE_ACCOUNT_ORDER_ERROR'),
        proto_frame(53, 'OpenOrdersEnd'),
    ])
    drain(client, raw, data)
    owner.close()
    result = owner.snapshot()
    assert result['coverage_verified'] and result['absence_claims_valid']
    assert result['end_last_positive_stage'] == 'end_callback'
    assert result['counters']['reader_start'] == result['counters']['reader_exit'] == 1
    assert result['counters']['loop_start'] == result['counters']['loop_exit'] == 1
    identity = next(row for row in result['records'] if row['event'] == 'sdk_identity')
    assert identity['sdk_distribution'] == '10.50.2' and identity['sdk_source_count'] == 235
    error = next(row for row in result['records'] if row['event'] == 'error_callback')
    assert error['error_code'] == 2104  # errorTime must never be mistaken for code.
    assert 'PRIVATE' not in json.dumps(result) and '1234567890' not in json.dumps(result)


def test_unknown_outgoing_protobuf_fields_do_not_verify_serialization(prepare):
    client, owner, raw = prepare()
    request_quote(client)
    body = raw.sent[0][8:] + b'\xf8\x07\x01'
    assert owner._wire_proto(body, 1, len(body) + 8) is None
    assert owner.counters['unverified_quote_schema'] == 1
    client.disconnect(); owner.close()
    assert not owner.snapshot()['coverage_verified']
