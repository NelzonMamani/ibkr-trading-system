from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.pairs_divergence_reversion.paired_replay import LegQuote, ShortLocate
from src.strategies.pairs_divergence_reversion.portfolio_risk import PairBudget, PairReservation, plan_pair
from src.strategies.pairs_divergence_reversion.setup_replay import PairSetup

T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
A = LegQuote(1, T, 99, 100, 1000, 1000)
B = LegQuote(2, T, 50, 51, 1000, 1000)
SETUP = PairSetup(1, 2, "LOG_RATIO", "SF_PAIR_DIVERGENCE", "08_XL_RANGE_BREAK",
                  "LONG_LEFT_SHORT_RIGHT", (-2.1,), T-timedelta(days=3), T, T, T+timedelta(hours=1))
BUDGET = PairBudget(1000, 2000, 1500, 1000, 4, True)
LOC = ShortLocate(2, T, T+timedelta(days=1), 1000, .1)


def plan(**overrides):
    args = dict(setup=SETUP, left=A, right=B, as_of=T, locate=LOC, fee_per_share=0,
                budget=BUDGET, reservations=[], right_units_per_left=2)
    args.update(overrides)
    return plan_pair(**args)


def test_reserves_both_legs_and_round_trip_fees():
    assert plan().reservation == PairReservation(1,2,5,-10,500,500,1000)
    assert plan(fee_per_share=.10).reservation.collateral == pytest.approx(802.4)
    assert plan(budget=replace(BUDGET, allow_short=False)).reason == "SHORT_DISABLED"


def test_reversed_pair_is_same_exposure():
    item = PairReservation(2,1,-2,1,100,100,200)
    assert plan(reservations=[item]).reason == "DUPLICATE_PAIR"
    assert plan(reservations=[replace(item, collateral=10)]).reason == "INVALID_RESERVATIONS"


def test_shared_name_capacity_and_locate_do_not_net():
    item = PairReservation(3,2,1,-6,50,300,350)
    result = plan(reservations=[item], locate=replace(LOC, shares=10))
    assert result.reservation.right_shares == -4
    assert plan(reservations=[item], locate=replace(LOC, shares=6)).reason == "CAPACITY_EXHAUSTED"
    assert plan(reservations=[item], budget=replace(BUDGET, symbol_limit=390)).reservation is None
    assert plan(reservations=[item], budget=replace(BUDGET, max_pairs=1)).reason == "PAIR_COUNT_LIMIT"


@pytest.mark.parametrize("changes", [dict(budget=replace(BUDGET,pair_limit=199)),
    dict(budget=replace(BUDGET,gross_limit=199)), dict(left=replace(A,ask_size=0)),
    dict(right_units_per_left=.000001),dict(setup=replace(SETUP,direction="SHORT_LEFT_LONG_RIGHT"))])
def test_fail_closed(changes):
    assert plan(**changes).reservation is None


def test_block_sizing_and_execution_depth():
    result = plan(right_units_per_left=1.5, right=replace(B,bid_size=4))
    assert (result.reservation.left_shares, result.reservation.right_shares) == (2,-3)


def test_model_hedge_binds_formation_units_and_midprices():
    from src.strategies.pairs_divergence_reversion.classic_pairs import formation_hedge
    rows = [(2*x+10,x) for x in range(10,31)]
    for method in ("STATIC_OLS","ENGLE_GRANGER"):
        assert formation_hedge(method,rows) == ("SHARES",2)
    assert formation_hedge("DISTANCE_NORMALIZED",rows) == ("SHARES",3)
    assert formation_hedge("STATIC_OLS",[(30-i,20+i) for i in range(20)]) is None
    assert formation_hedge("KALMAN_INNOVATION",rows) is None
    for method in ("LOG_RATIO","ROBUST_LOG_RATIO","EMPIRICAL_RATIO_TAIL"):
        hedge = formation_hedge(method, rows)
        setup = replace(SETUP,method=method,formation_hedge=hedge)
        res = plan(setup=setup,left=replace(A,bid=100),right=replace(B,ask=50),right_units_per_left=None)
        assert (res.reservation.left_shares,res.reservation.right_shares)==(5,-10)
    assert plan(right_units_per_left=None).reason == "NO_MODEL_HEDGE"


def test_reused_displayed_depth_cannot_be_double_counted():
    reserved = PairReservation(3,2,1,-6,50,300,350)
    assert plan(reservations=[reserved],right=replace(B,bid_size=7)).reason == "CAPACITY_EXHAUSTED"
    other_side = replace(reserved,left_shares=-1,right_shares=6)
    assert plan(reservations=[other_side],right=replace(B,bid_size=7)).reservation is not None
