"""Offline control of the SPY LIVE stream using native quote ownership."""
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract

from scripts.certification import quote_transport_diagnostic as diagnostic
from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.core.acquisition import AcquisitionCancelled, acquisition_scope
from src.ibkr.mutation_audit import snapshot


@pytest.fixture
def stream(monkeypatch):
    contract = Contract()
    contract.symbol, contract.secType, contract.currency = "SPY", "STK", "USD"
    contract.conId, contract.exchange, contract.primaryExchange = 123, "SMART", "ARCA"
    contract.localSymbol, contract.tradingClass = "SPY", "SPY"
    client = IbkrClient("127.0.0.1", 7497, 71, 0.01, "LIVE", True)
    client.clientId = 71
    client.serverVersion_ = 190
    client.managedAccounts("DUK123456")
    state = SimpleNamespace(client=client, contract=contract, connected=True, stop=False,
                            now=0.0, qualified=[], requests=[], cancels=[], wire_cancels=[], evidence={})
    state.deliver = lambda client, req: None
    cancel_owned = client.cancelMktData

    def resolve(symbol):
        state.qualified.append(symbol)
        return SimpleNamespace(contract=contract)

    def send(owner, req, contract, generic_ticks, snapshot, regulatory_snapshot, options):
        state.requests.append((owner, req, contract, generic_ticks, snapshot, regulatory_snapshot, options))
        state.deliver(owner, req)

    def wait_on_update(timeout=0):
        assert timeout > 0
        state.now += timeout
        return False

    def cancel(req):
        state.cancels.append(req)
        return cancel_owned(req)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected connection, market-data fallback, or order mutation")

    monkeypatch.setattr(client, "isConnected", lambda: state.connected)
    monkeypatch.setattr(client, "resolve_contract", resolve)
    monkeypatch.setattr(client, "waitOnUpdate", wait_on_update)
    monkeypatch.setattr(client, "cancelMktData", cancel)
    monkeypatch.setattr(diagnostic.time, "monotonic", lambda: state.now)
    monkeypatch.setattr(EClient, "reqMktData", send)
    monkeypatch.setattr(EClient, "cancelMktData", lambda owner, req: state.wire_cancels.append((owner, req)))
    for action in ("connect", "reqHistoricalData", "reqScannerData", "reqManagedAccts",
                   "reqAllOpenOrders", "submit_order", "placeOrder", "cancelOrder", "reqGlobalCancel"):
        monkeypatch.setattr(client, action, forbidden)
    return state


def assert_one_owned_request_and_cancel(stream, *, wire_cancel=True):
    assert stream.qualified == ["SPY"]
    assert len(stream.requests) == 1
    owner, req, contract, ticks, is_snapshot, regulatory, options = stream.requests[0]
    assert owner is stream.client
    assert (contract.symbol, contract.conId, contract.secType, contract.currency,
            contract.exchange, contract.primaryExchange) == ("SPY", 123, "STK", "USD", "SMART", "ARCA")
    assert (ticks, is_snapshot, regulatory, options) == ("", False, False, [])
    assert stream.cancels == [req]
    assert stream.wire_cancels == ([(stream.client, req)] if wire_cancel else [])
    row = stream.client._quote_trace.requests[req]
    assert row["requested_type"] == 1 and not row["snapshot"]
    assert row["cleanup"]["cancel_outcome"] == (
        "SDK_CANCEL_RETURNED_NOT_BROKER_ACK" if wire_cancel else "NOT_SENT_ALREADY_COMPLETE")
    assert not stream.client._active_market_req_ids
    assert not stream.client._market_events
    assert not stream.client._ticker_by_req_id
    return row


def test_stream_accepts_live_tick_8_from_same_native_owner(stream):
    def deliver(client, req):
        client.marketDataType(req, 1)
        client.tickSize(req, 8, Decimal("1800042"))

    stream.deliver = deliver
    before = snapshot()
    result = diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    row = assert_one_owned_request_and_cancel(stream)
    assert row["callbacks"] == {"marketDataType:accepted": 1, "tickSize:accepted": 1}
    assert row["tick_counts"] == {"8:accepted": 1}
    assert row["returned_type"] == 1
    assert row["completion"] == "live_tick8_observed"
    assert result == stream.evidence["acquisition.json"]
    assert result["stream_volume_status"] == "LIVE_TICK8_OBSERVED"
    assert result["request_mode"] == "STREAMING"
    assert result["PAPER_READY"] is False
    assert "approved_dataset" not in result
    quote, = result["quotes"]
    assert quote["symbol"] == "SPY" and quote["request_id"] == stream.requests[0][1]
    assert quote["requested_type"] == quote["returned_type"] == "LIVE"
    assert quote["snapshot_complete"] is False
    assert quote["volume_tick_type"] == 8 and quote["volume_value_usable"] is True
    assert snapshot() == before
    assert "DUK123456" not in json.dumps(stream.evidence)


@pytest.mark.parametrize(
    "event, status",
    [
        ("no_callbacks", "LIVE_STREAM_TYPE_UNCONFIRMED"),
        ("other_request", "LIVE_TICK8_NOT_OBSERVED"),
        ("unconfirmed", "LIVE_STREAM_TYPE_UNCONFIRMED"),
        ("mixed_volume_types", "LIVE_STREAM_TYPE_UNCONFIRMED"),
        ("invalid_tick_8_value", "LIVE_TICK8_VALUE_UNUSABLE"),
        ("unset_volume", "LIVE_TICK8_VALUE_UNUSABLE"),
        ("broker_error", "LIVE_STREAM_BROKER_ERROR"),
    ],
)
def test_stream_without_qualifying_tick_returns_bounded_diagnostic(stream, event, status):
    def deliver(client, req):
        if event == "other_request":
            client.marketDataType(req, 1)
            client.tickSize(req + 1, 8, Decimal("1800042"))
        elif event == "unconfirmed":
            client.tickSize(req, 8, Decimal("1800042"))
        elif event == "mixed_volume_types":
            client.marketDataType(req, 1)
            client.tickSize(req, 74, Decimal("1800041"))
            client.tickSize(req, 8, Decimal("1800042"))
        elif event in {"invalid_tick_8_value", "unset_volume"}:
            client.marketDataType(req, 1)
            client.tickSize(req, 8, Decimal(-1 if event == "invalid_tick_8_value" else 2**127 - 1))
        elif event == "broker_error":
            client.error(req, 354, "fixture private text DUK123456")

    stream.deliver = deliver
    result = diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    row = assert_one_owned_request_and_cancel(stream)
    assert result == stream.evidence["acquisition.json"]
    assert result["stream_volume_status"] == status
    assert row["completion"] == status.lower()
    quote, = result["quotes"]
    if event == "broker_error":
        assert quote["broker_error_codes"] == [354]
    if event == "no_callbacks":
        assert stream.now == pytest.approx(12)
        assert row["callbacks"] == {}
        assert quote["returned_type"] == "UNKNOWN"
        assert quote["volume_tick_type"] is None
    assert "fixture private text" not in json.dumps(stream.evidence)
    assert "DUK123456" not in json.dumps(stream.evidence)


def test_stream_does_not_confirm_tick_first_read_after_deadline(stream, monkeypatch):
    def wait_on_update(timeout=0):
        stream.now = 12.01
        req = stream.requests[0][1]
        stream.client.marketDataType(req, 1)
        stream.client.tickSize(req, 8, Decimal("1800042"))
        return True

    monkeypatch.setattr(stream.client, "waitOnUpdate", wait_on_update)
    result = diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    row = assert_one_owned_request_and_cancel(stream)
    assert result["stream_volume_status"] == "LIVE_TICK8_TIMING_UNVERIFIED"
    assert row["completion"] == "live_tick8_timing_unverified"


def test_stream_cooperative_stop_cancels_the_active_request(stream):
    def deliver(client, req):
        stream.stop = True

    stream.deliver = deliver
    with pytest.raises(AcquisitionCancelled), acquisition_scope(lambda: stream.stop):
        diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    row = assert_one_owned_request_and_cancel(stream)
    assert row["completion"] == "stream_interrupted"


def test_snapshot_end_on_stream_never_confirms_volume_or_wire_cancellation(stream):
    def deliver(client, req):
        client.marketDataType(req, 1)
        client.tickSize(req, 8, Decimal("1800042"))
        client.tickSnapshotEnd(req)

    stream.deliver = deliver
    result = diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    row = assert_one_owned_request_and_cancel(stream, wire_cancel=False)
    assert result["stream_volume_status"] == "UNEXPECTED_SNAPSHOT_END"
    assert row["completion"] == "unexpected_snapshot_end"


@pytest.mark.parametrize("scope_event", ["disconnect", "account_change"])
def test_stream_revalidates_scope_before_using_tick(stream, scope_event):
    def deliver(client, req):
        client.marketDataType(req, 1)
        client.tickSize(req, 8, Decimal("1800042"))
        if scope_event == "disconnect":
            stream.connected = False
        else:
            client.managedAccounts("DU654321")

    stream.deliver = deliver
    with pytest.raises(RuntimeError, match="LIVE_STREAM_PAPER_SCOPE_UNVERIFIED"):
        diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    row = assert_one_owned_request_and_cancel(stream)
    assert row["completion"] == "stream_interrupted"


@pytest.mark.parametrize("accounts", [None, "", "U123456", "DU123456,DUK123456"])
def test_stream_refuses_unverified_paper_scope_before_market_data(stream, accounts):
    if accounts is None:
        stream.client._managed_accounts_event.clear()
    else:
        stream.client.managedAccounts(accounts)
    with pytest.raises(RuntimeError, match="LIVE_STREAM_PAPER_SCOPE_UNVERIFIED"):
        diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    assert stream.requests == []
    assert stream.cancels == []


def test_stream_refuses_substitute_contract_before_market_data(stream):
    stream.contract.symbol = "QQQ"
    with pytest.raises(RuntimeError, match="LIVE_STREAM_CONTRACT_UNSUPPORTED"):
        diagnostic.acquire_live_volume_stream(stream.client, stream.evidence.__setitem__)
    assert stream.qualified == ["SPY"]
    assert stream.requests == []
    assert stream.cancels == []


@pytest.mark.parametrize("session", ["PRE", "AH", "CLOSED"])
def test_stream_requires_regular_session(session):
    assert diagnostic.require_diagnostic_session("live-volume-stream", "RTH") is None
    with pytest.raises(RuntimeError, match="RTH required"):
        diagnostic.require_diagnostic_session("live-volume-stream", session)


@pytest.mark.parametrize("defect", [
    None, "short_send", "wrong_request", "already_complete", "transport_coverage",
    "frame_progress", "queue_get", "decoder_entry", "decoder_exception",
    "missing_callback", "after_hooks", "failed_process",
])
def test_stream_summary_preserves_only_attributed_diagnostic_facts(defect):
    acquisition = {
        "stream_volume_status": "LIVE_TICK8_OBSERVED",
        "selected": [{"symbol": "SPY", "con_id": 123}],
        "quotes": [{"symbol": "SPY", "request_id": 7, "requested_type": "LIVE", "returned_type": "LIVE",
                    "volume_value_usable": True, "broker_error_codes": [], "raw_value": 1800042}],
    }
    transport = {
        "target_request_id": 7 if defect != "wrong_request" else 8,
        "coverage_verified": defect != "transport_coverage",
        "records": [{"event": "serialized_quote", "schema_verified": True, "fields": {
            "request_id": "7", "con_id": "123", "symbol": "SPY", "sec_type": "STK",
            "exchange": "SMART", "currency": "USD", "snapshot": "0", "regulatory_snapshot": "0",
            "generic_ticks": "", "secret": "private fixture"}}],
        "counters": {"serialized_quotes_verified": 1, "quote_socket_calls": 1, "quote_send_requested": 128,
                     "quote_send_returned": 64 if defect == "short_send" else 128,
                     "short_sends": int(defect == "short_send"), "quote_send_exceptions": 0},
        "volume_tick_counts": {"8": {"frame_progress": 1, "queue_put": 1, "queue_get": 1,
                                     "decoder_entry": 1, "decoder_return": 1, "decoder_exception": 0}},
    }
    trace = {"requests": {7: {
        "identity": {"account": "DUK123456"},
        "tick_counts": {"8:accepted": 1},
        "cleanup": {"cancel_outcome": ("NOT_SENT_ALREADY_COMPLETE" if defect == "already_complete"
                                      else "SDK_CANCEL_RETURNED_NOT_BROKER_ACK"),
                    "active_after": False, "ticker_present_after": False, "event_present_after": False},
    }}}
    report = {"status": "DIAGNOSTIC_COMPLETE", "broker_audit_completed": True,
              "disconnected": True, "zero_order_mutations": True}
    stages = transport["volume_tick_counts"]["8"]
    if defect in {"frame_progress", "queue_get", "decoder_entry"}:
        stages[defect] = 0
    elif defect == "decoder_exception":
        stages["decoder_exception"] = 1
    elif defect in {"missing_callback", "failed_process"}:
        trace["requests"][7]["tick_counts"].clear()
        if defect == "failed_process":
            report["status"] = "FAIL"
    elif defect == "after_hooks":
        # These hooks can finish after the accepted callback closes the window.
        del stages["queue_put"]
        stages["decoder_return"] = 0

    summary = diagnostic.summarize_live_volume_stream(acquisition, transport, trace, report)
    joined = defect in {None, "already_complete", "after_hooks"}
    assert summary["tick8_path_verified"] is joined
    assert summary["stream_volume_status"] == (
        "LIVE_TICK8_OBSERVED" if joined else "LIVE_TICK8_JOINED_EVIDENCE_INCOMPLETE")
    assert summary["status"] == (
        "DIAGNOSTIC_COMPLETE" if joined else "FAIL" if defect == "failed_process" else "DIAGNOSTIC_ONLY")
    assert summary["request_verified"] is (defect not in {"short_send", "wrong_request"})
    expected_callback_count = 0 if defect in {"missing_callback", "failed_process"} else 1
    assert summary["callback_counts"]["8"]["accepted"] == (
        None if defect == "wrong_request" else expected_callback_count)
    assert summary["local_cancel_and_retirement_verified"] is (defect not in {"already_complete", "wrong_request"})
    assert summary["broker_audit_completed"] and summary["disconnected"] and summary["zero_order_mutations"]
    assert summary["volume_counts"]["8"]["decoder_return"] == (0 if defect == "after_hooks" else 1)
    assert summary["PAPER_READY"] is False
    assert "approved_dataset" not in summary
    encoded = json.dumps(summary)
    assert all(value not in encoded for value in ("1800042", "private fixture", "DUK123456"))
