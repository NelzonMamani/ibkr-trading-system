"""Exercise normal and pending-exit roots in the same detached SIM account."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from copy import deepcopy
import pytest
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.position_recovery import review_recovery
from src.strategies.ross_momentum.three_engine_replay import (
    Plan,
    Trade,
    Snapshot,
    ExitReceipt,
    ExitRecovery,
)

T = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
SEC = timedelta(seconds=1)
NOW = T + 5 * SEC


def portfolio():
    trades, batch = {}, []
    for i, symbol in enumerate(("AAA", "BBB", "CCC"), 1):
        stock = CandidateIdentity(symbol, con_id=i, currency="USD")
        ts = int(T.timestamp())
        p = Plan(stock, "ABCD:1", frozenset(), ts, ts + 60, 302, 298, 304, 2)
        fills = {"buy-" + symbol: (2, 303, 0)}
        t = Trade(p, 2, fills, covered=2)
        trades[p.key] = t
        snap = Snapshot(stock, 2, 0, 2, 298, fills.copy())
        if i == 1:
            t.exiting = t.frozen = True
            t.exit_phase = "DRAIN"
            executions = dict(fills, protective=(-2, 295, 1))
            receipt = ExitReceipt(
                p.key,
                0,
                1,
                replace(snap, owned=0, covered=0, executions=executions),
                0,
                0,
                False,
                "FILLED",
                True,
            )
            snap = ExitRecovery(receipt, NOW, {"protective": ("STOP", T + SEC)})
        if i == 2:
            t.exiting = t.frozen = True
            t.exit_phase = "WORKING"
            t.exit_attempt = t.exit_revision = 1
            t.covered = 0
            snap = ExitRecovery(
                ExitReceipt(p.key, 1, 2, replace(snap, covered=0), 2, 0, False, "WORKING", True), NOW
            )
        batch.append((p.key, NOW, snap))
    return (10000, trades, set(trades), {k: set() for k in trades}, dict(clock=T)), batch


def run(cp, batch):
    return review_recovery(cp, batch, as_of=NOW, max_age=SEC)


def test_concurrent_stop_working_and_protected():
    cp, batch = portfolio()
    original = deepcopy(cp)
    report = run(cp, batch)
    assert report == run(cp, reversed(batch))
    assert cp == original
    assert report["state"] == "INVENTORY_RECONCILED"
    assert not report["flat"] and not report["order_authority"] and not report["risk_verified"]
    assert report["shares_without_stop"] == 2
    a, b, c = report["positions"]
    assert a["closed"] and a["new_executions"] == 1
    assert b["working_exit"] == 2 and b["exit_attempt"] == 1
    assert c["working_stop"] == 2 and not c["exit_phase"]


@pytest.mark.parametrize(
    "issue", ["missing", "duplicate", "stale", "future", "revision", "race", "clock", "duplicate_fill"]
)
def test_atomic_refusal(issue):
    cp, batch = portfolio()
    key, at, ev = batch[1]
    if issue == "missing":
        batch.pop()
    elif issue == "duplicate":
        batch.append(batch[0])
    elif issue in ("stale", "future"):
        batch[2] = (batch[2][0], at + (SEC if issue == "future" else -2 * SEC), batch[2][2])
    elif issue == "duplicate_fill":
        batch[2][2].executions["buy-BBB"] = (2, 303, 0)
    elif issue == "clock":
        batch[1] = (key, at - SEC, ev)
    else:
        bad = (
            replace(ev.receipt, revision=1)
            if issue == "revision"
            else replace(ev.receipt, replace_pending=True)
        )
        batch[1] = (key, at, replace(ev, receipt=bad))
    report = run(cp, batch)
    assert report["state"] == "BLOCKED" and not report["positions"] and "flat" not in report


def prior_root(cp):
    trades, seen = cp[1:3]
    plan = replace(next(iter(trades.values())).plan, occurrence="ABCD:0")
    trade = Trade(
        plan, 2, {"old-buy": (2, 303, 0), "old-sell": (-2, 305, 0)}, closed=True, cancelled=True
    )
    trades[plan.key] = trade
    seen.add(plan.key)
    return trade


def test_closed_reentry_allowed_but_executions_remain_reserved():
    cp, batch = portfolio()
    prior = prior_root(cp)
    assert run(cp, batch)["state"] == "INVENTORY_RECONCILED"
    prior.fills["buy-AAA"] = prior.fills.pop("old-buy")
    assert run(cp, batch)["reason"] == "SHARED_EXECUTION"


def test_pending_receipt_cannot_reuse_closed_execution():
    cp, batch = portfolio()
    prior = prior_root(cp)
    prior.fills["protective"] = prior.fills.pop("old-sell")
    assert run(cp, batch)["reason"] == "SHARED_EXECUTION"


def test_closed_with_inventory_cannot_disappear():
    cp, batch = portfolio()
    prior_root(cp).fills.pop("old-sell")
    assert run(cp, batch)["reason"] == "UNSETTLED_CLOSED_ROOT"


def test_two_active_occurrences_for_same_contract_blocked():
    cp, batch = portfolio()
    prior_root(cp).closed = False
    assert run(cp, batch)["reason"] == "MULTIPLE_ACTIVE_ROOTS"


def test_partial_managed_order_reports_unprotected_residual():
    cp, batch = portfolio()
    key, at, ev = batch[1]
    batch[1] = (key, at, replace(ev, receipt=replace(ev.receipt, working_exit=1)))
    report = run(cp, batch)
    assert report["shares_without_stop"] == 2
    assert report["shares_without_stop_or_exit"] == 1
    assert report["pending_entries"] == 0
    assert not report["order_authority"]


@pytest.mark.parametrize("bad", ["", " buy-CCC", "buy-CCC ", 123])
def test_checkpoint_and_receipt_matching_invalid_id_rejected(bad):
    cp, batch = portfolio()
    key, _, snap = batch[2]
    for mapping in (cp[1][key].fills, snap.executions):
        mapping[bad] = mapping.pop("buy-CCC")
    assert run(cp, batch)["reason"] == "INVALID_CHECKPOINT_FILL"
