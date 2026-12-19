"""Offline P01 tests. Trigger fixtures start at the detector output boundary."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.market_data.candidate_identity import CandidateIdentity
from src.setup_engine.registry import CANONICAL_SETUP_REGISTRY
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    LevelSet, LiquidityContext, build_authoritative_pattern_inputs,
)
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult
from src.strategies.ross_momentum.sim_family_triggers import ALIASES, CLOSED_BAR, CONTEXT, TRIGGERS
from src.strategies.ross_momentum.three_engine_replay import (
    ActiveTrading, ExitReceipt, Plan, Selection, SetupMonitor, Snapshot,
)

X = CandidateIdentity("XYZ", con_id=42, currency="USD")
CLOCK = datetime(2026, 12, 18, 14, 40, tzinfo=timezone.utc)
NOW = int(CLOCK.timestamp())


def account():
    a = ActiveTrading(Selection(), 40000, lambda p, *args: p.size)
    plan = Plan(X, "one", frozenset(), NOW, NOW + 20, 330, 320, 335, 100)
    key = a.buy_and_manage(plan, NOW, 331)
    assert a.fill(key, X, "entry", 100, 331)
    assert a.reconcile(key, X, 100, 0, 100, verified=True)
    return a, key


def receipt(a, key, revision, status="CLEAR", *, covered=0, working=0):
    t = a.trades[key]
    snap = Snapshot(X, t.owned, 0, covered, t.plan.stop, dict(t.fills))
    return ExitReceipt(key, t.exit_attempt, revision, snap, working, covered, False, status, True)


def test_rejected_exit_requires_fresh_proof_and_single_retry():
    a, k = account()
    assert a.request_exit(k, "target")
    assert not a.request_exit(k, "changed_reason")
    assert not a.settle_exit(k, receipt(a, k, 1, covered=100))
    initial = receipt(a, k, 2)
    assert a.settle_exit(k, initial) == 100
    assert a.fill(k, X, "partial", -40, 350)
    assert not a.settle_exit(k, initial)
    assert not a.settle_exit(k, receipt(a, k, 3, "UNKNOWN"))
    assert not a.settle_exit(k, receipt(a, k, 4, "REJECTED", working=60))
    assert not a.settle_exit(k, receipt(a, k, 5, "REJECTED"))
    assert not a.settle_exit(k, receipt(a, k, 6))
    clean = receipt(a, k, 7)
    assert not a.settle_exit(k, replace(clean, verified=False), retry=True)
    assert not a.settle_exit(k, replace(clean, attempt=0), retry=True)
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(lambda _: a.settle_exit(k, clean, retry=True), range(4))) == 60
    assert not a.settle_exit(k, receipt(a, k, 8, "REJECTED"))
    assert not a.settle_exit(k, receipt(a, k, 9), retry=True)
    assert not a.exit_and_end(k)
    assert a.trades[k].frozen and not a.closed_outcomes(NOW)


def test_protection_wins_cancel_race():
    a, k = account()
    assert a.request_exit(k, "target")
    stale = receipt(a, k, 1)
    assert a.stop_fill(k, X, "stop", 100, 319)
    assert not a.stop_fill(k, X, "stop", 100, 319)
    assert not a.settle_exit(k, stale)
    assert not a.reconcile(k, X, 0, 0, 0, verified=True)
    assert not a.settle_exit(k, receipt(a, k, 2, "FILLED"))
    assert a.trades[k].closed and a.closed_outcomes(NOW)[0]["net_realized_pnl"] == -12


def test_stop_and_exit_race_requires_cancel_before_flat():
    a, k = account()
    assert a.request_exit(k, "target")
    assert a.settle_exit(k, receipt(a, k, 1)) == 100
    assert a.fill(k, X, "exit", -30, 340)
    assert a.stop_fill(k, X, "stop", 70, 318)
    assert not a.settle_exit(k, receipt(a, k, 2, "CANCELLED", working=70))
    assert not a.trades[k].closed
    assert not a.settle_exit(k, receipt(a, k, 3, "CANCELLED"))
    assert a.trades[k].closed
    assert not a.request_exit(k, "late")


def test_catalog_routes_and_context_exclusions():
    actual = {ALIASES.get(f, f) for f in CANONICAL_SETUP_REGISTRY}
    assert actual == CLOSED_BAR | CONTEXT | TRIGGERS.keys() | {"GAP_GO", "MICRO_PULLBACK"}


def setup(family):
    bars = {}
    for name, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
        bars[name] = [Candle(3.22, 3.29, 3.21, 3.27, 1000, CLOCK - timedelta(seconds=i*seconds))
                      for i in range(50, 1, -1)]
        bars[name].append(Candle(3.28, 3.39, 3.27, 3.38, 4500, CLOCK - timedelta(seconds=seconds)))
    inputs = build_authoritative_pattern_inputs(symbol=X.symbol, session_label="RTH_OPEN",
        levels=LevelSet(premarket_high=3.30, premarket_low=3.0, prior_close=2.99),
        timeframe_candles=bars, candidate_identity=X, now=CLOCK, liquidity_context=LiquidityContext(.01, 5., 8.))
    metadata = dict(range_high=3.30, range_low=3.20, pennant_high=3.30, pennant_low=3.20,
                    triangle_high=3.30, triangle_low=3.20, structure_completed_at=(CLOCK - timedelta(seconds=10)).isoformat(),
                    formation_start_timestamp=CLOCK - timedelta(seconds=130),
                    confirmation_start_timestamp=CLOCK - timedelta(seconds=10),
                    confirmation_expiry_timestamp=CLOCK + timedelta(seconds=50),
                    pullback_start_timestamp=CLOCK - timedelta(seconds=130),
                    pullback_end_timestamp=CLOCK - timedelta(seconds=10),
                    premarket_reference={"coverage_end": CLOCK.replace(minute=30).isoformat()})
    result = PatternResult(setup_id="P_" + family, setup_family_id=family, pattern_name=family,
        pattern_family=PatternFamily.BREAKOUT, detected=True, direction=Direction.LONG, confidence=.8,
        rationale_text="Synthetic detector fixture", setup_quality_tags=[], trigger_level=3.30,
        stop_level=3.20, invalidation_level=3.20, setup_metadata=metadata)
    s = Selection()
    s.refresh([X])
    return SetupMonitor(s, None), inputs, result


@pytest.mark.parametrize("family", sorted(TRIGGERS))
def test_trigger_owner(family):
    monitor, inputs, result = setup(family)
    terms = (family, NOW + 10, 340, 100)
    plan = monitor.confirmed_family(X, (inputs, (result,)), terms, NOW)
    assert plan and plan.family == family
    assert not monitor.confirmed_family(X, (inputs, (replace(result, non_entry_signal=True),)), terms, NOW)


def test_gap_uses_only_first_complete_fixed_pmh_cross():
    from src.setup_engine.setup_families.ross_families import GapGoPattern

    monitor, inputs, _ = setup("GAP_GO")
    ref = dict(high=3.30, status="COMPLETE_PRE", coverage_end=CLOCK.replace(minute=30).isoformat())
    bars = [Candle(3.23, 3.29, 3.22, 3.27, 1000, CLOCK - timedelta(seconds=10*i))
            for i in range(61, 1, -1)]
    bars.append(Candle(3.30, 3.39, 3.30, 3.38, 4500, CLOCK - timedelta(seconds=10)))
    inputs = replace(inputs, levels=replace(inputs.levels, premarket_reference=ref),
                     news_context={"trend_up": True},
                     timeframe_candles={**inputs.timeframe_candles, "10s": bars})
    result = GapGoPattern().evaluate(inputs)
    assert result.detected
    for family in ("GAP_GO", "GAP_CONTINUATION"):
        terms = (family, NOW + 10, 340, 100)
        plan = monitor.confirmed_family(X, (inputs, (result,)), terms, NOW)
        assert plan and plan.stop == 329 and plan.family == "GAP_GO"
    bars[-1] = replace(bars[-1], low=3.29)
    assert not monitor.confirmed_family(X, (inputs, (result,)), terms, NOW)


def test_replacement_blocks_release_and_older_clear():
    a, k = account()
    a.require_exit_receipts = True
    assert a.exit_and_end(k) == 0
    assert not a.settle_exit(k, replace(receipt(a, k, 2), replace_pending=True))
    assert not a.settle_exit(k, receipt(a, k, 1))
    assert not a.settle_exit(k, replace(receipt(a, k, 3), working_stop=100))
    assert a.settle_exit(k, receipt(a, k, 4)) == 100


def test_exit_receipts_advance_without_watch_membership(monkeypatch):
    from types import SimpleNamespace
    from src.strategies.ross_momentum.three_engine_replay import RossSimSession, RossSimFrame

    session = RossSimSession(cash=40000, history=lambda *args: pytest.fail("no history"),
        risk=SimpleNamespace(assess_simulated_trade_intent=lambda *args: pytest.fail("no entry")),
        entry_guard=lambda *args: None)
    a, k = account()
    session.account = a
    a.entry_asks = {}
    session.selection = a.selection
    monkeypatch.setattr(session.selection, "scan", lambda *args, **kwargs: {})

    def advance(n, *updates, **extra):
        assert not session.advance(RossSimFrame(NOW + n, (), None, {}, {}, exit_receipts=updates, **extra))
        return dict(session.exit_quantities)

    assert not advance(1, receipt(a, k, 1), receipt(a, k, 2, covered=100), exit_requests={k: "manual"})
    assert not advance(2, receipt(a, k, 1))
    assert advance(3, receipt(a, k, 3)) == {k: 100}
    assert not advance(4, receipt(a, k, 4, "CANCELLED"))
    assert advance(5, receipt(a, k, 5), retry_keys=frozenset({k})) == {k: 100}
    assert not advance(6, receipt(a, k, 6, "REJECTED"))
    assert not advance(7, receipt(a, k, 7), retry_keys=frozenset({k}))
    assert a.trades[k].frozen and a.trades[k].owned == 100


def test_oversell_conflict_cannot_be_cleared_by_retry():
    a, k = account()
    a.request_exit(k, "exit")
    assert a.settle_exit(k, receipt(a, k, 1)) == 100
    assert not a.fill(k, X, "bad", -101, 325)
    assert not a.settle_exit(k, receipt(a, k, 2, "REJECTED"))
    assert not a.settle_exit(k, receipt(a, k, 3), retry=True)
    assert a.trades[k].exit_phase == "CONFLICT"
