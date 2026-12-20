"""Offline P01 tests. Trigger fixtures start at the detector output boundary."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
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
    ActiveTrading, ExitReceipt, ExitRecovery, Plan, Selection, SetupMonitor, Snapshot,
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


def checkpoint(tmp_path, working=True):
    a, k = account()
    a.frame_epoch, a.decision_at = NOW, CLOCK
    assert a.request_exit(k, "target")
    if working:
        assert a.settle_exit(k, receipt(a, k, 1)) == 100
    path = tmp_path / "pending.json"
    return a, k, path, a.save_and_disconnect(path)


def recover(path, digest, snapshots):
    return ActiveTrading.restore(Selection(), lambda p, *args: p.size, path, digest, snapshots)


def test_restart_partial_exit_preserves_working_and_retry_budget(tmp_path):
    a, k, path, digest = checkpoint(tmp_path)
    r = receipt(a, k, 2, "WORKING", working=60)
    x = replace(r.snapshot, owned=60, executions={**r.snapshot.executions, "part": (-40, 350, 1)})
    update = ExitRecovery(replace(r, snapshot=x), CLOCK + timedelta(seconds=3),
                          {"part": ("EXIT", CLOCK + timedelta(seconds=2))})
    b = recover(path, digest, {k: update})
    assert b.recovery_only and not b.armed and b.trades[k].owned == 60
    assert not b.settle_exit(k, update.receipt)
    assert not b.settle_exit(k, receipt(b, k, 3, "REJECTED"))
    digest = b.save_and_disconnect(path)
    review = ExitRecovery(receipt(b, k, 4, "REJECTED"), CLOCK + timedelta(seconds=5), {})
    c = recover(path, digest, {k: review})
    assert not c.settle_exit(k, receipt(c, k, 5))
    assert c.settle_exit(k, receipt(c, k, 6), retry=True) == 60
    digest = c.save_and_disconnect(path)
    failed = ExitRecovery(receipt(c, k, 7, "REJECTED"), CLOCK + timedelta(seconds=7), {})
    d = recover(path, digest, {k: failed})
    assert not d.settle_exit(k, receipt(d, k, 8), retry=True)


def test_restart_during_stop_cancel(tmp_path):
    a, k, path, digest = checkpoint(tmp_path, False)
    r = receipt(a, k, 1, covered=100)
    b = recover(path, digest, {k: ExitRecovery(r, CLOCK + timedelta(seconds=1), {})})
    assert not b.settle_exit(k, receipt(b, k, 2, covered=100))
    assert b.settle_exit(k, receipt(b, k, 3)) == 100


def test_restart_stop_won_during_downtime(tmp_path):
    a, k, path, digest = checkpoint(tmp_path)
    r = receipt(a, k, 2, "CANCELLED")
    x = replace(r.snapshot, owned=0, executions={**r.snapshot.executions, "stop": (-100, 319, 1)})
    update = ExitRecovery(replace(r, snapshot=x), CLOCK + timedelta(seconds=3),
                          {"stop": ("STOP", CLOCK + timedelta(seconds=1))})
    b = recover(path, digest, {k: update})
    assert b.trades[k].closed and b.closed_outcomes(NOW + 3)[0]["net_realized_pnl"] == Decimal("-12.01")
    assert not b.settle_exit(k, receipt(b, k, 3), retry=True)


def test_restart_fail_closed(tmp_path):
    a, k, path, digest = checkpoint(tmp_path)
    r = receipt(a, k, 2, "WORKING", working=100)
    u = ExitRecovery(r, CLOCK + timedelta(seconds=1), {})
    for bad in ({}, {k: r.snapshot}, {k: u, "unknown": u}, {k: replace(u, observed_at=CLOCK)},
                {k: replace(u, executions={"ghost": ("EXIT", CLOCK)})}):
        with pytest.raises(ValueError):
            recover(path, digest, bad)
    for changes in (dict(attempt=0), dict(revision=1), dict(verified=False), dict(replace_pending=True),
                    dict(working_stop=1), dict(status="CLEAR", working_exit=0),
                    dict(snapshot=replace(r.snapshot, executions={"entry": (100, 330, 0)}))):
        with pytest.raises(ValueError):
            recover(path, digest, {k: replace(u, receipt=replace(r, **changes))})


def test_pending_exit_new_process(tmp_path):
    import subprocess
    import sys

    _, _, path, digest = checkpoint(tmp_path)
    program = """
import sys
from types import SimpleNamespace
from datetime import datetime, timezone
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.three_engine_replay import (
    ExitReceipt, ExitRecovery, Plan, RossSimFrame, RossSimSession, Snapshot,
)

def forbidden(*args, **kwargs):
    raise AssertionError("new entry processing after restart")

stock = CandidateIdentity("XYZ", con_id=42, currency="USD")
now = int(datetime(2026, 12, 18, 14, 40, tzinfo=timezone.utc).timestamp())
key = Plan(stock, "one", frozenset(), now, now+20, 330, 320, 335, 100).key
snap = Snapshot(stock, 100, 0, 0, 320, {"entry": (100, 331, 0)})
working = ExitReceipt(key, 1, 2, snap, 100, 0, False, "WORKING", True)
seen = datetime.fromtimestamp(now+1, timezone.utc)
risk = SimpleNamespace(assess_simulated_trade_intent=forbidden)
session = RossSimSession(cash=40000, history=forbidden, risk=risk, entry_guard=forbidden)
session.restore_checkpoint(sys.argv[1], sys.argv[2], {key: ExitRecovery(working, seen, {})})
assert session.account.risk is risk and session.now == now+1
assert not session.account.armed and not session.exit_quantities
for i, status in enumerate(("CLEAR", "REJECTED", "CLEAR", "CLEAR"), 3):
    receipt = ExitReceipt(key, 1, i, snap, 0, 0, False, status, True)
    frame = RossSimFrame(now+i, (), None, {}, {}, exit_receipts=(receipt,), retry_keys=frozenset({key}))
    assert session.advance(frame) == ()
    assert session.exit_quantities == ({key: 100} if i == 5 else {})
"""
    subprocess.run([sys.executable, "-c", program, str(path), digest], check=True, timeout=30)


def test_restart_two_workers_reconcile_in_receipt_order(tmp_path):
    a, first = account()
    y = CandidateIdentity("ABC", con_id=43, currency="USD")
    second = a.buy_and_manage(replace(a.trades[first].plan, stock=y, size=10), NOW, 331)
    assert a.fill(second, y, "second", 10, 331)
    assert a.reconcile(second, y, 10, 0, 10, verified=True)
    a.decision_at = CLOCK
    updates = {}
    for k, delay in ((first, 4), (second, 2)):
        t = a.trades[k]
        assert a.request_exit(k, "target")
        execution = "stop-" + t.plan.stock.symbol
        x = Snapshot(t.plan.stock, 0, 0, 0, 320, {**t.fills, execution: (-t.owned, 319, 0)})
        r = ExitReceipt(k, 0, 1, x, 0, 0, False, "FILLED", True)
        seen = CLOCK + timedelta(seconds=delay)
        updates[k] = ExitRecovery(r, seen, {execution: ("STOP", seen)})
    path = tmp_path / "multi.json"
    digest = a.save_and_disconnect(path)
    with pytest.raises(ValueError):
        recover(path, digest, {first: updates[first]})
    b = recover(path, digest, updates)
    assert [row["symbol"] for row in b.closed_outcomes(NOW+4)] == ["ABC", "XYZ"]
    assert b.frame_epoch == NOW + 4


def test_working_exit_after_rejection_invalidates_retry_even_during_stop_replace():
    a, k = account()
    assert a.request_exit(k, "target")
    assert a.settle_exit(k, receipt(a, k, 1)) == 100
    assert not a.settle_exit(k, receipt(a, k, 2, "REJECTED"))
    working = receipt(a, k, 4, "WORKING", working=100)
    assert not a.settle_exit(k, replace(working, replace_pending=True))
    assert not a.settle_exit(k, receipt(a, k, 3), retry=True)
    assert not a.settle_exit(k, receipt(a, k, 5), retry=True)
    assert a.stop_fill(k, X, "protect", 35, 318)
    assert not a.settle_exit(k, receipt(a, k, 6, "CANCELLED"))
    assert a.settle_exit(k, receipt(a, k, 7), retry=True) == 65


def test_unidentified_stop_execution_quarantines_staged_exit():
    a, k = account()
    assert a.request_exit(k, "target")
    assert not a.stop_fill(k, X, "", 40, 318)
    assert not a.settle_exit(k, receipt(a, k, 1))
    assert a.trades[k].exit_phase == "CONFLICT" and a.trades[k].frozen
