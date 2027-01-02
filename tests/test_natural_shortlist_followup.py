"""Offline probes for demonstrated natural-pass blockers; no transport."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest

from src.core.acquisition import AcquisitionCancelled, acquisition_scope, cycle_cache
from src.ibkr.market_data_client import MarketDataClient
from src.scanner import scanner_runner as scanner


def context(age=30, symbol='ONE'):
    return dict(symbol=symbol, quote_timestamp_utc=(datetime.now(timezone.utc)-timedelta(seconds=age)).isoformat(),
                data_quality_flags=[], eligibility_reason_codes=[], con_id=123, quote_timestamp_source="LAST_TRADE",
                focus_eligible=True, execution_eligible=True)


def test_explicit_refresh_retains_other_cycle_caches_and_broker_time(monkeypatch):
    md = MarketDataClient(connection_manager=NS(), allow_direct_connection=False)
    old, new = context(), context(age=0)
    samples = [NS(timestamp_utc=x['quote_timestamp_utc'], data_quality_flags=[]) for x in (old, new)]
    calls = []
    def acquire(symbol):
        calls.append(symbol)
        return samples[len(calls)-1]
    monkeypatch.setattr(md, '_snapshot_stock_uncached', acquire)
    with acquisition_scope(lambda: False):
        cache = cycle_cache()
        cache[('qualified', 'sentinel')] = identity = object()
        cache[('history', '25 D')] = history = object()
        assert md.snapshot_stock('ONE') is samples[0]
        assert md.snapshot_stock('ONE') is samples[0]
        assert md.snapshot_stock('ONE', refresh=True) is samples[1]
        assert md.snapshot_stock('ONE') is samples[1]
        assert cache[('qualified', 'sentinel')] is identity
        assert cache[('history', '25 D')] is history
    assert calls == ['ONE', 'ONE']
    assert samples[1].timestamp_utc == new['quote_timestamp_utc']


@pytest.mark.parametrize('new_age,expected_stale', [(0, False), (30, True)])
def test_shortlist_refresh_rebuilds_then_rechecks_age(monkeypatch, new_age, expected_stale, capsys):
    original = context()
    refreshed = context(age=new_age)
    quote = NS(symbol='ONE', timestamp_utc=refreshed['quote_timestamp_utc'], timestamp_source='LAST_TRADE')
    calls = []
    provider = NS(refresh_quote=lambda symbol: calls.append(symbol) or quote)
    def rebuild(*args, **kwargs):
        assert kwargs['quote_override'] is quote
        return refreshed.copy()
    monkeypatch.setattr(scanner, '_build_symbol_context', rebuild)
    scanner._refresh_shortlisted_quote(original, provider, 'RTH', {})
    assert calls == ['ONE']
    assert original['quote_timestamp_utc'] == refreshed['quote_timestamp_utc']
    assert bool(scanner._stale_market_data_drop(original)) is expected_stale
    expected = 'DROP_STALE_MARKET_DATA' if expected_stale else 'NONE'
    assert f'time_drop={expected} ' in capsys.readouterr().out


@pytest.mark.parametrize('failure', ['exception', 'identity', 'symbol', 'missing'])
def test_failed_or_invalid_refresh_cannot_revive_stale_quote(monkeypatch, failure):
    original = context()
    old_stamp = original['quote_timestamp_utc']
    def refresh(symbol):
        if failure == 'exception':
            raise OSError('fixture transport failure')
        return NS(symbol='OTHER' if failure == 'symbol' else 'ONE', timestamp_utc=context(age=0)['quote_timestamp_utc'], timestamp_source='LAST_TRADE')
    rebuilt = context(age=0)
    if failure == 'identity':
        rebuilt['con_id'] = 456
    monkeypatch.setattr(scanner, '_build_symbol_context', lambda *a, **kw: None if failure == 'missing' else rebuilt)
    scanner._refresh_shortlisted_quote(original, NS(refresh_quote=refresh), 'RTH', {})
    assert original['quote_timestamp_utc'] == old_stamp
    assert scanner._stale_market_data_drop(original) == 'DROP_STALE_MARKET_DATA'
    assert original['focus_eligible'] is False


def test_fresh_shortlist_has_no_extra_request():
    scanner._refresh_shortlisted_quote(context(age=0), NS(refresh_quote=lambda _: pytest.fail('unnecessary request')), 'RTH', {})


def test_refresh_cancellation_is_not_provider_failure():
    stopped = False
    def refresh(_):
        nonlocal stopped
        stopped = True
        return NS(symbol='ONE')
    with pytest.raises(AcquisitionCancelled), acquisition_scope(lambda: stopped):
        scanner._refresh_shortlisted_quote(context(), NS(refresh_quote=refresh), 'RTH', {})


@pytest.mark.parametrize('bad_field,bad_value', [(None, None), ('last_price', 0.01), ('pct_change', -20), ('float_shares', 9_000_000_000)])
def test_provisional_shortlist_refresh_precedes_real_discovery_gates(monkeypatch, bad_field, bad_value):
    from src.config.config_resolver import set_config_overrides
    from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy
    set_config_overrides({'RUN_MODE':'READ_ONLY'})
    try:
        policy = RossMomentumPolicy().stock_selection
        thresholds = scanner._gate_thresholds(policy, scanner._resolve_runtime_thresholds(policy))
        original = context()
        original.update(session='RTH_OPEN', last_price=6.0, bid=5.99, ask=6.01, spread_pct=.0034,
                        pct_change=15., float_shares=8_000_000, rvol=10., rvol_discovery=10., rvol_phase=10.,
                        volume=2_000_000, premarket_volume=2_000_000, dollar_volume=12_000_000,
                        catalyst_present=True, catalyst_status='CONFIRMED', scanner_score=9999.0)
        rebuilt = dict(original, **context(age=0))
        if bad_field:
            rebuilt[bad_field] = bad_value
        requests = []
        provider = NS(refresh_quote=lambda symbol: requests.append(symbol) or NS(symbol=symbol, timestamp_utc=rebuilt['quote_timestamp_utc'], timestamp_source='LAST_TRADE'))
        monkeypatch.setattr(scanner, '_build_symbol_context', lambda *a, **kw: rebuilt.copy())
        monkeypatch.setattr(scanner, '_rank_candidates', lambda rows: list(rows))
        ledger = {}
        survivors = scanner._refresh_provisional_shortlist([original], provider, 'RTH_OPEN', {}, 1, thresholds, ledger)
        assert requests == ['ONE']
        assert bool(survivors) is (bad_field is None)
        if bad_field:
            assert ledger['ONE'].startswith('DROP_')
        else:
            assert original['scanner_score'] != 9999.0
            assert original['scanner_score'] == scanner._score_context(original)[0]
            from src.strategies.ross_momentum.strategy_policy import select_watchlist
            from dataclasses import replace
            metric = scanner._candidate_from_context(original, {'ross_catalyst_valid':True}, thresholds,
                drop_reason=None, timestamp_utc=datetime.now(timezone.utc).isoformat())
            assert all(metric.gate_checks.values()), metric.gate_checks
            competitor = replace(metric, symbol='OTHER', rank_score=metric.rank_score + 1)
            selected = select_watchlist([metric, competitor], replace(policy, watchlist_limit_k=1, session_allowlist=('RTH_OPEN',)))
            assert [item.symbol for item in selected] == ['OTHER']
            assert scanner._evaluate_watchlist_gates(survivors[0], thresholds) is None
            assert scanner._evaluate_focus_gates(survivors[0], thresholds) is None
            # Later delay never reuses the acquisition-time age decision.
            original['quote_timestamp_utc'] = context(age=30)['quote_timestamp_utc']
            assert scanner._evaluate_focus_gates(original, thresholds) == 'DROP_STALE_MARKET_DATA'
    finally:
        set_config_overrides(None)


@pytest.mark.parametrize('stamp,source', [(None, 'LAST_TRADE'), ('2026-01-01T12:00:00','LAST_TRADE'), ('invalid','LAST_TRADE'), (context(age=0)['quote_timestamp_utc'],'UNKNOWN')])
def test_refresh_cannot_replace_broker_timestamp_with_receipt(monkeypatch, stamp, source):
    row = context()
    old_stamp = row['quote_timestamp_utc']
    monkeypatch.setattr(scanner, '_build_symbol_context', lambda *a, **kw: pytest.fail('invalid authority rebuilt'))
    scanner._refresh_shortlisted_quote(row, NS(refresh_quote=lambda _: NS(symbol='ONE', timestamp_utc=stamp, timestamp_source=source)), 'RTH', {})
    assert row['quote_timestamp_utc'] == old_stamp
    assert scanner._stale_market_data_drop(row) == 'DROP_STALE_MARKET_DATA'

@pytest.mark.parametrize('initial_stale', [False, True])
@pytest.mark.parametrize('refreshed_price,refreshed_age,initial_float,expected_selected', [(6., 0, 8_000_000, True), (.01, 0, 8_000_000, False), (6., 30, 8_000_000, False), (6., 0, 200_000_000_000, False)])
def test_full_scanner_refreshes_aged_survivor_before_selection(monkeypatch, tmp_path, refreshed_price, refreshed_age, initial_float, expected_selected, initial_stale):
    """Real scanner call path, synthetic provider only; no network or runtime."""
    from dataclasses import replace
    from src.scanner.providers.mock_provider import MockScannerProvider
    from src.config.config_resolver import set_config_overrides
    from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy
    requests = []
    class Provider(MockScannerProvider):
        def get_quote(self, symbol):
            return replace(super().get_quote(symbol), last=6., bid=5.99, ask=6.01, close=5., open=5.,
                           volume=2_000_000, timestamp_utc=(datetime.now(timezone.utc)-timedelta(seconds=30 if initial_stale else 0)).isoformat(),
                           data_quality_flags=('MD_STALE',) if initial_stale else (), timestamp_source='LAST_TRADE')
        def get_previous_rth_close(self, identity):
            return 5.
        def get_prev_close(self, symbol):
            return 5.
        def get_daily_bars(self, identity, lookback_days):
            return []
        def refresh_quote(self, symbol):
            requests.append(symbol)
            return replace(self.get_quote(symbol), last=refreshed_price,
                           timestamp_utc=(datetime.now(timezone.utc)-timedelta(seconds=refreshed_age)).isoformat(),
                           data_quality_flags=())
    monkeypatch.setattr(scanner, '_is_mock_scanner_mode', lambda: False)
    monkeypatch.setattr(scanner, '_bootstrap_float_cache', lambda *a: {'ONE': {'float_value':initial_float, 'float_source':'FIXTURE'}})
    real_rank = scanner._rank_candidates
    aged = False
    def age_once(rows):
        nonlocal aged
        if rows and not aged:
            aged = True
            for row in rows:
                row['quote_timestamp_utc'] = context(age=30)['quote_timestamp_utc']
        return real_rank(rows)
    monkeypatch.setattr(scanner, '_rank_candidates', age_once)
    policy = replace(RossMomentumPolicy().stock_selection,
                     watchlist_limit_k=1, require_catalyst=False, min_volume=0, min_premarket_volume=0,
                     watchlist_rvol_min=0., focus_rvol_min=0., float_max_millions=100_000.,
                     session_allowlist=('RTH_MID',))
    set_config_overrides({'RUN_MODE':'PAPER', 'SCANNER_DATA_SOURCE':'MOCK', 'NEWS_ENABLED':False, 'ROSS_REQUIRE_NEWS':False,
                          'WATCHLIST_DIR': str(tmp_path/'watchlists')})
    scanner.reset_scanner_runtime_state()
    try:
        payload = scanner.run_scanner_cycle(mode='READONLY', provider=Provider(symbols=['ONE']), policy=policy,
                                           forced_session_label='RTH_MID', forced_session_source='TEST_OVERRIDE')
        assert requests == ([] if initial_float > 100_000_000_000 else ['ONE'])
        if initial_float > 100_000_000_000:
            assert payload['drop_ledger']['ONE'] == 'DROP_FLOAT_MAX'
        selected = [row.symbol for row in payload['watchlist_k']]
        assert ('ONE' in selected) is expected_selected
    finally:
        scanner.reset_scanner_runtime_state()
        set_config_overrides(None)


def test_expired_scanner_budget_starts_no_shortlist_requests(monkeypatch):
    row = context()
    monkeypatch.setattr(scanner, '_rank_candidates', lambda rows: rows)
    monkeypatch.setattr(scanner, '_evaluate_price_gate', lambda *a: None)
    monkeypatch.setattr(scanner, '_evaluate_watchlist_gates', lambda *a: 'DROP_STALE_MARKET_DATA')
    ledger = {}
    result = scanner._refresh_provisional_shortlist([row], NS(refresh_quote=lambda _: pytest.fail('expired budget request')),
        'RTH', {}, 1, None, ledger, runtime_bound_reached=lambda stage: True)
    assert result == [] and ledger == {'ONE':'DROP_STALE_MARKET_DATA'}


def test_new_request_does_not_inherit_old_quote_assessment(monkeypatch):
    original = dict(context(), quote_request_id=101)
    scanner._stale_market_data_drop(original)
    assert original["quote_time_assessments"]["MD_STALE"]["request_id"] == 101
    refreshed = dict(context(age=0), quote_request_id=102)
    quote = NS(symbol="ONE", request_id=102, timestamp_utc=refreshed["quote_timestamp_utc"], timestamp_source="LAST_TRADE")
    monkeypatch.setattr(scanner, "_build_symbol_context", lambda *a, **kw: refreshed)
    scanner._refresh_shortlisted_quote(original, NS(refresh_quote=lambda _: quote), "RTH", {})
    assert original["quote_request_id"] == 102
    assert not original.get("quote_time_assessments")


def test_refresh_does_not_reacquire_or_mix_snapshot_volume(monkeypatch):
    from src.scanner.providers.ibkr_provider import IbkrScannerProvider
    provider = object.__new__(IbkrScannerProvider)
    provider.last_scan_details = {}
    provider.get_quote = lambda _: pytest.fail("duplicate quote lookup")
    provider._average_daily_volume = lambda _: (None, None)
    quote = NS(symbol="ONE", last=3, bid=2.99, ask=3.01, volume=125000, data_quality_flags=[])
    class ReachedReference(Exception):
        pass
    def reference(**kwargs):
        assert kwargs["current_volume"] == 125000
        raise ReachedReference
    monkeypatch.setattr(scanner, "_resolve_reference_snapshot", reference)
    with pytest.raises(ReachedReference):
        scanner._build_symbol_context(provider, "ONE", "RTH_MID", quote_override=quote)
    with pytest.raises(ValueError):
        provider.intraday_stats_from_quote("OTHER", quote)
    quote.symbol = "OTHER"
    assert scanner._build_symbol_context(provider, "ONE", "RTH_MID", quote_override=quote) is None


@pytest.mark.parametrize("received_id, rebuilt_request", [
    (101, 101), (None, None), (True, True), (-1, -1), (102, 101), (102, None), (1, True),
])
def test_stale_request_cannot_be_replaced_by_unbound_snapshot(monkeypatch, received_id, rebuilt_request):
    original = dict(context(), quote_request_id=101)
    old_time = original["quote_timestamp_utc"]
    refreshed = dict(context(age=0), quote_request_id=rebuilt_request)
    quote = NS(symbol="ONE", request_id=received_id, timestamp_utc=refreshed["quote_timestamp_utc"],
               timestamp_source="LAST_TRADE")
    monkeypatch.setattr(scanner, "_build_symbol_context", lambda *a, **kw: refreshed)
    scanner._refresh_shortlisted_quote(original, NS(refresh_quote=lambda _: quote), "RTH", {})
    assert original["quote_timestamp_utc"] == old_time
    assert original["quote_request_id"] == 101
    assert original["focus_eligible"] is original["execution_eligible"] is False
    assert scanner._stale_market_data_drop(original) == "DROP_STALE_MARKET_DATA"


def test_native_refresh_requires_request_even_when_original_is_anonymous(monkeypatch):
    original = context()
    quote = NS(symbol="ONE", timestamp_utc=context(age=0)["quote_timestamp_utc"], timestamp_source="LAST_TRADE")
    provider = NS(source_name="IBKR", refresh_quote=lambda _: quote)
    monkeypatch.setattr(scanner, "_build_symbol_context", lambda *a, **kw: pytest.fail("anonymous refresh"))
    scanner._refresh_shortlisted_quote(original, provider, "RTH", {})
    assert scanner._stale_market_data_drop(original) == "DROP_STALE_MARKET_DATA"


def test_refresh_binds_selected_adv_after_ignored_old_sentinel(monkeypatch):
    from src.ibkr.market_data_client import average_daily_bar_volume
    from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
    from src.market_data.session_pct_change import compute_phase_aware_rvol
    from src.strategies.ross_momentum.policy.contextual_selection import assess

    # Keep the bars and their receipt on the same New York calendar date.
    # Otherwise the fixed 2026 fixture expires under the 35-day contract.
    now = datetime.now(timezone.utc)
    cutoff = now.astimezone(ZoneInfo("America/New_York")).date()
    selected_days = [cutoff - timedelta(days=20 - index) for index in range(20)]
    sentinel_day = selected_days[0] - timedelta(days=1)
    bars = [NS(date=sentinel_day.strftime("%Y%m%d"), volume=2**127 - 1)] + [
        NS(date=day.strftime("%Y%m%d"), volume=400000) for day in selected_days
    ]
    before_bars = [(bar.date, bar.volume) for bar in bars]
    average, days = average_daily_bar_volume(
        bars, 20, now=now)
    assert (average, days) == (400000, 20)
    assert [(bar.date, bar.volume) for bar in bars] == before_bars

    stamp = now.isoformat()
    scope = dict(con_id=123, client_id=71, connection_epoch=3, server_version=226,
                 calibration_id="fixture", unit="SHARES")
    history = dict(scope, basis="IBKR_RTH_TRADES_DAILY", request_id=5,
                   average=average, total_shares=average * days,
                   sample_count=days, end_received=True,
                   contract_identity=dict(symbol="ONE", con_id=123, sec_type="STK",
                       exchange="SMART", primary_exchange="NASDAQ", trading_class="NMS",
                       currency="USD", local_symbol="ONE"),
                   sdk_distribution=OFFICIAL_SDK_VERSION, request_duration="35 D",
                   request_end="", request_bar_size="1 day", request_what_to_show="TRADES",
                   request_use_rth=1, request_format_date=1, request_keep_up_to_date=False,
                   request_chart_options_empty=True, completed_at_utc=stamp,
                   selected_dates=tuple(day.isoformat() for day in selected_days))
    tick = dict(scope, symbol="ONE", source="IBKR_NATIVE_TICK_SIZE", request_id=102,
                sdk_distribution=OFFICIAL_SDK_VERSION,
                session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                security_type="STK", exchange="SMART", currency="USD", primary_exchange="NASDAQ",
                trading_class="NMS", local_symbol="ONE",
                tick_type=8, market_data_status="LIVE", raw_value=2000000,
                shares=2000000, unit_source="TWS_WATCHLIST_SHARE_COMPARISON",
                scanner_session="RTH_MID", market_timestamp_utc=stamp,
                received_at_utc=stamp)
    phase = compute_phase_aware_rvol(
        session_label="RTH_MID", session_volume=2000000, avg_volume_20d=average)
    refreshed = dict(
        context(age=0), quote_request_id=102, quote_timestamp_utc=stamp, quote_received_at_utc=stamp,
        session="RTH_MID", volume=2000000, avg_volume_20d=average,
        average_daily_volume_window_days=days, volume_evidence=tick,
        adv20_volume_basis=history,
        expected_phase_volume=phase.expected_phase_volume,
        scanner_rvol=phase.rvol_phase,
    )
    original = dict(context(), quote_request_id=101)
    scanner._stale_market_data_drop(original)
    assert original["quote_time_assessments"]["MD_STALE"]["request_id"] == 101
    quote = NS(symbol="ONE", request_id=102,
               timestamp_utc=refreshed["quote_timestamp_utc"],
               timestamp_source="LAST_TRADE", data_quality_flags=[])

    monkeypatch.setattr(scanner, "_build_symbol_context", lambda *a, **kw: refreshed)
    scanner._refresh_shortlisted_quote(
        original, NS(refresh_quote=lambda _: quote), "RTH", {})

    assert original["quote_request_id"] == 102
    assert not original.get("quote_time_assessments")
    rvol = assess(original, {})["rvol"]
    assert (rvol["status"], rvol["reason"]) == ("PASS", "PASS")
    assert "volume_issue" not in rvol

    retired = dict(
        original,
        data_quality_flags=["MD_STALE"],
        volume_evidence=dict(tick, request_id=101),
    )
    rvol = assess(retired, {})["rvol"]
    assert (rvol["status"], rvol["reason"], rvol["volume_issue"]) == (
        "STALE", "MD_STALE", "VOLUME_REQUEST_MISMATCH")


@pytest.mark.parametrize("age", [30, 0])
def test_refresh_cannot_substitute_rebuild_time_for_last_trade(monkeypatch, age):
    original = dict(context(), quote_request_id=101)
    old_time = original["quote_timestamp_utc"]
    refreshed = dict(context(age=0), quote_request_id=102)
    trade = context(age=age)["quote_timestamp_utc"] if age else None
    if not age:
        refreshed["quote_timestamp_source"] = "RECEIVED"
    quote = NS(symbol="ONE", request_id=102, timestamp_utc=trade or refreshed["quote_timestamp_utc"],
               timestamp_source="LAST_TRADE")
    monkeypatch.setattr(scanner, "_build_symbol_context", lambda *a, **kw: refreshed)
    scanner._refresh_shortlisted_quote(original, NS(refresh_quote=lambda _: quote), "PRE", {})
    assert original["quote_timestamp_utc"] == old_time
    assert original["quote_request_id"] == 101
    assert scanner._stale_market_data_drop(original) == "DROP_STALE_MARKET_DATA"
