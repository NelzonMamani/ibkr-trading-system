"""Offline broker callback authority; no network or order operations."""
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
from types import SimpleNamespace

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract, ContractDetails
from src.adapters.brokers.ibkr import ibkr_client as native_module
from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.core.acquisition import acquisition_scope, cycle_cache
from src.ibkr import market_data_client as md
from src.market_data.market_data_snapshot_manager import MarketDataSnapshotManager, SnapshotQuality


def contract():
    c = Contract()
    c.symbol, c.secType, c.exchange, c.currency, c.conId = "AEMD", "STK", "SMART", "USD", 123
    c.tradingClass, c.localSymbol = "NMS", "AEMD"
    return c


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setattr(EClient, "reqMktData", lambda *args, **kwargs: None)
    monkeypatch.setattr(EClient, "reqMarketDataType", lambda *args: None)
    monkeypatch.setattr(EClient, "cancelMktData", lambda *args: None)
    # Durable historical-data admission may perform two bounded SQLite
    # transactions before a synthetic callback is dispatched.
    return IbkrClient("127.0.0.1", 7497, 1, 0.1, "DELAYED", True)


def client_for(ib):
    client = md.MarketDataClient.__new__(md.MarketDataClient)
    client.market_data_type = "DELAYED"
    client.snapshot_timeout_seconds = 0.1
    client._recent_error_codes = {}
    client._resolve_ib_client = lambda: ib
    client._canonicalize_history_contract = lambda value: value
    return client


def native_ticks(ib, req_id, *, returned=1, ended=True, missing=False):
    if returned is not None:
        ib.marketDataType(req_id, returned)
    for kind, value in [(66, -1 if missing else 5.0), (67, -1 if missing else 5.1), (68, 5.05), (75, 4.8)]:
        ib.tickPrice(req_id, kind, value, None)
    ib.tickSize(req_id, 74, 0)
    ib.tickString(req_id, 88, "1789990000")
    if ended:
        ib.tickSnapshotEnd(req_id)


@pytest.mark.parametrize("returned", [1, 2, 3, 4, None])
def test_native_callback_type_and_completed_fields_are_retained(native, monkeypatch, returned):
    monkeypatch.setattr(native, "resolve_contract", lambda symbol: SimpleNamespace(contract=contract()))
    def send(self, req_id, *args):
        native_ticks(self, req_id, returned=returned)
    monkeypatch.setattr(EClient, "reqMktData", send)
    snapshot = native.get_market_snapshot("AEMD")
    assert snapshot.requested_market_data_type == "DELAYED"
    assert snapshot.returned_market_data_type == {1:"LIVE", 2:"FROZEN", 3:"DELAYED", 4:"DELAYED_FROZEN", None:"UNKNOWN"}[returned]
    assert snapshot.market_data_type_confirmed is (returned is not None)
    assert snapshot.request_id == 1
    assert snapshot.snapshot_complete is True
    assert snapshot.snapshot_completed_at_utc is not None
    assert snapshot.request_started_at_utc <= snapshot.request_completed_at_utc
    assert snapshot.field_availability["bid"] is True
    assert snapshot.field_received_at_utc["bid"]
    assert snapshot.volume == 0
    assert snapshot.market_timestamp_utc == datetime.fromtimestamp(1789990000, timezone.utc)
    assert not native._active_market_req_ids


def test_partial_price_does_not_end_snapshot_or_replace_last_with_close(native):
    ticker = native.reqMktData(contract(), snapshot=True)
    native.tickPrice(ticker.reqId, 9, 4.8, None)
    assert ticker.last is None
    assert ticker.close == 4.8
    assert ticker.snapshotEnd is False
    assert not native._market_events[ticker.reqId].is_set()


def test_completed_snapshot_cleans_up_without_redundant_wire_cancel(native, monkeypatch):
    cancels = []
    monkeypatch.setattr(EClient, "cancelMktData", lambda self, req_id: cancels.append(req_id))
    ticker = native.reqMktData(contract(), snapshot=True)
    native.tickSnapshotEnd(ticker.reqId)
    native.cancelMktData(ticker.reqId)
    assert cancels == []
    assert ticker.reqId not in native._ticker_by_req_id
    native.tickPrice(ticker.reqId, 4, 999, None)
    assert ticker.last is None


def test_native_missing_sentinels_and_request_error_are_truthful(native, monkeypatch):
    monkeypatch.setattr(native, "resolve_contract", lambda symbol: SimpleNamespace(contract=contract()))
    def send(self, req_id, *args):
        native_ticks(self, req_id, ended=False, missing=True)
        self.error(req_id, 10197, "Competing session")
    monkeypatch.setattr(EClient, "reqMktData", send)
    result = native.get_market_snapshot("AEMD")
    assert result.bid is None and result.ask is None
    assert result.snapshot_complete is False
    assert result.completion_reason == "broker_error"
    assert result.snapshot_completed_at_utc is None
    assert result.missing_fields_observed_at_utc["bid"] == result.request_completed_at_utc
    assert result.broker_errors[0]["req_id"] == result.request_id
    assert result.broker_errors[0]["symbol"] == "AEMD"
    assert result.broker_errors[0]["timestamp_utc"]
    assert "MD_CONFLICT_10197" in result.data_quality_flags


def test_native_timeout_is_not_snapshot_completion(native, monkeypatch):
    monkeypatch.setattr(native, "resolve_contract", lambda symbol: SimpleNamespace(contract=contract()))
    result = native.get_market_snapshot("AEMD")
    assert result.snapshot_complete is False
    assert result.returned_market_data_type == "UNKNOWN"
    assert result.completion_reason == "timeout"
    assert "MD_TIMEOUT" in result.data_quality_flags
    assert result.market_timestamp_utc is None


def test_historical_integer_request_retains_contract_context(native, monkeypatch):
    monkeypatch.setattr(native, "isConnected", lambda: True)
    monkeypatch.setattr(EClient, "reqHistoricalData", lambda self, req, *args: self.historicalDataEnd(req, "", ""))
    result = native.reqHistoricalData(99, contract(), "", "1 D", "1 min", "TRADES", 1, 1, False, [])
    assert result.completed and not native._historical_events
    native.error(99, 200, "No security definition")
    assert native._broker_error_events[-1]["symbol"] == "AEMD"
    assert native._broker_error_events[-1]["request_type"] == "HISTORICAL_DATA"


class OfflineInsync:
    def __init__(self, steps):
        IB, _, _ = md.safe_import_ib_insync()
        self.sdk = IB()
        self.wrapper = self.sdk.wrapper
        self.steps = steps
        self.requested = []
        self.cancelled = []
        self.req_id = 0
        self.tick = 0
    def reqMarketDataType(self, mode):
        self.requested.append(mode)
    def reqMktData(self, c, **kwargs):
        self.req_id += 1
        self.tick = 0
        return self.wrapper.startTicker(self.req_id, c, "mktData")
    def waitOnUpdate(self, timeout):
        self.tick += 1
        self.steps(self, self.tick)
    def cancelMktData(self, c):
        ticker = self.wrapper.tickers[id(c)]
        self.cancelled.append(self.wrapper.endTicker(ticker, "mktData"))


def sdk_fields(ib, *, confirmed=True, complete=True, missing=False):
    w, req = ib.wrapper, ib.req_id
    if confirmed:
        w.marketDataType(req, 1)
    for kind, value in [(1,-1 if missing else 5.0), (2,-1 if missing else 5.1), (4,5.05), (9,4.8)]:
        w.priceSizeTick(req, kind, value, 1)
    w.tickSize(req, 8, 0)
    w.tickString(req, 45, "1789990000")
    if complete:
        w.tickSnapshotEnd(req)


def test_installed_sdk_callback_authority_survives_cleanup():
    ib = OfflineInsync(lambda ib, tick: sdk_fields(ib))
    client = client_for(ib)
    result = client.snapshot_stock(contract())
    assert result.requested_market_data_type == "DELAYED" and result.returned_market_data_type == "LIVE"
    assert result.market_data_type_confirmation_source == "IBKR_MARKET_DATA_TYPE_CALLBACK"
    assert result.market_data_type_received_at_utc
    assert result.request_id == 1 and result.snapshot_complete
    assert result.request_started_at_utc <= result.snapshot_completed_at_utc <= result.request_completed_at_utc
    assert result.field_received_at_utc["bid"]
    assert result.timestamp_source == "LAST_TRADE"
    assert ib.cancelled == []
    assert ib.wrapper.reqId2Ticker == {}


def test_sdk_default_live_is_not_confirmation_and_retries_are_isolated():
    def step(ib, tick):
        if ib.req_id == 1:
            sdk_fields(ib, confirmed=False, missing=True)
        else:
            ib.wrapper.marketDataType(1, 4)  # Late callback for ended request.
            sdk_fields(ib, confirmed=False, missing=True)
    ib = OfflineInsync(step)
    result = client_for(ib).snapshot_stock(contract())
    assert result.returned_market_data_type == "UNKNOWN"
    assert result.market_data_type_confirmed is False
    assert result.bid is None and result.ask is None
    assert len(result.snapshot_attempts) == 2
    assert [row["request_id"] for row in result.snapshot_attempts] == [1, 2]
    assert all(row["returned_market_data_type"] == "UNKNOWN" for row in result.snapshot_attempts)


def test_full_fields_without_snapshot_end_are_not_complete():
    ib = OfflineInsync(lambda ib, tick: sdk_fields(ib, complete=False))
    result = client_for(ib).snapshot_stock(contract())
    assert result.snapshot_complete is False
    assert result.snapshot_completed_at_utc is None
    assert result.completion_reason == "required_fields"
    assert "MD_SNAPSHOT_INCOMPLETE" in result.data_quality_flags
    assert "MD_TIMEOUT" not in result.data_quality_flags
    assert ib.cancelled == [1]


def test_sdk_timeout_and_missing_field_times(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(md.time, "monotonic", lambda: clock[0])
    def step(ib, tick):
        ib.wrapper.marketDataType(ib.req_id, 1)
        ib.wrapper.priceSizeTick(ib.req_id, 4, 5.0, 1)
        clock[0] += 0.1
    result = client_for(OfflineInsync(step)).snapshot_stock(contract())
    assert result.completion_reason == "timeout"
    assert "MD_TIMEOUT" in result.data_quality_flags
    assert result.snapshot_complete is False
    assert result.field_availability["bid"] is False
    assert result.missing_fields_observed_at_utc["bid"] == result.request_completed_at_utc
    assert result.timestamp_utc is None


def test_snapshot_end_at_deadline_is_observed(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(md.time, "monotonic", lambda: clock[0])
    def step(ib, tick):
        clock[0] += 0.1
        sdk_fields(ib)
    result = client_for(OfflineInsync(step)).snapshot_stock(contract())
    assert result.snapshot_complete is True
    assert "MD_TIMEOUT" not in result.data_quality_flags


def test_sdk_broker_error_retains_request_symbol_and_timestamp():
    def step(ib, tick):
        ib.wrapper.error(ib.req_id, 10197, "Competing session", "")
        sdk_fields(ib, missing=True)
    result = client_for(OfflineInsync(step)).snapshot_stock(contract())
    assert "MD_CONFLICT_10197" in result.data_quality_flags
    assert result.broker_errors[0]["req_id"] == result.request_id
    assert result.broker_errors[0]["symbol"] == "AEMD"
    assert result.broker_errors[0]["timestamp_utc"]


@pytest.mark.parametrize("returned,confirmed,expected", [
    ("LIVE", True, "LIVE"), ("DELAYED", True, "DELAYED"),
    ("FROZEN", True, "FROZEN"), ("DELAYED_FROZEN", True, "DELAYED_FROZEN"),
    ("UNKNOWN", False, "UNKNOWN"), ("LIVE", False, "UNKNOWN"),
])
def test_focus_snapshot_translation_preserves_broker_authority(returned, confirmed, expected):
    from dataclasses import replace
    from src.market_data.market_data_snapshot_manager import MarketDataSnapshotManager
    raw = client_for(OfflineInsync(lambda ib, tick: sdk_fields(ib))).snapshot_stock(contract())
    raw = replace(raw, returned_market_data_type=returned, market_data_type_confirmed=confirmed)
    manager = MarketDataSnapshotManager(SimpleNamespace(snapshot_stock=lambda symbol: raw))
    snapshot, quality = manager.get_snapshot("AEMD")
    assert snapshot.market_data_type == snapshot.returned_market_data_type == expected
    assert snapshot.market_data_type_confirmed is confirmed
    assert snapshot.requested_market_data_type == "DELAYED"
    assert snapshot.market_timestamp_utc == datetime.fromisoformat(raw.timestamp_utc)
    assert snapshot.received_at_utc == datetime.fromisoformat(raw.received_at_utc)
    assert snapshot.market_data_type_received_at_utc == datetime.fromisoformat(raw.market_data_type_received_at_utc)
    assert snapshot.asof_utc != snapshot.market_timestamp_utc
    assert snapshot.data_quality_flags == tuple(quality.data_quality_flags)
    for name in ("timestamp_source", "request_id", "snapshot_complete", "request_started_at_utc",
                 "request_completed_at_utc", "snapshot_completed_at_utc", "completion_reason",
                 "field_availability", "field_received_at_utc", "missing_fields_observed_at_utc",
                 "broker_errors", "close", "open", "high", "low", "bid_size", "ask_size", "last_size"):
        assert getattr(snapshot, name) == getattr(raw, name)
    assert snapshot.market_data_type_confirmation_source == (
        "IBKR_MARKET_DATA_TYPE_CALLBACK" if confirmed else "UNKNOWN")


def test_focus_snapshot_translation_does_not_invent_missing_timestamps(native, monkeypatch):
    from src.market_data.market_data_snapshot_manager import MarketDataSnapshotManager
    monkeypatch.setattr(native, "resolve_contract", lambda symbol: SimpleNamespace(contract=contract()))
    snapshot, quality = MarketDataSnapshotManager(native).get_snapshot("AEMD")
    assert snapshot.market_data_type == snapshot.returned_market_data_type == "UNKNOWN"
    assert snapshot.market_timestamp_utc is None
    assert snapshot.received_at_utc is None
    assert snapshot.market_data_type_received_at_utc is None
    assert snapshot.timestamp_source == "UNKNOWN"
    assert "MD_TIMEOUT" in snapshot.data_quality_flags
    assert snapshot.snapshot_complete is False
    assert snapshot.completion_reason == "timeout"


@pytest.fixture
def source_bound_native_snapshot(native, monkeypatch):
    """Synthetic external callbacks through genuine qualification/quote owners."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 11, 13, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(native_module, "datetime", Clock)
    monkeypatch.setattr(md, "datetime", Clock)
    monkeypatch.setattr(native, "isConnected", lambda: True)
    native.client_id = 71
    native._position_connection_epoch = 23

    def forbidden_connect(*args, **kwargs):
        raise AssertionError("Synthetic snapshot controls must not connect")

    monkeypatch.setattr(EClient, "connect", forbidden_connect)
    facts = SimpleNamespace(qualifications=[], requests=[], before_quote=None, defer_end=False,
        contract_ids={"AEMD": 123, "MSFT": 456}, quote_timestamp=Clock.now)

    def qualify(self, req_id, requested):
        supplied = Contract()
        supplied.symbol = requested.symbol
        supplied.secType, supplied.exchange, supplied.currency = "STK", "SMART", "USD"
        supplied.primaryExchange = "NASDAQ"
        supplied.conId = facts.contract_ids[requested.symbol]
        supplied.tradingClass = supplied.localSymbol = requested.symbol
        detail = ContractDetails()
        detail.contract = supplied
        facts.qualifications.append((self.client_id, self._position_connection_epoch,
                                     supplied.symbol, supplied.conId, req_id))
        self.contractDetails(req_id, detail)
        self.contractDetailsEnd(req_id)

    def quote(self, req_id, requested, *args):
        facts.requests.append((requested.symbol, requested.conId, self.client_id,
                               self._position_connection_epoch, req_id))
        if facts.before_quote is not None:
            facts.before_quote(requested.symbol)
        if facts.defer_end:
            self.marketDataType(req_id, 1)
            for kind, value in ((1, 5.0), (2, 5.1), (4, 5.05), (9, 4.8)):
                self.tickPrice(req_id, kind, value, None)
            self.tickSize(req_id, 8, 0)
        else:
            native_ticks(self, req_id, returned=1)
        if requested.symbol == "MSFT":
            kinds = (1, 2, 4, 9) if facts.defer_end else (66, 67, 68, 75)
            for kind, value in zip(kinds, (8.0, 8.1, 8.05, 7.8)):
                self.tickPrice(req_id, kind, value, None)
        self.tickString(req_id, 45, str(facts.quote_timestamp().timestamp()))

    monkeypatch.setattr(EClient, "reqContractDetails", qualify)
    monkeypatch.setattr(EClient, "reqMktData", quote)
    connection_manager = SimpleNamespace(get_client=lambda: native)
    wrapper = md.MarketDataClient(connection_manager=connection_manager,
        allow_direct_connection=False, client_id=999, market_data_type="LIVE",
        snapshot_timeout_seconds=1)
    wrapper.ib = native
    facts.native, facts.wrapper = native, wrapper
    facts.manager = MarketDataSnapshotManager(wrapper)
    return facts


def assert_native_quote_cleanup(*clients):
    for client in clients:
        assert not client._active_market_req_ids
        assert not client._ticker_by_req_id
        assert not client._market_events


def snapshot_source_identity(snapshot):
    return tuple(getattr(snapshot, name, None) for name in
                 ("con_id", "client_id", "connection_epoch", "request_id"))


def test_real_native_snapshot_source_identity_survives_focus_translation(source_bound_native_snapshot):
    facts = source_bound_native_snapshot
    with acquisition_scope():
        raw = facts.wrapper.snapshot_stock("AEMD")
        snapshot, quality = facts.manager.get_snapshot("AEMD")
    assert len(facts.qualifications) == len(facts.requests) == 1
    assert facts.qualifications[0][:4] == (71, 23, "AEMD", 123)
    request = facts.requests[0]
    assert request[:4] == ("AEMD", 123, 71, 23)
    assert facts.wrapper.client_id == 999  # Configuration is not request identity.
    assert raw.last == snapshot.last == 5.05
    assert raw.snapshot_complete and snapshot.snapshot_complete
    assert raw.request_id == snapshot.request_id == request[4]
    assert not quality.data_quality_flags
    assert_native_quote_cleanup(facts.native)
    expected = request[1:]
    assert {"raw": snapshot_source_identity(raw), "domain": snapshot_source_identity(snapshot)} == {
        "raw": expected, "domain": expected}


@pytest.mark.parametrize("scope_change", ["connection_epoch", "native_client"])
def test_snapshot_and_qualification_cache_reacquire_after_native_scope_change(
        source_bound_native_snapshot, monkeypatch, scope_change):
    facts = source_bound_native_snapshot
    clients = [facts.native]
    with acquisition_scope():
        first = facts.wrapper.snapshot_stock("AEMD")
        if scope_change == "connection_epoch":
            facts.native.connectionClosed()
            assert facts.native._position_connection_epoch == 24
            expected_scope = (71, 24)
        else:
            replacement = IbkrClient("127.0.0.1", 7497, 72, 1, "LIVE", True)
            monkeypatch.setattr(replacement, "isConnected", lambda: True)
            replacement._position_connection_epoch = 37
            facts.wrapper.ib = replacement
            clients.append(replacement)
            expected_scope = (72, 37)
        second = facts.wrapper.snapshot_stock("AEMD")
    assert_native_quote_cleanup(*clients)
    assert len(facts.requests) == 2, facts.requests
    assert len(facts.qualifications) == 2, facts.qualifications
    assert facts.qualifications[-1][:2] == expected_scope
    assert second is not first
    assert snapshot_source_identity(first) == (123, 71, 23, facts.requests[0][4])
    assert snapshot_source_identity(second) == (123, *expected_scope, facts.requests[1][4])


def test_first_unbound_acquisition_cannot_cache_old_native_scope_under_replacement(
        source_bound_native_snapshot, monkeypatch):
    facts = source_bound_native_snapshot
    replacement = IbkrClient("127.0.0.1", 7497, 72, 1, "LIVE", True)
    monkeypatch.setattr(replacement, "isConnected", lambda: True)
    replacement._position_connection_epoch = 37
    facts.wrapper.ib = None
    acquire = facts.wrapper._snapshot_stock_uncached
    switched = []

    def acquire_then_replace(*args, **kwargs):
        raw = acquire(*args, **kwargs)  # Real A qualification, callbacks and cleanup.
        if not switched:
            switched.append(True)
            facts.wrapper.ib = replacement
        return raw

    monkeypatch.setattr(facts.wrapper, "_snapshot_stock_uncached", acquire_then_replace)
    with acquisition_scope():
        first = facts.wrapper.snapshot_stock("AEMD")
        assert snapshot_source_identity(first) == (123, 71, 23, facts.requests[0][4])
        try:
            second = facts.wrapper.snapshot_stock("AEMD", expected_client=replacement,
                                                 expected_connection_epoch=37)
        except RuntimeError as exc:
            assert str(exc) in {"SNAPSHOT_CLIENT_SCOPE_CHANGED", "SNAPSHOT_CLIENT_SCOPE_UNAVAILABLE"}
        else:
            assert_native_quote_cleanup(facts.native, replacement)
            assert second is not first
            assert len(facts.requests) == 2
            assert snapshot_source_identity(second) == (123, 72, 37, facts.requests[1][4])
    assert_native_quote_cleanup(facts.native, replacement)


@pytest.mark.parametrize("adverse_scope", [{"client_id": 72}, {"connection_epoch": 24},
                                         {"client_id": None}, {"connection_epoch": None}])
def test_strict_cached_snapshot_rejects_contradictory_or_missing_request_scope(
        source_bound_native_snapshot, adverse_scope):
    facts = source_bound_native_snapshot
    with acquisition_scope():
        raw = facts.wrapper.snapshot_stock("AEMD")
        cache = cycle_cache()
        key = next(key for key in cache if key[0] == "snapshot")
        _, debug = cache[key]
        # Adverse cache-integrity control only; the unmodified positive result
        # above came through actual qualification and native quote callbacks.
        cache[key] = (replace(raw, **adverse_scope), debug)
        with pytest.raises(RuntimeError, match="SNAPSHOT_CLIENT_SCOPE_UNAVAILABLE"):
            facts.wrapper.snapshot_stock("AEMD", expected_client=facts.native,
                                         expected_connection_epoch=23)
    assert len(facts.requests) == 1
    assert_native_quote_cleanup(facts.native)


@pytest.mark.parametrize("adverse_scope", [{"client_id": True}, {"connection_epoch": False}])
def test_strict_cached_snapshot_rejects_bool_aliases_of_native_integer_scope(
        source_bound_native_snapshot, monkeypatch, adverse_scope):
    facts = source_bound_native_snapshot
    facts.native.client_id = 1
    facts.native._position_connection_epoch = 0
    resolutions = []
    def forbidden_resolution():
        resolutions.append(True)
        raise AssertionError("Malformed cached scope must not resolve another client")
    monkeypatch.setattr(facts.wrapper.connection_manager, "get_client", forbidden_resolution)
    with acquisition_scope():
        raw = facts.wrapper.snapshot_stock("AEMD")
        assert snapshot_source_identity(raw) == (123, 1, 0, facts.requests[0][4])
        cache = cycle_cache()
        key = next(key for key in cache if key[0] == "snapshot")
        _, debug = cache[key]
        cache[key] = (replace(raw, **adverse_scope), debug)
        try:
            with pytest.raises(RuntimeError, match="SNAPSHOT_CLIENT_SCOPE_UNAVAILABLE"):
                facts.wrapper.snapshot_stock("AEMD", expected_client=facts.native,
                                             expected_connection_epoch=0)
        finally:
            assert not resolutions and len(facts.requests) == 1
            assert_native_quote_cleanup(facts.native)


def test_concurrent_native_snapshot_identity_stays_with_its_own_symbol(source_bound_native_snapshot):
    facts = source_bound_native_snapshot
    first_request_started, release_first_request = threading.Event(), threading.Event()

    def before_quote(symbol):
        if symbol == "AEMD":
            first_request_started.set()
            assert release_first_request.wait(2), "Bounded synthetic AEMD request was not released"

    facts.before_quote = before_quote
    # A's native request is already owned while B qualifies, receives its own
    # callbacks and completes translation. This overwrites shared diagnostics
    # before A resumes; those diagnostics cannot authorize A's source identity.
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(facts.manager.get_snapshot, "AEMD")
        try:
            assert first_request_started.wait(2), "Synthetic AEMD request did not start"
            second = executor.submit(facts.manager.get_snapshot, "MSFT")
            msft, msft_quality = second.result(timeout=2)
        finally:
            release_first_request.set()
        aemd, aemd_quality = first.result(timeout=2)
    assert not aemd_quality.data_quality_flags and not msft_quality.data_quality_flags
    assert (aemd.symbol, aemd.last, msft.symbol, msft.last) == ("AEMD", 5.05, "MSFT", 8.05)
    assert len(facts.qualifications) == len(facts.requests) == 2
    assert_native_quote_cleanup(facts.native)
    expected = {symbol: (con_id, client_id, epoch, req_id)
                for symbol, con_id, client_id, epoch, req_id in facts.requests}
    assert expected["AEMD"][3] != expected["MSFT"][3]
    assert {"AEMD": snapshot_source_identity(aemd), "MSFT": snapshot_source_identity(msft)} == expected


def test_strict_snapshot_manager_uses_existing_native_scope(source_bound_native_snapshot):
    facts = source_bound_native_snapshot
    values, qualities = facts.manager.batch_snapshots(["AEMD"], expected_client=facts.native,
                                                     expected_connection_epoch=23)
    snapshot = facts.manager.clean_snapshot(values, qualities, "AEMD")
    assert snapshot is values["AEMD"]
    assert snapshot_source_identity(snapshot) == (123, 71, 23, facts.requests[0][4])
    assert_native_quote_cleanup(facts.native)


@pytest.mark.parametrize("problem", ["wrong_client", "wrong_epoch", "missing_epoch", "bool_epoch",
                                     "disconnected", "stopped"])
def test_strict_snapshot_scope_rejection_does_not_resolve_or_send(
        source_bound_native_snapshot, monkeypatch, problem):
    facts = source_bound_native_snapshot
    resolutions = []
    def forbidden_resolution():
        resolutions.append(True)
        raise AssertionError("Strict snapshot may not resolve or create a connection")
    monkeypatch.setattr(facts.wrapper.connection_manager, "get_client", forbidden_resolution)
    expected = facts.native
    epoch = 23
    if problem == "wrong_client":
        expected = object()
    elif problem == "wrong_epoch":
        epoch = 24
    elif problem == "missing_epoch":
        facts.native._position_connection_epoch = None
    elif problem == "bool_epoch":
        epoch = True
    elif problem == "disconnected":
        monkeypatch.setattr(facts.native, "isConnected", lambda: False)
    else:
        facts.native._stop_event.set()
    with pytest.raises(RuntimeError, match="SNAPSHOT_CLIENT_SCOPE_UNAVAILABLE"):
        facts.wrapper.snapshot_stock("AEMD", expected_client=expected, expected_connection_epoch=epoch)
    assert not resolutions and not facts.qualifications and not facts.requests
    assert_native_quote_cleanup(facts.native)


@pytest.mark.parametrize("strict", [False, True])
def test_snapshot_scope_loss_during_actual_request_cannot_become_cached_permission(
        source_bound_native_snapshot, strict):
    facts = source_bound_native_snapshot
    facts.before_quote = lambda symbol: facts.native.connectionClosed()
    with acquisition_scope():
        if strict:
            with pytest.raises(RuntimeError, match="SNAPSHOT_CLIENT_SCOPE_(CHANGED|UNAVAILABLE)"):
                facts.wrapper.snapshot_stock("AEMD", expected_client=facts.native,
                                             expected_connection_epoch=23)
        else:
            raw = facts.wrapper.snapshot_stock("AEMD")
            assert "MD_SOURCE_SCOPE_CHANGED" in raw.data_quality_flags
            assert snapshot_source_identity(raw) == (123, 71, 23, facts.requests[0][4])
            snapshot, quality = facts.manager._translate_snapshot(raw)
            assert facts.manager.clean_snapshot({"AEMD": snapshot}, {"AEMD": quality}, "AEMD") is None
        assert not any(isinstance(key, tuple) and key[0] == "snapshot" for key in cycle_cache())
    assert len(facts.requests) == 1  # Scope loss cannot start another attempt.
    assert_native_quote_cleanup(facts.native)


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("scope_loss", ["connection_epoch", "native_client", "stopped"])
def test_scope_loss_during_type_call_cannot_start_a_quote(
        source_bound_native_snapshot, monkeypatch, strict, scope_loss):
    facts = source_bound_native_snapshot
    clients = [facts.native]
    type_sends = []

    def lose_scope(self, requested_type):
        type_sends.append((requested_type, self._position_connection_epoch))
        if scope_loss == "connection_epoch":
            self.connectionClosed()
        elif scope_loss == "native_client":
            replacement = IbkrClient("127.0.0.1", 7497, 72, 1, "LIVE", True)
            monkeypatch.setattr(replacement, "isConnected", lambda: True)
            replacement._position_connection_epoch = 37
            clients.append(replacement)
            facts.wrapper.ib = replacement
        else:
            self._stop_event.set()

    monkeypatch.setattr(EClient, "reqMarketDataType", lose_scope)
    with acquisition_scope():
        if strict:
            with pytest.raises(RuntimeError, match="SNAPSHOT_CLIENT_SCOPE_(CHANGED|UNAVAILABLE)"):
                facts.wrapper.snapshot_stock("AEMD", expected_client=facts.native,
                                             expected_connection_epoch=23)
        else:
            raw = facts.wrapper.snapshot_stock("AEMD")
            assert "MD_SOURCE_SCOPE_CHANGED" in raw.data_quality_flags
            snapshot, quality = facts.manager._translate_snapshot(raw)
            assert facts.manager.clean_snapshot({"AEMD": snapshot}, {"AEMD": quality}, "AEMD") is None
        assert not any(isinstance(key, tuple) and key[0] == "snapshot" for key in cycle_cache())
    assert_native_quote_cleanup(*clients)
    assert type_sends == [(1, 23)]
    assert len(facts.qualifications) == 1
    assert not facts.requests, facts.requests


def test_legacy_sdk_snapshot_does_not_infer_native_scope():
    raw = client_for(OfflineInsync(lambda ib, tick: sdk_fields(ib))).snapshot_stock(contract())
    snapshot, quality = MarketDataSnapshotManager._translate_snapshot(raw)
    assert raw.con_id == snapshot.con_id == 123
    assert raw.client_id is snapshot.client_id is None
    assert raw.connection_epoch is snapshot.connection_epoch is None


@pytest.mark.parametrize("problem", [None, "snapshots_not_mapping", "quality_not_mapping", "missing_quality",
    "wrong_quality_symbol", "fake_quality", "missing_fields", "error_flags", "malformed_missing",
    "malformed_flags", "wrong_snapshot_symbol", "snapshot_flags"])
def test_clean_snapshot_requires_its_actual_per_symbol_quality(source_bound_native_snapshot, problem):
    facts = source_bound_native_snapshot
    snapshot, quality = facts.manager.get_snapshot("AEMD")
    values, qualities = {"AEMD": snapshot}, {"AEMD": quality}
    if problem == "snapshots_not_mapping":
        values = []
    elif problem == "quality_not_mapping":
        qualities = []
    elif problem == "missing_quality":
        qualities = {}
    elif problem == "wrong_quality_symbol":
        qualities["AEMD"] = replace(quality, symbol="MSFT")
    elif problem == "fake_quality":
        qualities["AEMD"] = SimpleNamespace(symbol="AEMD", missing_fields=[], data_quality_flags=[])
    elif problem == "missing_fields":
        qualities["AEMD"] = replace(quality, missing_fields=["close"])
    elif problem == "error_flags":
        qualities["AEMD"] = replace(quality, data_quality_flags=["MD_TIMEOUT"])
    elif problem == "malformed_missing":
        qualities["AEMD"] = replace(quality, missing_fields=None)
    elif problem == "malformed_flags":
        qualities["AEMD"] = replace(quality, data_quality_flags=None)
    elif problem == "wrong_snapshot_symbol":
        values["AEMD"] = replace(snapshot, symbol="MSFT")
    elif problem == "snapshot_flags":
        values["AEMD"] = replace(snapshot, data_quality_flags=("MD_TIMEOUT",))
    # An unrelated result's failure does not erase this symbol's clean result.
    if isinstance(qualities, dict):
        qualities["UNRELATED"] = SnapshotQuality("UNRELATED", ["last"], ["MD_TIMEOUT"])
    selected = facts.manager.clean_snapshot(values, qualities, "AEMD")
    assert selected is (snapshot if problem is None else None)
    assert_native_quote_cleanup(facts.native)


@pytest.mark.parametrize("name", ["bid", "ask", "last", "close", "volume"])
@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), True, "5.0", -1])
def test_clean_snapshot_rejects_invalid_required_values_even_with_contradictory_clean_quality(
        source_bound_native_snapshot, name, value):
    facts = source_bound_native_snapshot
    snapshot, quality = facts.manager.get_snapshot("AEMD")
    adverse = replace(snapshot, **{name: value})
    assert facts.manager.clean_snapshot({"AEMD": adverse}, {"AEMD": quality}, "AEMD") is None
    assert_native_quote_cleanup(facts.native)


def test_native_batch_cold_worker_does_not_require_optional_async_sdk():
    """Native qualification needs no optional async SDK or worker event loop."""
    import subprocess
    import sys
    import textwrap
    script=textwrap.dedent('''
        import sys
        from types import SimpleNamespace
        from ibapi.client import EClient
        from ibapi.contract import Contract,ContractDetails
        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
        from src.ibkr.market_data_client import MarketDataClient
        from src.market_data.market_data_snapshot_manager import MarketDataSnapshotManager
        from datetime import datetime,timezone
        assert 'sitecustomize' in sys.modules, 'Offline transport guard not inherited'
        assert 'ib_insync' not in sys.modules, 'Optional SDK must initially be absent'
        optional_bootstrap_calls=[]
        def forbid_optional_bootstrap(*args,**kwargs):
            optional_bootstrap_calls.append('bootstrap')
            raise AssertionError('Native qualification must not initialize an async worker loop')
        from src.ibkr import market_data_client as market_module
        market_module.safe_import_ib_insync=forbid_optional_bootstrap
        class ForbidOptionalSDK:
            def find_spec(self,fullname,path=None,target=None):
                if fullname=='ib_insync' or fullname.startswith('ib_insync.'):
                    raise AssertionError('Native qualification must not import the optional async SDK')
        sys.meta_path.insert(0,ForbidOptionalSDK())
        def forbidden(*args,**kwargs):
            raise AssertionError('Synthetic callback boundary must never connect or mutate')
        for name in ('connect','placeOrder','cancelOrder','reqPositions','reqExecutions'):
            setattr(EClient,name,forbidden)
        native=IbkrClient('offline',0,71,.1,'LIVE',True)
        native.isConnected=lambda:True
        requests=[]
        def qualify(self,request_id,requested):
            assert isinstance(requested,Contract), 'Native qualification must use its native descriptor'
            assert (requested.symbol,requested.secType,requested.exchange,requested.currency)==('JPM','STK','SMART','USD')
            contract=Contract();contract.symbol=requested.symbol;contract.conId=123
            contract.secType='STK';contract.exchange='SMART';contract.currency='USD'
            contract.primaryExchange='NASDAQ'
            details=ContractDetails();details.contract=contract
            self.contractDetails(request_id,details);self.contractDetailsEnd(request_id)
        def quote(self,request_id,contract,*args):
            requests.append(request_id)
            self.marketDataType(request_id,1)
            for kind,value in ((1,10.31),(2,10.33),(4,10.32),(9,9.4)):
                self.tickPrice(request_id,kind,value,None)
            self.tickSize(request_id,8,2_000_000)
            self.tickString(request_id,45,str(datetime.now(timezone.utc).timestamp()))
            self.tickSnapshotEnd(request_id)
        EClient.reqContractDetails=qualify;EClient.reqMktData=quote
        EClient.reqMarketDataType=lambda *args:None
        EClient.cancelMktData=lambda *args:None
        wrapper=MarketDataClient(connection_manager=SimpleNamespace(get_client=forbidden),
            allow_direct_connection=False,market_data_type='LIVE',snapshot_timeout_seconds=.1)
        wrapper.ib=native
        manager=MarketDataSnapshotManager(wrapper,max_workers=1)
        values,quality=manager.batch_snapshots(['JPM'],expected_client=native,expected_connection_epoch=0)
        snapshot=manager.clean_snapshot(values,quality,'JPM')
        assert not optional_bootstrap_calls, 'Native qualification attempted optional async bootstrap'
        assert 'ib_insync' not in sys.modules, 'Native path imported the optional async SDK'
        assert snapshot is not None, (quality,wrapper.last_snapshot_debug)
        assert snapshot.last==10.32 and snapshot.snapshot_complete
        assert (snapshot.con_id,snapshot.client_id,snapshot.connection_epoch)==(123,71,0)
        assert len(requests)==1
        assert not native._active_market_req_ids and not native._ticker_by_req_id and not native._market_events
        import threading
        assert not any(thread.name.startswith('ThreadPoolExecutor') for thread in threading.enumerate())
    ''')
    result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr


def test_replacement_reused_request_id_cannot_receive_old_quote_time_provenance(
        source_bound_native_snapshot, monkeypatch):
    facts=source_bound_native_snapshot
    replacement=IbkrClient('127.0.0.1',7497,72,1,'LIVE',True)
    monkeypatch.setattr(replacement,'isConnected',lambda:True)
    replacement._position_connection_epoch=37
    baseline=md.datetime.now(timezone.utc)
    current=[baseline]
    monkeypatch.setattr(md.datetime,'now',classmethod(lambda cls,tz=None:
        cls.fromtimestamp(current[0].timestamp(),timezone.utc)))
    acquire=facts.wrapper._snapshot_stock_uncached
    def acquire_then_replace(*args,**kwargs):
        raw=acquire(*args,**kwargs)
        other=replacement.get_market_snapshot('MSFT')
        assert raw.request_id==other.request_id
        assert 'MD_TIMESTAMP_FUTURE' not in other.data_quality_flags
        facts.wrapper.ib=replacement
        current[0]=baseline-timedelta(seconds=1)
        return raw
    monkeypatch.setattr(facts.wrapper,'_snapshot_stock_uncached',acquire_then_replace)
    with acquisition_scope():result=facts.wrapper.snapshot_stock('AEMD')
    assert snapshot_source_identity(result)==(123,71,23,result.request_id)
    assert {'MD_SOURCE_SCOPE_CHANGED','MD_TIMESTAMP_FUTURE'} <= set(result.data_quality_flags)
    first=result.snapshot_attempts[0]['first_time_rejection']
    assert (first['client_id'],first['connection_epoch'],first['con_id'])==(71,23,123)
    assert first['assessor']=='MarketDataClient.snapshot_stock.return'
    other=replacement._quote_trace.requests[result.request_id]
    assert other['identity']['symbol']=='MSFT' and other['con_id']==456
    assert 'MD_TIMESTAMP_FUTURE' not in other.get('time_assessments',{})
    assert_native_quote_cleanup(facts.native,replacement)


@pytest.mark.parametrize(("fault", "status"), [
    ("none", "COMPLETE"), ("late_price", "COMPLETE"), ("two_contracts", "COMPLETE"),
    ("wrong_end", "MARK_UNQUALIFIED"), ("delayed_tick", "MARK_UNQUALIFIED"),
    ("wrong_contract", "MARK_UNQUALIFIED"), ("foreign_currency", "POSITIONS_UNQUALIFIED"),
    ("drift", "POSITIONS_OR_SCOPE_CHANGED"), ("reconnect", "EVIDENCE_UNAVAILABLE"),
    ("partial", "POSITIONS_UNQUALIFIED"),
])
def test_held_contract_marks_use_real_native_reads(source_bound_native_snapshot, monkeypatch, fault, status):
    from decimal import Decimal
    from threading import Barrier
    from src.market_data import market_data_snapshot_manager as snapshots

    facts = source_bound_native_snapshot
    client = facts.native
    facts.defer_end = True
    monkeypatch.setattr(snapshots, "datetime", native_module.datetime)
    monkeypatch.setattr(client, "is_connected", lambda: True)
    client.managedAccounts("SYNTHETIC_TEST")
    client._position_transport_available = True
    if fault == "wrong_end":
        monkeypatch.setattr(md, "_COMPLETED_SNAPSHOT_TIMEOUT_SECONDS", .01)
    both_quotes_sent = Barrier(2) if fault == "two_contracts" else None
    queries = []
    waits = []

    def capital(req, group, tags):
        assert group == "All"
        if tags == "$LEDGER":
            client.accountSummary(req, "SYNTHETIC_TEST", "CashBalance", "100", "USD")
        else:
            for tag in tags.split(","):
                client.accountSummary(req, "SYNTHETIC_TEST", tag, "100", "USD")
        client.accountSummaryEnd(req)

    def positions(req, account, model):
        queries.append(req)
        contract = Contract()
        contract.conId = 987 if fault == "wrong_contract" else 123
        contract.symbol, contract.secType = "AEMD", "STK"
        contract.currency = "EUR" if fault == "foreign_currency" else "USD"
        quantity = Decimal("-0.250") if fault != "drift" or len(queries) == 1 else Decimal("-0.5")
        client.positionMulti(req, account, model, contract, quantity, 9999)
        if fault == "two_contracts":
            other = Contract()
            other.conId, other.symbol, other.secType, other.currency = 456, "MSFT", "STK", "USD"
            client.positionMulti(req, account, model, other, Decimal("2"), 9999)
        if fault != "partial":
            client.positionMultiEnd(req)

    def wait(timeout):
        import time

        if both_quotes_sent is not None:
            both_quotes_sent.wait(timeout=.5)
            for receipt in facts.requests:
                client.tickSnapshotEnd(receipt[-1])
            return
        if fault == "wrong_end" and waits:
            time.sleep(timeout)
            return
        req = facts.requests[-1][-1]
        waits.append(req)
        if fault == "reconnect":
            client._position_connection_epoch += 1
        if fault == "delayed_tick":
            client.marketDataType(req, 3)
            client.tickPrice(req, 68, 99.0, None)
            client.marketDataType(req, 1)
        client.tickSnapshotEnd(req + 1 if fault == "wrong_end" else req)
        if fault == "late_price":
            client.tickPrice(req, 4, 99.0, None)

    monkeypatch.setattr(client, "reqAccountSummary", capital)
    monkeypatch.setattr(client, "cancelAccountSummary", lambda req: None)
    monkeypatch.setattr(client, "reqPositionsMulti", positions)
    monkeypatch.setattr(client, "cancelPositionsMulti", lambda req: None)
    monkeypatch.setattr(client, "waitOnUpdate", wait)
    # These synthetic account/position callbacks exercise ownership, not a 20 ms
    # scheduler deadline. Only the partial-position case needs a missing end.
    # The wrong-end quote deadline is independently set above.
    client.snapshot_timeout_seconds = .02 if fault == "partial" else 1.0
    result = facts.manager.value_held_contracts(client, expected_account="SYNTHETIC_TEST")
    assert result.status == status
    if status == "COMPLETE":
        assert len(queries) == 2
        if fault == "two_contracts":
            assert len(result.marks) == len(facts.requests) == 2
            other = result.marks[1]
            assert (other.con_id, other.price, other.gross_value) == (456, Decimal("8.05"), Decimal("16.10"))
            assert {mark.request_id for mark in result.marks} == {request[-1] for request in facts.requests}
            for mark in result.marks:
                receipt = client._quote_trace.requests[mark.request_id]
                assert receipt["con_id"] == mark.con_id
                assert receipt["timestamp_input"]["decoded_utc"] == mark.market_timestamp.isoformat()
        else:
            assert len(waits) == len(result.marks) == 1
        mark = result.marks[0]
        assert mark.signed_quantity == Decimal("-0.25")
        assert mark.gross_value == mark.price / 4
        assert mark.price == Decimal("5.05") and mark.currency == "USD" and mark.con_id == 123
        assert mark.market_timestamp <= mark.completed_at
    else:
        assert not result.marks
    assert_native_quote_cleanup(client)


@pytest.mark.parametrize(("case", "status"), [
    ("normal_end", "COMPLETE"),
    ("late_end", "MARK_UNQUALIFIED"),
    ("no_end", "MARK_UNQUALIFIED"),
    ("stale_market", "MARK_UNQUALIFIED"),
    ("closing_read_expires", "EVIDENCE_WINDOW_EXPIRED"),
    ("capital_clock_steps_back", "EVIDENCE_CHRONOLOGY_INVALID"),
    ("outer_deadline", None),
])
def test_completed_holdings_timing_with_five_native_quotes(
        source_bound_native_snapshot, monkeypatch, case, status):
    from src.core import acquisition
    from src.market_data import market_data_snapshot_manager as snapshots

    facts = source_bound_native_snapshot
    client = facts.native
    facts.defer_end = True
    facts.contract_ids.update({"AAA": 301, "BBB": 302, "CCC": 303})
    facts.wrapper.snapshot_timeout_seconds = 5
    client.snapshot_timeout_seconds = 5
    client.managedAccounts("SYNTHETIC_TEST")
    client._position_transport_available = True
    monkeypatch.setattr(client, "is_connected", lambda: True)
    origin = datetime(2026, 11, 11, 13, 1, tzinfo=timezone.utc)
    virtual = SimpleNamespace(seconds=0.0, wall_adjustment=0.0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(origin.timestamp() + virtual.seconds + virtual.wall_adjustment, timezone.utc)

    for module in (native_module, md, snapshots):
        monkeypatch.setattr(module, "datetime", Clock)
    for module in (native_module, md, snapshots, acquisition):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: virtual.seconds))
    offset = 5 if case == "stale_market" else 0
    facts.quote_timestamp = lambda: origin - timedelta(seconds=offset)
    cancelled, phases = [], []
    monkeypatch.setattr(EClient, "cancelMktData", lambda _, req: cancelled.append(req))

    def positions(req, account, model):
        phases.append(("positions", virtual.seconds))
        if len(phases) > 1 and case == "closing_read_expires":
            virtual.seconds = 15.1
        virtual.wall_adjustment = 0
        for symbol, con_id in facts.contract_ids.items():
            row = Contract()
            row.symbol, row.conId, row.secType, row.currency = symbol, con_id, "STK", "USD"
            client.positionMulti(req, account, model, row, -0.25, 999)
        client.positionMultiEnd(req)

    def capital(req, group, tags):
        phases.append((tags, virtual.seconds))
        if case == "capital_clock_steps_back":
            virtual.wall_adjustment = -2
        for tag in ("CashBalance",) if tags == "$LEDGER" else tags.split(","):
            client.accountSummary(req, "SYNTHETIC_TEST", tag, "100", "USD")
        client.accountSummaryEnd(req)
        virtual.seconds += .25

    def complete_cohort():
        assert len(facts.requests) == 5
        virtual.seconds = (6 if case == "outer_deadline" else
                           12.25 if case in {"late_end", "no_end"} else 11)
        if case not in {"outer_deadline", "no_end"}:
            for _, _, _, _, req in facts.requests:
                client.tickSnapshotEnd(req)

    barrier = threading.Barrier(5, action=complete_cohort)
    monkeypatch.setattr(client, "reqPositionsMulti", positions)
    monkeypatch.setattr(client, "cancelPositionsMulti", lambda req: None)
    monkeypatch.setattr(client, "reqAccountSummary", capital)
    monkeypatch.setattr(client, "cancelAccountSummary", lambda req: None)
    monkeypatch.setattr(client, "waitOnUpdate", lambda timeout: barrier.wait(timeout=8))

    if case == "outer_deadline":
        with pytest.raises(acquisition.AcquisitionDeadlineExceeded), acquisition.acquisition_deadline(6):
            facts.manager.value_held_contracts(client, expected_account="SYNTHETIC_TEST")
    else:
        result = facts.manager.value_held_contracts(client, expected_account="SYNTHETIC_TEST")
        assert result.status == status
        if status == "COMPLETE":
            assert len(result.marks) == 5
            assert [stamp for _, stamp in phases] == [0, 11, 11.25, 11.5]
            assert result.capital.currency_evidence.completed_at == origin + timedelta(seconds=11)
            assert all(mark.market_timestamp == origin and
                       mark.completed_at == origin + timedelta(seconds=11) for mark in result.marks)
        else:
            assert result.marks == ()
    assert len(facts.qualifications) == len(facts.requests) == 5
    assert set(cancelled) == ({row[-1] for row in facts.requests} if case in {"no_end", "outer_deadline"} else set())
    assert_native_quote_cleanup(client)
    assert not client._position_queries


def test_live_stock_volume_is_joined_to_exact_comparator_and_current_request(native, monkeypatch):
    from src.domain.volume_evidence import ross_entry_volume_rejection, verified_volume_shares

    selected = contract()
    selected.primaryExchange = "NASDAQ"
    monkeypatch.setattr(native, "resolve_contract", lambda symbol: SimpleNamespace(contract=selected))
    monkeypatch.setattr(native, "isConnected", lambda: True)
    monkeypatch.setattr(native, "serverVersion", lambda: 157)
    market_volume = [39018]
    tick_type = [8]
    market_at = datetime.now(timezone.utc)
    def send(self, req, *args):
        self.marketDataType(req, 1)
        for kind, value in [(1, 5.0), (2, 5.1), (4, 5.05), (9, 4.8)]:
            self.tickPrice(req, kind, value, None)
        self.tickSize(req, tick_type[0], market_volume[0])
        self.tickString(req, 45, str(market_at.timestamp()))
        self.tickSnapshotEnd(req)

    monkeypatch.setattr(EClient, "reqMktData", send)
    quote = native.get_market_snapshot(selected.symbol)
    unknown = quote.volume_evidence
    assert unknown["raw_value"] == 39018
    assert unknown["tick_type"] == 8
    assert unknown["request_id"] == quote.request_id
    assert unknown["con_id"] == selected.conId
    assert verified_volume_shares(unknown) is None
    intent = dict(strategy_name="ross_momentum", symbol=selected.symbol,
                  volume_evidence=unknown)
    assert ross_entry_volume_rejection(intent, "PAPER") == "ROSS_VOLUME_UNIT_UNVERIFIED"
    assert ross_entry_volume_rejection(intent, "READ_ONLY") is None

    comparator_scope = dict(con_id=selected.conId, observed_at=datetime.now(timezone.utc))
    assert not native.verify_us_stock_share_volume(
        unknown, reference_shares=3_901_800, send_us_stock_market_data_in_lots=False, **comparator_scope,
    )
    assert verified_volume_shares(native.get_market_snapshot(selected.symbol).volume_evidence) is None
    latest = native.get_market_snapshot(selected.symbol).volume_evidence
    assert not native.verify_us_stock_share_volume(
        latest, reference_shares=39018, send_us_stock_market_data_in_lots=True, **comparator_scope,
    )
    assert native.verify_us_stock_share_volume(
        latest, reference_shares=39018, send_us_stock_market_data_in_lots=False, **comparator_scope,
    )
    sample = native.get_market_snapshot(selected.symbol).volume_evidence
    assert verified_volume_shares(sample) == 39018
    assert native.ross_volume_source_current(sample)
    runtime_rth_phases = ("RTH_OPEN", "OPENING_0_30", "MORNING", "MIDDAY", "LATE", "POWER_HOUR")
    for phase in runtime_rth_phases:
        weak = dict(sample, scanner_session=phase, scanner_execution_eligible=True)
        assert ross_entry_volume_rejection(dict(intent, volume_evidence=weak), "PAPER") == "ROSS_VOLUME_BELOW_STOCK_SELECTION_MINIMUM"

    market_volume[0] = 1_000_000
    sample = client_for(native).snapshot_stock(selected).volume_evidence
    good = dict(sample, scanner_session="OPENING_0_30", scanner_execution_eligible=True)
    for phase in runtime_rth_phases:
        candidate = dict(intent, volume_evidence=dict(good, scanner_session=phase))
        assert ross_entry_volume_rejection(candidate, "PAPER", con_id=selected.conId) is None
    assert native.ross_volume_source_current(good)

    doubled = dict(good, shares=100 * good["raw_value"])
    assert ross_entry_volume_rejection(dict(intent, volume_evidence=doubled), "PAPER") == "ROSS_VOLUME_UNIT_UNVERIFIED"
    assert not native.ross_volume_source_current(doubled)
    assert ross_entry_volume_rejection(dict(intent, volume_evidence=good), "PAPER", con_id=selected.conId + 1) == "ROSS_VOLUME_SCOPE_MISMATCH"
    degraded = dict(good, scanner_execution_eligible=False)
    assert ross_entry_volume_rejection(dict(intent, volume_evidence=degraded), "PAPER") == "ROSS_VOLUME_SCANNER_EXECUTION_INELIGIBLE"

    selected.conId += 1
    assert verified_volume_shares(native.get_market_snapshot(selected.symbol).volume_evidence) is None
    selected.conId -= 1
    tick_type[0] = 74
    delayed = native.get_market_snapshot(selected.symbol).volume_evidence
    assert delayed["tick_type"] == 74 and verified_volume_shares(delayed) is None
    assert not native.ross_volume_source_current(good)
    native._invalidate_position_queries()
    assert not native.ross_volume_source_current(good)


@pytest.mark.parametrize("replace_after_preflight,conflict", [
    (False, None), (True, None), (False, "original"), (False, "latest"), (False, "history"),
])
def test_private_exact_contract_calibration_binds_fresh_ticks_and_native_completed_adv20(
        native, monkeypatch, tmp_path, replace_after_preflight, conflict):
    from hashlib import sha256
    import json
    from src.domain.volume_evidence import ross_entry_volume_rejection, verified_volume_shares
    from src.ibkr.volume_calibration import prepare_paper_volume_calibration

    selected = contract()
    selected.primaryExchange = "NASDAQ"
    monkeypatch.setattr(native, "resolve_contract", lambda symbol: SimpleNamespace(contract=selected))
    monkeypatch.setattr(native, "isConnected", lambda: True)
    monkeypatch.setattr(native, "serverVersion", lambda: 157)
    pacing_now = [100.0]
    monkeypatch.setattr(native, "_historical_pacing_now", lambda: pacing_now[0])
    # This volume-calibration test advances only its synthetic monotonic pacing
    # clock; durable wall-clock recovery is covered independently.
    monkeypatch.setattr(native._historical_pacing_owner, "reserve", lambda **_kwargs: None)
    history_dates = [
        (datetime.now().date() - timedelta(days=28 - index)).strftime("%Y%m%d")
        for index in range(20)
    ]
    previous = history_dates[-1]
    volume = [1_500_000]
    def send_quote(self, req, *args):
        trade_time = str(datetime.now(timezone.utc).timestamp())
        self.marketDataType(req, 1)
        self.tickPrice(req, 4, 5.05, None)
        self.tickSize(req, 8, volume[0])
        self.tickString(req, 45, trade_time)
        self.tickSnapshotEnd(req)
    def send_history(self, req, *args):
        for trading_date in history_dates:
            self.historicalData(req, SimpleNamespace(date=trading_date, volume=86_400))
        self.historicalDataEnd(req, "", "")
    monkeypatch.setattr(EClient, "reqMktData", send_quote)
    monkeypatch.setattr(EClient, "reqHistoricalData", send_history)
    original = native.get_market_snapshot(selected.symbol).volume_evidence
    previous_daily = native.reqHistoricalData(selected, durationStr="35 D")
    assert previous_daily.volume_basis["unit"] == "UNKNOWN"
    assert previous_daily.volume_basis["request_duration"] == "35 D"
    assert previous_daily.volume_basis["sample_count"] == 20
    assert previous_daily.volume_basis["selected_dates"] == tuple(
        datetime.strptime(value, "%Y%m%d").date().isoformat() for value in history_dates
    )
    probe = tmp_path / "volume-probe.json"
    comparison = tmp_path / "tws-observations.json"
    witness = tmp_path / "volume-witness.json"
    probe.write_text(json.dumps({
        "watchlist": original,
        "history": {**previous_daily.volume_basis, "bars": [[previous, 86_400]]},
    }))
    observed = {
        "tws_build": "10.37.1", "con_id": 123, "watchlist_observed_at": original["received_at_utc"],
        "watchlist_shares": 1_500_000, "historical_bar_date": previous,
        "historical_bar_shares": 86_400, "watchlist_shares_setting": True, "historical_shares_setting": True,
    }
    comparison.write_text(json.dumps(dict(observed, historical_bar_shares=864)))
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_VOLUME_HISTORICAL_COMPARISON_MISMATCH"):
        prepare_paper_volume_calibration(probe, comparison, witness)
    assert not witness.exists()
    comparison.write_text(json.dumps(observed))
    prepare_paper_volume_calibration(probe, comparison, witness)
    monkeypatch.setenv("ROSS_PAPER_RELEASE_ENABLED", "1")
    monkeypatch.setenv("ROSS_TWS_VOLUME_COMPARATOR_PATH", str(witness))
    checked = witness.read_bytes()
    monkeypatch.setenv("ROSS_TWS_VOLUME_CALIBRATION_SHA256", sha256(checked).hexdigest())
    if replace_after_preflight:
        witness.write_bytes(checked + b"\n")
        assert verified_volume_shares(native.get_market_snapshot(selected.symbol).volume_evidence) is None
        witness.write_bytes(checked)
        assert verified_volume_shares(native.get_market_snapshot(selected.symbol).volume_evidence) is None
        return

    # Later watchlist data uses today's calibration and its own fresh receipt.
    volume[0] = 1_650_000
    live = native.get_market_snapshot(selected.symbol).volume_evidence
    assert verified_volume_shares(live) == 1_650_000
    assert live["request_id"] != original["request_id"]
    pacing_now[0] += 15.0  # The second identical history request is pacing-eligible.
    adv20 = native.reqHistoricalData(selected, durationStr="35 D")
    assert adv20.volume_basis["unit"] == "SHARES"
    assert adv20.volume_basis["contract_identity"]["con_id"] == selected.conId
    assert adv20.volume_basis["request_duration"] == "35 D"
    assert adv20.volume_basis["sample_count"] == 20
    evidence = dict(live, scanner_session="OPENING_0_30", scanner_execution_eligible=True)
    intent = dict(strategy_name="ross_momentum", symbol=selected.symbol, volume_evidence=evidence)
    assert ross_entry_volume_rejection(intent, "PAPER") == "ROSS_RVOL_ADV20_UNIT_UNVERIFIED"
    monkeypatch.delenv("ROSS_PAPER_RELEASE_ENABLED")
    assert ross_entry_volume_rejection(intent, "PAPER") == "ROSS_RVOL_ADV20_UNIT_UNVERIFIED"
    evidence["adv20_volume_basis"] = dict(adv20.volume_basis, connection_epoch=4)
    assert ross_entry_volume_rejection(intent, "PAPER") == "ROSS_RVOL_ADV20_BASIS_MISMATCH"
    evidence["adv20_volume_basis"] = adv20.volume_basis
    assert ross_entry_volume_rejection(intent, "PAPER") is None
    assert native.ross_volume_source_current(evidence)
    for field in ("request_id", "average", "sample_count", "con_id"):
        basis = dict(adv20.volume_basis)
        basis[field] = float(basis[field])
        assert not native.ross_volume_source_current(dict(evidence, adv20_volume_basis=basis))
    for invalid_id in ([], {}):
        basis = dict(adv20.volume_basis, request_id=invalid_id)
        assert not native.ross_volume_source_current(dict(evidence, adv20_volume_basis=basis))
    assert native.ross_volume_source_current(evidence)
    if conflict:
        latest = native.get_market_snapshot(selected.symbol).volume_evidence
        assert latest["request_id"] != evidence["request_id"]
        assert native.ross_volume_source_current(evidence)
        collided = {"original": evidence, "latest": latest, "history": adv20.volume_basis}[conflict]
        native._observe_order_id(collided["request_id"])
        assert native._request_id_conflicted(collided["request_id"])
        assert not native.ross_volume_source_current(evidence)
        return

    selected.conId = 456
    assert verified_volume_shares(native.get_market_snapshot(selected.symbol).volume_evidence) is None
    assert native.reqHistoricalData(selected, durationStr="35 D").volume_basis["unit"] == "UNKNOWN"
    selected.conId = 123
    witness.write_text(witness.read_text() + "\n")
    assert not native.ross_volume_source_current(evidence)
    native._invalidate_position_queries()
    assert verified_volume_shares(native.get_market_snapshot(selected.symbol).volume_evidence) is None
