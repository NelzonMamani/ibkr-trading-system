from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.term_structure import (
    VX_FRONT_CONTANGO, VX_ROLLING_CONTANGO, VxCurve, VxLedger, VxQuote, allocate_vx, mark_and_rebalance_vx,
)

NOW = datetime(2026, 12, 8, 20, tzinfo=timezone.utc)
FRONT = VxQuote(1, NOW.replace(day=16), NOW, 20, 20.1)
SECOND = VxQuote(2, NOW.replace(year=2027, month=1, day=20), NOW, 21, 21.1)
DAYS = tuple((NOW + timedelta(days=i)).date() for i in (-1, 0, 1))
CURVE = VxCurve(FRONT, SECOND, NOW, (1, 2), NOW, DAYS)


def allocate(curve=CURVE, variant=VX_ROLLING_CONTANGO, now=NOW):
    return allocate_vx(variant, curve, now, 2, minimum_curve_points=.20, max_spread_points=.25)


def test_select_front_or_roll_as_distinct_contract_allocations():
    assert allocate(variant=VX_FRONT_CONTANGO).legs == ((1, -2),)
    assert allocate().legs == ((1, -1), (2, -1))


@pytest.mark.parametrize("curve", [
    replace(CURVE, front=replace(FRONT, root="VIX")),
    replace(CURVE, front=replace(FRONT, monthly=False)),
    replace(CURVE, front=replace(FRONT, timestamp=NOW + timedelta(seconds=1))),
    replace(CURVE, second=replace(SECOND, timestamp=NOW - timedelta(seconds=61))),
    replace(CURVE, front=replace(FRONT, multiplier=100)),
    replace(CURVE, front=replace(FRONT, ask=20.4)),
    replace(CURVE, listed_contract_ids=(2, 1)),
    replace(CURVE, second=replace(SECOND, expiry=NOW.replace(year=2027, month=2))),
    replace(CURVE, listing_as_of=NOW + timedelta(seconds=1)),
    replace(CURVE, roll_as_of=NOW + timedelta(seconds=1)),
    replace(CURVE, roll_sessions=(DAYS[0], DAYS[2])),
])
def test_bad_chain_clock_or_schedule_has_no_target(curve):
    assert allocate(curve) is None


def test_inversion_and_flat_curve_exit_using_actual_leg_prices():
    for bid in (20.1, 19.5):
        curve = replace(CURVE, second=replace(SECOND, bid=bid, ask=bid+.1))
        assert allocate(curve).legs == ()
    opened = mark_and_rebalance_vx(VxLedger(0, (), ()), allocate(), (FRONT, SECOND), 1)
    assert opened.cash_pnl == pytest.approx(-102)
    later = NOW + timedelta(days=1)
    front = replace(FRONT, bid=23, ask=23.1, timestamp=later)
    second = replace(SECOND, bid=22, ask=22.1, timestamp=later)
    target = allocate(replace(CURVE, front=front, second=second), now=later)
    closed = mark_and_rebalance_vx(opened, target, (front, second), 1)
    assert closed.cash_pnl == pytest.approx(-4204)
    assert closed.positions == ()
    assert mark_and_rebalance_vx(opened, target, (second,), 1) is None
    assert mark_and_rebalance_vx(opened, allocate(), (FRONT, SECOND), 1) is None


def test_roll_uses_real_legs_and_does_not_book_curve_as_instant_profit():
    entry = mark_and_rebalance_vx(VxLedger(0, (), ()), allocate(), (FRONT, SECOND), 0)
    later = NOW + timedelta(days=1)
    front, second = [replace(q, timestamp=later) for q in (FRONT, SECOND)]
    next_target = allocate(replace(CURVE, front=front, second=second), now=later)
    assert next_target.legs == ((2, -2),)
    rolled = mark_and_rebalance_vx(entry, next_target, (front, second), 0)
    assert rolled.cash_pnl == pytest.approx(-200)
