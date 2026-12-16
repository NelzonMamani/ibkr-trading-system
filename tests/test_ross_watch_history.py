from datetime import datetime, timezone, timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from ibapi.contract import Contract

from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.config.runtime_config import RunMode
from src.core.acquisition import (AcquisitionCancelled, acquisition_deadline, acquisition_scope,
                                  bounded_timeout, contract_key, cycle_cache)
from src.ibkr.market_data_client import (MarketDataClient, HistoricalDataResult, historical_request_spec,
                                         historical_bar_facts)
from src.market_data.candidate_identity import CandidateIdentity
from src.scanner.ross_watch_history import acquire_watch_history

NOW = datetime(2026, 12, 16, 15, 21, 39, tzinfo=timezone.utc)
ROW = dict(symbol="TEST", con_id=789, primary_exchange="NASDAQ", exchange="SMART",
           local_symbol="TEST", instrument_type="STK", currency="USD")


@pytest.fixture
def scope():
    native = object.__new__(IbkrClient)
    native._position_connection_epoch = 2
    native.client_id = native.clientId = 71
    native.isConnected = lambda: True
    native._stop_event = Event()
    native.readonly_enabled = True
    client = object.__new__(MarketDataClient)
    client.ib = native
    contract = Contract()
    contract.symbol = contract.localSymbol = "TEST"
    contract.conId = 789
    contract.primaryExchange = "NASDAQ"
    contract.exchange, contract.currency, contract.secType = "SMART", "USD", "STK"
    identity = CandidateIdentity.from_contract(contract)
    calls, overrides = [], {}

    def send(target, **kw):
        calls.append((target, kw, bounded_timeout(10)))
        bars = tuple(SimpleNamespace(date=str(int(NOW.timestamp())-39-n*60),
                     open=1., high=2., low=.99, close=1.5, volume=400, wap=1.22) for n in range(60, 0, -1))
        spec = historical_request_spec(end_date_time="20261216-15:21:00", duration_str="3600 S",
            bar_size_setting="1 min", what_to_show="TRADES", use_rth=0, format_date=2,
            keep_up_to_date=False, chart_options=[])
        return HistoricalDataResult(**{**dict(status="COMPLETE_BARS", bars=bars, end_received=True,
            request_id=5, source_bar_count=60, raw_source_waps=(1.22,)*60, raw_source_bars=historical_bar_facts(bars),
            contract_identity=identity, dispatched_contract_identity=identity, request_spec=spec), **overrides})

    native.reqHistoricalData = send
    defaults = dict(watch=[dict(ROW)], focus=[], market_data_client=client, run_mode=RunMode.READ_ONLY,
                    provider=SimpleNamespace(source_name="IBKR", market_data_client=client),
                    deadline_s=None, as_of=NOW)
    native.test_client = client
    with acquisition_scope():
        cycle_cache()[("qualified", id(client), contract_key(contract), id(native), 2, 71)] = [contract]
        yield lambda **kw: acquire_watch_history(**{**defaults, **kw}), calls, native, overrides


def test_single_request_minute_cutoff_and_cooldown(scope):
    acquire, calls, _, _ = scope
    result, status = acquire(watch=[dict(ROW, symbol="FOCUS"), ROW, dict(ROW, symbol="SECOND")], focus=[{"symbol": "FOCUS"}])
    assert status == "COMPLETE_BARS"
    assert len(result["TEST"]) == 60
    assert result["TEST"][-1].timestamp == NOW.replace(second=0) - timedelta(minutes=1)
    assert acquire() == ({}, "COOLDOWN")
    (contract, params, timeout), = calls
    assert contract.conId == 789 and 0 < timeout <= 2
    assert params == dict(endDateTime="20261216-15:21:00", durationStr="3600 S",
                          barSizeSetting="1 min", whatToShow="TRADES", useRTH=False, formatDate=2)


@pytest.mark.parametrize("kw", [
    {"run_mode": RunMode.PAPER}, {"run_mode": RunMode.LIVE}, {"focus": [ROW]},
    {"deadline_s": 0}, {"deadline_s": float("nan")}, {"as_of": NOW.replace(tzinfo=None)},
    {"watch": [dict(ROW, con_id=True)]}, {"watch": [dict(ROW, con_id=790)]},
    {"watch": [dict(ROW, primary_exchange="NYSE")]}, {"watch": [dict(ROW, halted=True)]},
    {"watch": [dict(ROW, con_id_is_synthetic=True)]}, {"provider": None},
])
def test_refuse_before_dispatch(scope, kw):
    acquire, calls, _, _ = scope
    assert not acquire(**kw)[0] and not calls


@pytest.mark.parametrize("patch", [
    {"end_received": False}, {"request_spec": None}, {"dispatched_contract_identity": None},
    {"raw_source_bars": ()}, {"source_bar_count": 1}, {"status": "TIMEOUT"},
])
def test_refuse_partial_or_unbound(scope, patch):
    acquire, calls, _, overrides = scope
    overrides.update(patch)
    assert not acquire()[0] and len(calls) == 1


def test_outer_deadline_no_renewal_and_cancellation(scope):
    acquire, calls, native, _ = scope
    from time import monotonic
    with acquisition_deadline(monotonic() + .2):
        assert acquire() == ({}, "INSUFFICIENT_BUDGET")
    assert not calls

    def stop(*args, **kwargs):
        raise AcquisitionCancelled()

    native.reqHistoricalData = stop
    with pytest.raises(AcquisitionCancelled):
        acquire()


def test_reconnect_after_dispatch(scope):
    acquire, calls, native, _ = scope
    send = native.reqHistoricalData

    def changed(*args, **kwargs):
        native._position_connection_epoch += 1
        return send(*args, **kwargs)

    native.reqHistoricalData = changed
    assert not acquire()[0] and len(calls) == 1


def test_reject_stale_qualification_and_writable_clients(scope):
    acquire, calls, native, _ = scope
    native.readonly_enabled = False
    assert not acquire()[0]
    native.readonly_enabled = True
    native._position_connection_epoch += 1
    assert not acquire()[0] and not calls


def test_qualified_non_native_descriptor_copied_without_requalification(scope):
    acquire, calls, _, _ = scope
    (key, values), = cycle_cache().items()
    source = SimpleNamespace(**vars(values[0]))
    cycle_cache()[key] = [source]
    assert acquire()[1] == "COMPLETE_BARS"
    assert type(calls[0][0]) is Contract and contract_key(calls[0][0]) == contract_key(source)


def test_duplicate_ticker_must_not_share_chart(scope):
    acquire, calls, _, _ = scope
    assert not acquire(watch=[ROW, dict(ROW, con_id=5)])[0] and not calls


def test_next_sampling_window_rotates_after_failed_request(scope, monkeypatch):
    from copy import deepcopy
    from time import monotonic
    from src.scanner import ross_watch_history
    acquire, calls, native, overrides = scope
    key, = cycle_cache()
    other = deepcopy(cycle_cache()[key][0])
    other.conId = 790
    other.localSymbol = other.symbol = "SECOND"
    cycle_cache()[(*key[:2], contract_key(other), *key[3:])] = [other]
    rows = [ROW, dict(ROW, con_id=790, symbol="SECOND", local_symbol="SECOND")]
    overrides["status"] = "TIMEOUT"
    assert not acquire(watch=rows)[0]
    future = monotonic() + 61
    monkeypatch.setattr(ross_watch_history, "monotonic", lambda: future)
    assert not acquire(watch=rows)[0]
    assert [call[0].symbol for call in calls] == ["TEST", "SECOND"]


def test_native_response_to_ross_archive_summary(scope, monkeypatch, tmp_path, capsys):
    from zipfile import ZipFile
    from scripts.certification.ross_shadow_summary import summarize
    from src.scanner import scanner_runner

    _, calls, native, _ = scope
    client = native.test_client
    row = dict(ROW, session="MORNING", last_price=1.5, pct_change=25, bid=1.49,
               ask=1.5, vwap=1.4, volume=400000, scanner_rvol=15, float_shares=1500000,
               expected_phase_volume=30000, catalyst_status="DATA_UNAVAILABLE",
               focus_drop_reason="DROP_CATALYST_UNAVAILABLE",
               data_quality_flags=["VOLUME_UNIT_UNVERIFIED", "NEWS_DELAYED"])
    monkeypatch.setattr(scanner_runner, "_utc_now", lambda: NOW)
    scanner_runner._trace_ross_watch(
        [row], [row], [], {"TEST": {"acquisition_health": "degraded"}},
        run_mode=RunMode.READ_ONLY, policy="ROSS_MOMENTUM", strategy="ross_momentum",
        mock=False, cycle=1, drop_ledger={}, market_data_client=client,
        provider=SimpleNamespace(source_name="IBKR", market_data_client=client),
        deadline_s=None, as_of=None, inputs=None, costs=None, priors=None)
    log = capsys.readouterr().out
    assert len(calls) == 1 and "status=COMPLETE_BARS charts=1" in log
    with ZipFile(tmp_path / "capture.zip", "w") as archive:
        archive.writestr("terminal/stdout.log", log)
    with ZipFile(tmp_path / "capture.zip") as archive:
        report = summarize(archive.read("terminal/stdout.log").decode().splitlines())
    assert report["errors"] == 0
    assert report["watch_only_replay_status"] == {"EVALUATED": 1}
    assert report["watch_only_technical_review_occurrences"] == 0
    assert report["missing"] == {"rvol": 1, "catalyst": 1}


@pytest.mark.parametrize("detached,expected", [
    ((1.22,)*60, 1.22), (None, None), ((1.22,)*59, None),
    ((1.22,)*59+(1.21,), None), ((1.22,)*59+(True,), None),
])
def test_native_wap_must_match_detached_values(scope, detached, expected):
    from src.strategies.ross_momentum.patterns.watch_chart import build_watch_chart
    acquire, _, _, overrides = scope
    overrides["raw_source_waps"] = detached
    bars, status = acquire()
    assert status == "COMPLETE_BARS"
    chart = build_watch_chart(dict(ROW, session="MORNING"), bars["TEST"], as_of=NOW)
    assert chart.indicators.vwap == expected
    assert chart.indicator_provenance == ({"vwap": "IBKR_TRADES_1M_WAP_RTH"} if expected else {})


def test_late_session_expands_one_request_only(scope):
    acquire, calls, _, _ = scope
    # The fixture returns a mismatched original request. Never accept it.
    assert not acquire(as_of=NOW+timedelta(hours=2))[0]
    assert len(calls) == 1
    assert calls[0][1]["durationStr"] == "10260 S"


def test_half_day_close_veto_before_dispatch(scope, monkeypatch):
    from src.market_data import session_pct_change
    original = session_pct_change.get_config
    monkeypatch.setattr(session_pct_change, "get_config",
                        lambda key: {NOW.date()} if key == "MARKET_HALF_DAYS" else original(key))
    acquire, calls, _, _ = scope
    assert acquire(as_of=NOW.replace(hour=18, minute=0, second=0)) == ({}, "SESSION_CLOSED")
    assert not calls


@pytest.mark.parametrize("stamp", ["20261216 15:20:00", 1797434400.01, True, 1797434401])
def test_bad_native_time_rejected_before_projection(scope, stamp):
    acquire, _, native, _ = scope
    original = native.reqHistoricalData

    def send(*args, **kwargs):
        from dataclasses import replace
        result = original(*args, **kwargs)
        result.bars[-1].date = stamp
        return replace(result, raw_source_bars=historical_bar_facts(result.bars))

    native.reqHistoricalData = send
    assert acquire() == ({}, "INVALID_BARS")


def _refine(native, **kw):
    from src.scanner.ross_watch_history import acquire_watch_ten_seconds
    client = native.test_client
    options = dict(row=ROW, focus=[], market_data_client=client, run_mode=RunMode.READ_ONLY,
                   provider=SimpleNamespace(source_name="IBKR", market_data_client=client),
                   deadline_s=None, as_of=NOW)
    return acquire_watch_ten_seconds(**{**options, **kw})


@pytest.mark.parametrize("defect", [None, "partial", "forming", "bad_price", "reused_id", "duplicate"])
def test_ten_second_binding_and_budget(scope, defect):
    from src.scanner.ross_watch_history import WatchTenSeconds
    acquire, calls, native, _ = scope
    assert _refine(native) == ((), "NO_MINUTE_CAPTURE")
    assert acquire()[0]
    old = native.reqHistoricalData

    def send(target, **kw):
        from dataclasses import replace
        receipt = old(target, **kw)
        spec = historical_request_spec(end_date_time="20261216-15:21:30", duration_str="300 S",
            bar_size_setting="10 secs", what_to_show="TRADES", use_rth=0, format_date=2,
            keep_up_to_date=False, chart_options=[])
        bars = tuple(SimpleNamespace(date=str(int(NOW.timestamp())-9-n*10),
                     open=1., high=2., low=.99, close=1.5, volume=400) for n in range(30, 0, -1))
        if defect == "partial":
            bars = bars[1:]
        if defect == "forming":
            bars[-1].date = str(int(NOW.timestamp())-9)
        if defect == "duplicate":
            bars[-1].date = bars[-2].date
        if defect == "bad_price":
            bars[-1].close = 3
        return replace(receipt, bars=bars, request_id=5 if defect == "reused_id" else 6,
                       source_bar_count=len(bars), request_spec=spec, raw_source_bars=historical_bar_facts(bars))

    native.reqHistoricalData = send
    result, status = _refine(native)
    assert len(calls) == 2 and calls[1][2] <= calls[0][2]
    assert calls[1][1]["barSizeSetting"] == "10 secs"
    assert calls[1][1]["endDateTime"] == "20261216-15:21:30"
    if defect:
        assert not result and status != "COMPLETE_BARS"
    else:
        assert status == "COMPLETE_BARS" and len(result) == 30
        assert all(type(b) is WatchTenSeconds and b.symbol == "TEST" and b.con_id == 789 for b in result)
        assert result[-1].timestamp == NOW.replace(second=20)
    assert _refine(native) == ((), "NO_MINUTE_CAPTURE")
    assert acquire() == ({}, "COOLDOWN")


@pytest.mark.parametrize("kw", [
    {"focus": [ROW]}, {"run_mode": RunMode.LIVE}, {"run_mode": RunMode.PAPER},
    {"as_of": NOW + timedelta(seconds=1)}, {"row": dict(ROW, con_id=790)}, {"deadline_s": 0},
])
def test_ten_second_scope_veto(scope, kw):
    acquire, calls, native, _ = scope
    assert acquire()[0]
    assert not _refine(native, **kw)[0] and len(calls) == 1


def test_bound_minute_and_ten_second_receipts_reach_summary_without_focus(scope, monkeypatch, capsys):
    """Only the native response is synthetic. Use both actual acquisition adapters."""
    from dataclasses import replace
    import json
    from scripts.certification.ross_shadow_summary import summarize
    from src.scanner import scanner_runner
    from test_ross_watch_patterns import sample

    _, calls, native, _ = scope
    _, structure = sample()
    raw_send = native.reqHistoricalData

    def send(contract, **kw):
        base = raw_send(contract, **kw)
        if kw["barSizeSetting"] == "1 min":
            for bar in base.bars:
                bar.high, bar.low, bar.open, bar.close = 2.8, 1.99, 2., 2.
            for bar, candle in zip(base.bars[-20:], structure.candles):
                for key in ("open", "high", "low", "close", "volume"):
                    setattr(bar, key, getattr(candle, key))
            for bar in base.bars:
                bar.wap = bar.close
            return replace(base, raw_source_bars=historical_bar_facts(base.bars),
                           raw_source_waps=tuple(b.wap for b in base.bars))
        bars = tuple(SimpleNamespace(date=str(int(NOW.timestamp())-9-n*10),
                     open=2.28, high=2.31, low=2.27, close=2.30, volume=50) for n in range(30, 0, -1))
        spec = historical_request_spec(end_date_time="20261216-15:21:30", duration_str="300 S",
            bar_size_setting="10 secs", what_to_show="TRADES", use_rth=0, format_date=2,
            keep_up_to_date=False, chart_options=[])
        return replace(base, bars=bars, request_id=6, source_bar_count=30, request_spec=spec,
                       raw_source_bars=historical_bar_facts(bars))

    native.reqHistoricalData = send
    client = native.test_client
    row = dict(ROW, session="MORNING", last_price=2.28, bid=2.27, ask=2.28, universe_rank=1,
               pct_change=15, float_shares=1500000, volume=1500000, scanner_rvol=15,
               expected_phase_volume=100000, catalyst_status="DATA_UNAVAILABLE",
               focus_drop_reason="DROP_CATALYST_UNAVAILABLE", data_quality_flags=["NEWS_DELAYED"])
    monkeypatch.setattr(scanner_runner, "_utc_now", lambda: NOW)
    focus = []
    scanner_runner._trace_ross_watch(
        [row], [row], focus, {"TEST": {"acquisition_health": "degraded"}},
        run_mode=RunMode.READ_ONLY, policy="ROSS_MOMENTUM", strategy="ross_momentum",
        mock=False, cycle=1, drop_ledger={}, market_data_client=client,
        provider=SimpleNamespace(source_name="IBKR", market_data_client=client),
        deadline_s=None, as_of=None, inputs=None, costs=None, priors=None)
    lines = capsys.readouterr().out.splitlines()
    result, = [json.loads(x.partition(" ")[2]) for x in lines if x.startswith("[ROSS][SHADOW_V1] ")]
    assert result["chart"]["vwap_source"] == "IBKR_TRADES_1M_WAP_RTH"
    assert [kw["barSizeSetting"] for _, kw, _ in calls] == ["1 min", "10 secs"], result
    assert result["refinement_status"] == "COMPLETE_BARS"
    assert not focus and not result["focused"] and not result["pattern_review"]["execution_allowed"]
    summary = summarize(lines, include_symbols=True)
    assert summary["errors"] == 0
    assert summary["watch_only_evidence_by_symbol"]["TEST"]["trigger_reviews_by_cost_basis"]["OFFLINE_MODEL"]["CONFIRMED"] >= 1


@pytest.mark.parametrize("waps", [None, (), (0.,) * 60, (1.23,) * 60])
def test_missing_or_untrusted_wap_preserves_minute_identity(scope, waps):
    from src.scanner.ross_watch_history import WatchMinute
    acquire, _, _, overrides = scope
    overrides["raw_source_waps"] = waps
    result, status = acquire()
    assert status == "COMPLETE_BARS"
    assert all(type(bar) is WatchMinute and bar.symbol == "TEST" and bar.con_id == 789
               and bar.wap is None for bar in result["TEST"])
