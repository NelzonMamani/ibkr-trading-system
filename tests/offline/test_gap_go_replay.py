from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

from gap_go_replay import Bar, Grid, NY, STEP, replay

OPEN = datetime(2026, 12, 14, 9, 30, tzinfo=NY)
GRID = Grid(42, OPEN, OPEN + timedelta(hours=1), D(".01"), "fixture-grid")
BASE = Bar(OPEN, 42, "fixture", *map(D, ("9.99", "9.99", "9.98", "9.99")))
PRE = tuple(replace(BASE, start=OPEN-i*STEP) for i in range(1980, 0, -1))
PRE = (replace(PRE[0], high=D("10")),) + PRE[1:]
BREAK = Bar(OPEN, 42, "fixture", *map(D, ("10", "10.04", "10", "10.02")))


def run(*tail, pre=PRE, grids=(GRID,), now=None):
    return replay(pre + tail, grids, security=42, source="fixture",
                  as_of=now or OPEN + len(tail)*STEP)


def test_first_cross_freezes_early_high():
    result = run(BREAK)
    assert (result.outcome, result.pmh, result.stop, result.cross_end) == (
        "CROSSED", D("10"), D("9.99"), OPEN+STEP)


def test_touch_hold_and_terminal_failure():
    touch = replace(BREAK, close=D("10"))
    assert run(touch).outcome == "NO_CROSS"
    later = replace(BREAK, start=OPEN+STEP)
    assert run(touch, later).cross_end == OPEN+2*STEP
    assert run(BREAK, later).outcome == "CROSSED"
    assert run(BREAK, replace(later, close=D("10")),
               replace(BREAK, start=OPEN+2*STEP)).outcome == "INVALIDATED"
    assert run(BREAK, replace(later, low=D("9.99"))).outcome == "STOP_TOUCHED"
    fine = (replace(GRID, increment=D(".001")),)
    assert run(BREAK, replace(later, low=D("9.995")), grids=fine).outcome == "CROSSED"


def test_exact_percentage_no_rounding():
    pre = (replace(PRE[0], high=D("12.50")),) + PRE[1:]
    bar = replace(BREAK, open=D("12.5"), low=D("12.5"), high=D("12.6"), close=D("12.55"))
    with pytest.raises(ValueError, match="off-grid"):
        run(bar, pre=pre)
    assert run(bar, pre=pre, grids=(replace(GRID, increment=D(".0001")),)).stop == D("12.4875")


@pytest.mark.parametrize("grids", [(), (GRID, GRID), (replace(GRID, security=43),),
    (replace(GRID, end=OPEN),), (replace(GRID, increment=D("NaN")),)])
def test_tick_rejections(grids):
    with pytest.raises(ValueError, match="tick"):
        run(BREAK, grids=grids)


@pytest.mark.parametrize("change", [dict(low=D("9.99")), dict(close=D("10.015")),
    dict(source="other"), dict(start=OPEN-STEP), dict(duration=STEP*6),
    dict(security=43), dict(high=D("10.01")), dict(close=D("NaN"))])
def test_bad_confirmation(change):
    with pytest.raises(ValueError):
        run(replace(BREAK, **change))


@pytest.mark.parametrize("pre", [PRE[1:], PRE[:-1]+PRE[-2:-1], PRE[-50:]])
def test_missing_or_duplicate_history(pre):
    with pytest.raises(ValueError):
        run(BREAK, pre=pre)


@pytest.mark.parametrize("now", [OPEN, OPEN+STEP*2, OPEN+timedelta(hours=3)])
def test_forming_stale_or_late(now):
    with pytest.raises(ValueError):
        run(BREAK, now=now)


def test_summer_utc_and_penny_floor():
    from datetime import timezone
    opening = OPEN.replace(month=7).astimezone(timezone.utc)
    assert opening.hour == 13
    base = Bar(opening, 42, "fixture", *map(D, ("5", "5", "5", "5")))
    pre = tuple(replace(base, start=opening-i*STEP) for i in range(1980, 0, -1))
    grid = replace(GRID, start=opening, end=opening+STEP*3)
    bar = replace(base, high=D("5.02"), close=D("5.01"))
    result = run(bar, pre=pre, grids=(grid,), now=opening+STEP)
    assert result.outcome == "CROSSED" and result.stop == D("4.99")


def test_ambient_decimal_precision_cannot_round_stop_into_acceptance():
    from decimal import localcontext
    pre = (replace(PRE[0], high=D("12.50")),) + PRE[1:]
    bar = replace(BREAK, open=D("12.5"), low=D("12.5"), high=D("12.6"), close=D("12.55"))
    with localcontext() as ctx:
        ctx.prec = 4
        with pytest.raises(ValueError, match="off-grid"):
            run(bar, pre=pre)
        grid = replace(GRID, increment=D(".0001"))
        assert run(bar, pre=pre, grids=(grid,)).stop == D("12.4875")


@pytest.mark.parametrize("change", [dict(start=None), dict(end="unknown")])
def test_malformed_grid_clock(change):
    with pytest.raises(ValueError, match="tick"):
        run(BREAK, grids=(replace(GRID, **change),))


def test_malformed_observation_clock():
    with pytest.raises(ValueError, match="clock"):
        run(BREAK, now="unknown")


def test_complete_minute_reference_requires_matching_ten_second_witnesses():
    minutes = tuple(replace(b, duration=6*STEP) for b in PRE[::6])
    assert run(BREAK, pre=minutes+PRE[-6:]) == run(BREAK)
    with pytest.raises(ValueError, match="incomplete"):
        run(BREAK, pre=minutes)
    conflict = minutes[:-1] + (replace(minutes[-1], high=D("10.03")),)
    with pytest.raises(ValueError, match="conflicting"):
        run(BREAK, pre=conflict+PRE[-6:])


def test_penny_grid_sensitivity_above_ten_dollars():
    """Exhaustive arithmetic diagnostic only. This is not a market sample."""
    from src.setup_engine.setup_families.ross_families import GapGoPattern

    admissible = []
    for cents in range(1001, 2001):
        pmh = D(cents) / 100
        try:
            GapGoPattern._offline_pmh_measurement(pmh, D(".01"), pmh, ())
        except ValueError as exc:
            assert str(exc) == "off-grid reference or stop"
        else:
            admissible.append(pmh)
    assert admissible == [D("20")]


KEY = (42, "TEST", "STK", "USD", "NASDAQ", "TEST", "TEST")
BANDS = ((D("0"), D(".01")), (D("10"), D(".02")))


def band_run(bar=BREAK, *, constant=None, **changes):
    from src.adapters.brokers.ibkr.ibkr_client import NativePriceRule

    rule = NativePriceRule("COMPLETE", KEY, "SMART", 26, 71, 1, 123, 1, OPEN, BANDS)
    grid = replace(GRID, increment=constant, rule=replace(rule, **changes))
    return replay(PRE+(bar,), (grid,), security=42, source="fixture",
                  as_of=OPEN+STEP, contract_key=KEY, route="SMART")


def test_tick_band_boundary_uses_each_price_own_increment():
    assert band_run() == run(BREAK)
    with pytest.raises(ValueError, match="off-grid confirmation"):
        band_run(replace(BREAK, close=D("10.01")))
    with pytest.raises(ValueError, match="off-grid reference or stop"):
        band_run(bands=((D(0), D(".02")), (D("10"), D(".01"))))


@pytest.mark.parametrize("changes", [
    dict(status="CONFLICTED"), dict(route="NYSE"), dict(contract_key=(43,)+KEY[1:]),
    dict(contract_key=(42, "OTHER")+KEY[2:]), dict(completed_at=OPEN+STEP),
    dict(constant=D(".01")), dict(rule_id=True), dict(bands=()), dict(bands=BANDS[::-1]),
    dict(bands=BANDS+BANDS[-1:]), dict(bands=((D(0), D("NaN")),)),
    dict(bands=((D(0), D("0")),)), dict(bands=(BANDS[0], (D("10.01"), D(".02")))),
])
def test_tick_rule_must_be_unambiguous_and_bound(changes):
    with pytest.raises(ValueError, match="tick"):
        band_run(**changes)


@pytest.mark.parametrize("mode", ["READ_ONLY", "PAPER", "LIVE"])
def test_opening_cross_matches_retained_pmh_without_authorizing_entry(tmp_path, monkeypatch, mode):
    """Same synthetic tape through the cache, native detector and raw intent gate."""
    from datetime import timezone
    from types import SimpleNamespace
    from src.ibkr.market_data_client import HistoricalDataResult
    from src.market_data.candidate_identity import CandidateIdentity
    from src.market_data.reference_resolver import PersistentReferenceCache
    from src.setup_engine.setup_families.ross_families import GapGoPattern
    from src.strategies.common.candles.candle_types import Candle
    from src.strategies.ross_momentum.decision_policy import build_trade_intents
    from src.strategies.ross_momentum.patterns.pattern_inputs import (
        IndicatorSet, LevelSet, LiquidityContext, PatternInputs,
    )
    from src.strategies.strategy_contracts import SessionContext

    def candle(bar):
        return Candle(float(bar.open), float(bar.high), float(bar.low), float(bar.close),
                      1000, timestamp=bar.start.astimezone(timezone.utc))

    minutes = tuple(replace(b, duration=6*STEP) for b in PRE[::6])
    security = CandidateIdentity("TEST", 42, currency="USD")
    history = HistoricalDataResult("COMPLETE_BARS", tuple(map(candle, minutes)), True,
                                   contract_identity=security)
    cache = PersistentReferenceCache(tmp_path / "pre.json")
    frozen = cache.retain_premarket(security, history, observed_at=OPEN)
    assert frozen["status"] == "COMPLETE_PRE"
    result = run(BREAK, pre=minutes+PRE[-6:])
    assert result.outcome == "CROSSED" and result.pmh == D(str(frozen["high"]))
    inputs = PatternInputs(
        symbol="TEST", timeframe="10s", candles=list(map(candle, PRE[-6:]+(BREAK,))),
        session_context=SessionContext.REGULAR, session_phase="RTH_OPEN",
        levels=LevelSet(premarket_high=frozen["high"], prior_close=8.5),
        indicators=IndicatorSet(), liquidity_context=LiquidityContext(.01, 5., 6.),
        observed_at_utc=result.cross_end.astimezone(timezone.utc),
        timeframe_provenance={"10s": "PRESENT"},
    )
    detected = GapGoPattern().evaluate(inputs)
    assert detected.detected and detected.trigger_type == "PMH_BREAK"
    assert detected.trigger_level == frozen["high"]
    assert detected.stop_level is None and detected.invalidation_level is None
    monkeypatch.setenv("RUN_MODE_EFFECTIVE", mode)
    summary = SimpleNamespace(all_results=[detected], conflict_flag=False, veto_flags=[])
    assert not build_trade_intents("ROSS", "TEST", summary, session="RTH_OPEN", trigger_ready_now=True)


def test_unobserved_move_differs_from_zero_drawdown():
    missing = run(replace(BREAK, close=D("10")))
    assert missing.confirmation_close is missing.adverse_move is None
    confirmed = run(BREAK)
    assert confirmed.confirmation_close == D("10.02")
    assert confirmed.subsequent_bars == 0 and confirmed.adverse_move is None
    higher = replace(BREAK, start=OPEN+STEP, open=D("10.03"), low=D("10.02"))
    assert run(BREAK, higher).adverse_move == D(0)


def test_fixed_horizon_includes_failure_and_later_lows_without_assuming_exit():
    from decimal import localcontext
    before = replace(BASE, low=D("9"))
    cross = replace(BREAK, start=OPEN+STEP)
    failure = replace(BREAK, start=OPEN+2*STEP, low=D("9.99"))
    after = replace(BREAK, start=OPEN+3*STEP, low=D("9.85"))
    with localcontext() as context:
        context.prec = 1
        result = run(before, cross, failure, after)
    assert result.outcome == "STOP_TOUCHED"
    assert result.confirmation_close == D("10.02")
    assert result.subsequent_bars == 2 and result.adverse_move == D("0.17")


def test_compare_replays_keeps_late_cross_but_excludes_late_stop():
    from gap_go_replay import ReplaySample, compare_replays

    def sample(key, tail, grids=(GRID,)):
        return ReplaySample(key, "fixture", OPEN + 3*STEP,
            tuple(replace(b, security=key) for b in PRE) +
            tuple(replace(b, security=key, start=OPEN+i*STEP) for i, b in enumerate(tail)),
            tuple(replace(g, security=key) for g in grids))

    stop = replace(BREAK, low=D("9.50"))
    full = sample(42, (BREAK, BREAK, stop))
    group = (full, sample(43, (BASE, BASE, BREAK)), sample(44, (BASE,)*3),
             sample(45, (BREAK,)*3, ()), sample(46, (stop, BREAK, BREAK)),
             sample(47, (BREAK,)*3, (replace(GRID, increment=D(".05")),)))
    report = compare_replays(group, followup_bars=1)
    assert (report.total, report.invalid, report.ambiguous, report.off_grid) == (6, 1, 1, 1)
    assert report.grid_exclusion_rate == 1/5
    assert report.cross_rate == 2/3 and report.incomplete_followup == 1
    only, = report.matched
    assert only.adverse_move == D(".02") and only.outcome == "CROSSED"
    longer, = compare_replays((full,), followup_bars=2).matched
    assert longer.adverse_move == D(".52") and longer.outcome == "STOP_TOUCHED"
    with pytest.raises(ValueError, match="duplicate"):
        compare_replays((full, full), followup_bars=1)
    with pytest.raises(ValueError, match="cutoff"):
        compare_replays((full, replace(group[1], as_of=OPEN+STEP)), followup_bars=1)


def test_comparison_does_not_report_zero_rates_without_evidence():
    from gap_go_replay import compare_replays
    empty = compare_replays((), followup_bars=1)
    assert empty.grid_exclusion_rate is empty.cross_rate is None
    for invalid in (False, 0, -1, 1.5):
        with pytest.raises(ValueError):
            compare_replays((), followup_bars=invalid)


@pytest.mark.parametrize("changes", [
    dict(client_id=True), dict(client_id=-1), dict(connection_epoch=False),
    dict(connection_epoch=-1), dict(qualification_request=None),
    dict(qualification_request=True), dict(qualification_request=-1), dict(qualification_request=0),
    dict(request_sequence=None), dict(request_sequence=True),
    dict(request_sequence=0), dict(request_sequence=1025),
])
def test_completed_rule_requires_native_request_provenance(changes):
    with pytest.raises(ValueError, match="tick"):
        band_run(**changes)


def test_native_rule_permits_zero_client_and_last_available_request_slot():
    assert band_run(client_id=0, connection_epoch=0, qualification_request=1, request_sequence=1024) == run(BREAK)
