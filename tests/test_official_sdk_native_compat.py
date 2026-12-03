"""Real SDK decoders and native READ_ONLY owners; no broker/socket activity."""
from datetime import datetime, timezone
from decimal import Decimal
from importlib.metadata import version
from types import SimpleNamespace

import pytest

from src.adapters.brokers.ibkr import ibkr_client as native_module
from src.domain.volume_evidence import native_stock_volume_rejection, verified_volume_shares
from src.ibkr.market_data_client import exact_raw_volume, historical_bar_facts, average_daily_bar_volume
from src.ibkr.volume_calibration import _same_number
from test_post_pr1090_market_data_authority import native, contract


modern = pytest.mark.skipif(version("ibapi") != "10.50.2", reason="Official SDK decoder profile only")


def test_error_time_does_not_replace_code_or_leak_advanced_rejection(native, capsys):
    ticker = native.reqMktData(contract(), snapshot=True)
    native.error(ticker.reqId, 1789990000123, 2176, "Compatibility warning", "PRIVATE_REJECTION_JSON_ACCOUNT")
    assert ticker.brokerErrors[-1]["code"] == 2176
    assert native._errors[ticker.reqId] == (2176, "Compatibility warning")
    assert native._market_events[ticker.reqId].is_set()
    assert not ticker.snapshotEnd
    assert "PRIVATE_REJECTION_JSON_ACCOUNT" not in repr(native._broker_error_events)
    assert "PRIVATE_REJECTION_JSON_ACCOUNT" not in capsys.readouterr().out


def test_legacy_error_callback_still_preserves_owner_and_code(native):
    ticker = native.reqMktData(contract(), snapshot=True)
    native.error(ticker.reqId, 354, "No data")
    assert ticker.brokerErrors[-1]["code"] == 354
    assert native._errors[ticker.reqId] == (354, "No data")


@pytest.mark.parametrize("tail", [(True, "message"), (2176, 123), (2176, "message", "json", "extra")])
def test_malformed_modern_error_schema_refuses_without_owning_error(native, tail):
    ticker = native.reqMktData(contract(), snapshot=True)
    with pytest.raises(RuntimeError, match="IBKR_ERROR_CALLBACK_SCHEMA_UNSUPPORTED"):
        native.error(ticker.reqId, 1789990000123, *tail)
    assert not ticker.brokerErrors and not native._market_events[ticker.reqId].is_set()


@pytest.mark.parametrize("raw", [Decimal("9007199254740993"), Decimal("1234567.000000000000000000")])
def test_decimal_native_volume_preserves_integral_size_exactly(native, raw):
    native.serverVersion_ = 221
    target = contract()
    target.primaryExchange = "NASDAQ"
    ticker = native.reqMktData(target, snapshot=True)
    native.marketDataType(ticker.reqId, 1)
    native.tickString(ticker.reqId, 45, str(datetime.now(timezone.utc).timestamp()))
    native.tickSize(ticker.reqId, 8, raw)
    evidence = native.snapshot_volume_evidence(ticker)
    assert type(evidence["raw_value"]) is int and evidence["raw_value"] == raw
    assert native_stock_volume_rejection(evidence) is None


def test_fractional_native_volume_is_preserved_and_cannot_be_calibrated(native):
    native.serverVersion_ = 221
    target = contract()
    target.primaryExchange = "NASDAQ"
    ticker = native.reqMktData(target, snapshot=True)
    native.marketDataType(ticker.reqId, 1)
    native.tickString(ticker.reqId, 45, str(datetime.now(timezone.utc).timestamp()))
    native.tickSize(ticker.reqId, 8, Decimal("1000000.0000000000000000001"))
    evidence = native.snapshot_volume_evidence(ticker)
    assert evidence["raw_value"] == "1000000.0000000000000000001"
    assert native_stock_volume_rejection(evidence) == "ROSS_VOLUME_VALUE_INVALID"
    assert not _same_number(evidence["raw_value"], 1000000)


def test_decimal_history_preserves_counts_and_refuses_fractional_adv20():
    whole = [SimpleNamespace(date="20261123", volume=Decimal("9007199254740993"))]
    assert historical_bar_facts(whole)[0]["volume"] == 9007199254740993
    assert average_daily_bar_volume(whole, 20) == (9007199254740993, 1)
    fractional = [SimpleNamespace(date="20261123", volume=Decimal("123.0000000000000000001"))]
    assert historical_bar_facts(fractional)[0]["volume"] == "123.0000000000000000001"
    assert average_daily_bar_volume(fractional, 20) == (None, None)
    assert exact_raw_volume(Decimal("NaN")) == "NaN"
    assert exact_raw_volume(Decimal("Infinity")) == "Infinity"
    assert not _same_number(historical_bar_facts(fractional)[0]["volume"], 123)


@modern
def test_official_decoder_delivers_fractional_tick_and_scoped_snapshot_end(native):
    from ibapi.decoder import Decoder
    from ibapi.protobuf.TickSize_pb2 import TickSize
    from ibapi.protobuf.TickSnapshotEnd_pb2 import TickSnapshotEnd
    ticker = native.reqMktData(contract(), snapshot=True)
    decoder = Decoder(native, 221)
    decoder.processTickSizeMsgProtoBuf(TickSize(reqId=ticker.reqId, tickType=8, size="9007199254740993").SerializeToString())
    assert ticker.volumeRawValue == 9007199254740993
    assert not ticker.snapshotEnd
    decoder.processTickSnapshotEndMsgProtoBuf(TickSnapshotEnd(reqId=ticker.reqId).SerializeToString())
    assert ticker.snapshotEnd and native._market_events[ticker.reqId].is_set()
    native.cancelMktData(ticker.reqId)
    replacement = native.reqMktData(contract(), snapshot=True)
    decoder.processTickSizeMsgProtoBuf(TickSize(reqId=ticker.reqId, tickType=8, size="999").SerializeToString())
    assert replacement.volumeRawValue is None and not replacement.snapshotEnd


@modern
def test_official_missing_tick_size_cannot_inherit_ross_share_calibration(native, monkeypatch):
    from ibapi.const import UNSET_DECIMAL
    from ibapi.decoder import Decoder
    from ibapi.protobuf.TickSize_pb2 import TickSize

    native.serverVersion_ = 221
    target = contract()
    target.primaryExchange = "NASDAQ"
    monkeypatch.setattr(native, "_paper_volume_calibration", lambda: {
        "con_id": target.conId, "symbol": target.symbol, "primary_exchange": target.primaryExchange,
        "calibration_id": "SYNTHETIC_CALIBRATION",
    })
    ticker = native.reqMktData(target, snapshot=True)
    native.marketDataType(ticker.reqId, 1)
    native.tickString(ticker.reqId, 45, str(datetime.now(timezone.utc).timestamp()))
    decoder = Decoder(native, native.serverVersion_)
    decoder.processTickSizeMsgProtoBuf(
        TickSize(reqId=ticker.reqId, tickType=8, size="123456").SerializeToString())
    calibrated = native.snapshot_volume_evidence(ticker)
    assert calibrated["calibration_id"] == "SYNTHETIC_CALIBRATION"
    assert verified_volume_shares(calibrated) == 123456

    decoder.processTickSizeMsgProtoBuf(TickSize(reqId=ticker.reqId, tickType=8).SerializeToString())
    missing = native.snapshot_volume_evidence(ticker)
    assert type(missing["raw_value"]) is int and missing["raw_value"] == UNSET_DECIMAL
    assert native_stock_volume_rejection(missing) == "ROSS_VOLUME_VALUE_INVALID"
    assert missing["unit"] == "UNKNOWN" and missing["shares"] is None
    assert "calibration_id" not in missing
    for raw in (missing["raw_value"], float(UNSET_DECIMAL)):
        assert verified_volume_shares({**calibrated, "raw_value": raw, "shares": raw}) is None
    native.cancelMktData(ticker.reqId)


@modern
@pytest.mark.parametrize("settled_cash", ["0", "-42.125"])
def test_official_account_updates_full_wire_and_nonpositive_cash_refusal(native, monkeypatch, settled_cash):
    from ibapi import comm
    from ibapi.client import EClient
    from ibapi.common import PROTOBUF_MSG_ID
    from ibapi.decoder import Decoder
    from ibapi.message import OUT
    from ibapi.protobuf.AccountSummary_pb2 import AccountSummary
    from ibapi.protobuf.AccountSummaryEnd_pb2 import AccountSummaryEnd
    from ibapi.protobuf.AccountSummaryRequest_pb2 import AccountSummaryRequest
    from ibapi.protobuf.AccountUpdateMulti_pb2 import AccountUpdateMulti
    from ibapi.protobuf.AccountUpdateMultiEnd_pb2 import AccountUpdateMultiEnd
    from ibapi.protobuf.AccountUpdatesMultiRequest_pb2 import AccountUpdatesMultiRequest
    from ibapi.protobuf.CancelAccountSummary_pb2 import CancelAccountSummary
    from ibapi.protobuf.CancelAccountUpdatesMulti_pb2 import CancelAccountUpdatesMulti
    from ibapi.server_versions import MIN_SERVER_VER_PROTOBUF_ACCOUNTS_POSITIONS
    from src.core.capital_management_authority import PaperEntryCapital

    timestamp = datetime(2026, 11, 11, 16, 30, tzinfo=timezone.utc)

    class CallbackClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return timestamp.replace(tzinfo=None) if tz is None else timestamp.astimezone(tz)

    monkeypatch.setattr(native_module, "datetime", CallbackClock)
    account = "DU123456"
    native.serverVersion_ = MIN_SERVER_VER_PROTOBUF_ACCOUNTS_POSITIONS
    decoder = Decoder(native, native.serverVersion_)
    sent = []
    request_ids = {}

    def send_frame(frame):
        size, payload, remainder = comm.read_msg(frame)
        assert size == len(payload) and not remainder
        message_id = int.from_bytes(payload[:4], "big") - PROTOBUF_MSG_ID
        body = payload[4:]
        sent.append(message_id)
        if message_id == OUT.REQ_ACCOUNT_UPDATES_MULTI:
            request = AccountUpdatesMultiRequest.FromString(body)
            assert request.account == account and request.modelCode == ""
            # The official encoder omits its default-false protobuf boolean.
            assert not request.HasField("ledgerAndNLV") and request.ledgerAndNLV is False
            request_ids[OUT.CANCEL_ACCOUNT_UPDATES_MULTI] = request.reqId
            row = AccountUpdateMulti(reqId=request.reqId, account=account, key="SettledCashByDate-S",
                                     value=f"20261111:{settled_cash}", currency="USD")
            decoder.processAccountUpdateMultiMsgProtoBuf(row.SerializeToString())
            decoder.processAccountUpdateMultiEndMsgProtoBuf(
                AccountUpdateMultiEnd(reqId=request.reqId).SerializeToString())
        elif message_id in (OUT.CANCEL_ACCOUNT_UPDATES_MULTI, OUT.CANCEL_ACCOUNT_SUMMARY):
            message_type = (CancelAccountUpdatesMulti if message_id == OUT.CANCEL_ACCOUNT_UPDATES_MULTI
                            else CancelAccountSummary)
            request = message_type.FromString(body)
            assert "account_currency_query" not in native._request_context_by_req_id[request.reqId]
            assert request.reqId == request_ids[message_id]
        else:
            assert message_id == OUT.REQ_ACCOUNT_SUMMARY
            request = AccountSummaryRequest.FromString(body)
            assert request.group == "All"
            request_ids[OUT.CANCEL_ACCOUNT_SUMMARY] = request.reqId
            for tag in ("NetLiquidation", "AvailableFunds", "BuyingPower"):
                row = AccountSummary(reqId=request.reqId, account=account, tag=tag, value="9999", currency="USD")
                decoder.processAccountSummaryMsgProtoBuf(row.SerializeToString())
            decoder.processAccountSummaryEndMsgProtoBuf(AccountSummaryEnd(reqId=request.reqId).SerializeToString())
        return len(frame)

    native.conn = SimpleNamespace(isConnected=lambda: True, sendMsg=send_frame)
    native.setConnState(EClient.CONNECTED)
    native.nextValidId(71)
    native.managedAccounts(account)
    result = native.account_capital_snapshot(expected_account=account, timeout_seconds=1, require_settled_usd=True)
    assert sent == [OUT.REQ_ACCOUNT_UPDATES_MULTI, OUT.CANCEL_ACCOUNT_UPDATES_MULTI,
                    OUT.REQ_ACCOUNT_SUMMARY, OUT.CANCEL_ACCOUNT_SUMMARY]
    assert result.status == "COMPLETE" and result.currency_evidence.settled_cash == Decimal(settled_cash)
    capital = PaperEntryCapital(native, account, result, require_settled_usd=True)
    assert capital.bounded_entry_spend(Decimal("1"), 1, "BUY", now=result.completed_at) == (
        "PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT", None)


@modern
def test_official_error_decoder_keeps_2176_blocking(native, capsys):
    from ibapi.decoder import Decoder
    from ibapi.protobuf.ErrorMessage_pb2 import ErrorMessage
    ticker = native.reqMktData(contract(), snapshot=True)
    error = ErrorMessage(id=ticker.reqId, errorCode=2176, errorMsg="Compatibility warning",
                         errorTime=1789990000123, advancedOrderRejectJson="PRIVATE_REJECTION_JSON")
    Decoder(native, 221).processErrorMsgProtoBuf(error.SerializeToString())
    assert ticker.brokerErrors[-1]["code"] == 2176 and not ticker.snapshotEnd
    assert "PRIVATE_REJECTION_JSON" not in repr(native._broker_error_events)
    assert "PRIVATE_REJECTION_JSON" not in capsys.readouterr().out


@modern
@pytest.mark.parametrize("protobuf", [False, True])
@pytest.mark.parametrize("amount", [None, 0.0, 0.25])
def test_modern_commission_decoder_never_borrows_legacy_zero_presence(native, protobuf, amount):
    from ibapi.decoder import Decoder
    from ibapi.protobuf.CommissionAndFeesReport_pb2 import CommissionAndFeesReport
    decoder = Decoder(native, 221)
    if protobuf:
        message = CommissionAndFeesReport(execId="SYNTH_FEE", currency="USD")
        if amount is not None:
            message.commissionAndFees = amount
        decoder.processCommissionAndFeesReportMsgProtoBuf(message.SerializeToString())
    else:
        fields = ["1", "SYNTH_FEE", "" if amount is None else str(amount), "USD", "0", "0", "0"]
        decoder.processCommissionAndFeesReportMsg(iter(value.encode() for value in fields))
    report = native._commission_by_exec_id["SYNTH_FEE"]["first_report"]
    assert report["commission_field_present"] is None
    assert report["commission_presence_source"] == "UNAVAILABLE"
    assert not native._commission_zero_report_current(report)
    assert native._commission_zero_disabled
    if amount == 0.25:
        assert report["amount"] == Decimal("0.25")


@modern
@pytest.mark.parametrize("mode", ["LIVE", "READ_ONLY", "SIM"])
def test_official_constructor_rejects_nonpaper_execution_mode(monkeypatch, mode):
    from src.config import runtime_config
    monkeypatch.setattr(runtime_config, "_resolve_runtime_authority", lambda: (mode, True))
    with pytest.raises(RuntimeError, match="IBKR_OFFICIAL_SDK_PAPER_SCOPE_UNVERIFIED"):
        native_module.IbkrClient("127.0.0.1", 7497, 71, 1, "LIVE", False)


@modern
@pytest.mark.parametrize("changed", ["runtime_mode", "endpoint", "read_only"])
@pytest.mark.parametrize("acquire", ["connect", "ensure_connection"])
def test_official_native_connect_rechecks_current_scope(monkeypatch, tmp_path, changed, acquire):
    from ibapi.client import EClient
    from src.config import runtime_config

    mode = "LIVE" if changed == "read_only" else "PAPER"
    port = 7496 if changed == "read_only" else 7497
    monkeypatch.setattr(runtime_config, "_resolve_runtime_authority", lambda: (mode, True))
    monkeypatch.setenv("IBKR_ORDER_ID_STATE_PATH", str(tmp_path / "order-id.json"))
    client = native_module.IbkrClient("127.0.0.1", port, 71, 1, "LIVE", changed == "read_only")
    if changed == "runtime_mode":
        mode = "LIVE"
    elif changed == "endpoint":
        client.port = 7496
    else:
        client.readonly_enabled = False

    def unexpected_connect(*args):
        pytest.fail("Unverified scope reached the SDK socket entrypoint")

    monkeypatch.setattr(EClient, "connect", unexpected_connect)
    with pytest.raises(RuntimeError, match="IBKR_OFFICIAL_SDK_PAPER_SCOPE_UNVERIFIED"):
        getattr(client, acquire)()
    assert client._commission_connection_attempts == 0
    assert client._thread is None


@modern
@pytest.mark.parametrize("mode,port,read_only", [("LIVE", 7496, True), ("PAPER", 7497, False)])
def test_official_native_connect_hands_the_reviewed_scope_to_sdk(
        monkeypatch, tmp_path, mode, port, read_only):
    from ibapi.client import EClient
    from src.config import runtime_config

    monkeypatch.setattr(runtime_config, "_resolve_runtime_authority", lambda: (mode, not read_only))
    monkeypatch.setenv("IBKR_ORDER_ID_STATE_PATH", str(tmp_path / "order-id.json"))
    sdk_calls = []
    monkeypatch.setattr(EClient, "connect", lambda _, host, port, client_id: sdk_calls.append(
        (host, port, client_id)))
    monkeypatch.setattr(native_module.IbkrClient, "_run_loop", lambda owner: owner._connection_event.set())
    monkeypatch.setattr(native_module.IbkrClient, "reqMarketDataType", lambda *args: None)
    client = native_module.IbkrClient("127.0.0.1", port, 71, 1, "LIVE", read_only)
    try:
        client.connect()
        assert sdk_calls == [("127.0.0.1", port, 71)]
    finally:
        client.disconnect()


@modern
@pytest.mark.parametrize("warning", [False, True])
@pytest.mark.parametrize("raw", ["9007199254740993", "123.0000000000000000001"])
def test_official_historical_decoder_requires_end_and_retains_exact_volume(native, monkeypatch, warning, raw):
    from ibapi.client import EClient
    from ibapi.decoder import Decoder
    from ibapi.protobuf.HistoricalData_pb2 import HistoricalData
    from ibapi.protobuf.HistoricalDataEnd_pb2 import HistoricalDataEnd
    native.serverVersion_ = 221
    monkeypatch.setattr(native, "isConnected", lambda: True)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda *args: None)
    decoder = Decoder(native, 221)
    captured = []
    def send(owner, req_id, *args):
        message = HistoricalData(reqId=req_id)
        message.historicalDataBars.add(date="20261123", open=5, high=6, low=4, close=5,
                                       volume=raw, WAP="5", barCount=1)
        decoder.processHistoricalDataMsgProtoBuf(message.SerializeToString())
        state = native._historical_states[req_id]
        assert not state["end_received"] and state["status"] == "PENDING"
        assert state["bars"][0].volume == Decimal(raw)
        captured.append(req_id)
        if warning:
            native.error(req_id, 1789990000123, 2176, "Trimmed size")
        decoder.processHistoricalDataEndMsgProtoBuf(
            HistoricalDataEnd(reqId=req_id, startDateStr="20261123", endDateStr="20261123").SerializeToString())
    monkeypatch.setattr(EClient, "reqHistoricalData", send)
    result = native.reqHistoricalData(contract(), durationStr="20 D", barSizeSetting="1 day", whatToShow="TRADES", useRTH=1)
    assert len(captured) == 1 and not native._historical_states and not native._historical_events
    if warning:
        assert result.status == "ERROR" and result.error_code == 2176
        assert not result.completed and not result.bars and result.volume_basis is None
    else:
        assert result.completed and result.end_received and result.source_bar_count == 1
        expected = int(raw) if "." not in raw else raw
        assert result.raw_source_bars[0]["volume"] == expected
        assert type(result.raw_source_bars[0]["volume"]) is type(expected)
