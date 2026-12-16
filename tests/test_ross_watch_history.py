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
