from datetime import datetime, timezone, timedelta
from dataclasses import replace
import pytest
from src.strategies.pairs_divergence_reversion.paired_replay import (
    LegQuote, ShortLocate, open_pair, close_pair, exit_reason,
)

T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
D = timedelta(days=1)
A = LegQuote(1, T, 100, 101, 100, 100)
B = LegQuote(2, T, 50, 51, 100, 100)
LOC = ShortLocate(2, T, T+D, 20, .365)


def enter(**changes):
    args = dict(left=A, right=B, left_shares=10, right_shares=-20, as_of=T, locate=LOC, fee_per_share=.01)
    args.update(changes)
    return open_pair(**args)


def test_both_legs_and_costs():
    pos = enter()
    out = close_pair(pos, replace(A, stamp=T+D, bid=104, ask=105),
                     replace(B, stamp=T+D, bid=47, ask=48), as_of=T+D)
    assert (out.left_pnl, out.right_pnl) == (30, 40)
    assert out.borrow == pytest.approx(1)
    assert out.net_pnl == pytest.approx(68.4)
    assert close_pair(pos, replace(A, stamp=T+D), B, as_of=T+D) is None


@pytest.mark.parametrize("changes", [dict(right=replace(B, bid_size=19)), dict(right=A),
    dict(locate=replace(LOC, shares=19)), dict(locate=replace(LOC, observed=T+D)),
    dict(right_shares=20), dict(right=replace(B, stamp=T-timedelta(seconds=2)))])
def test_bad_entry_no_one_leg(changes):
    assert enter(**changes) is None


@pytest.mark.parametrize("entry,score,intact,borrow,elapsed,reason", [
    (2,-3,True,True,0,"CONVERGENCE"),(-2,-4,True,True,0,"ADVERSE_SPREAD"),
    (-2,-1,True,True,3,"TIME_LIMIT"),(2,1,False,True,0,"RELATIONSHIP_BREAK"),
    (2,1,True,False,0,"BORROW_RECALL"),(2,1,True,True,0,None)])
def test_exit(entry,score,intact,borrow,elapsed,reason):
    assert exit_reason(entry_score=entry, score=score, convergence_band=.3, adverse_limit=3.5,
                       relationship_intact=intact, short_available=borrow, elapsed=D*elapsed,
                       maximum_hold=D*2) == reason


def test_setup_owns_entry_direction_contracts_and_clock():
    from src.strategies.pairs_divergence_reversion.paired_replay import open_from_setup
    from src.strategies.pairs_divergence_reversion.setup_replay import PairSetup
    setup = PairSetup(1, 2, "LOG_RATIO", "SF_PAIR_DIVERGENCE", "08_XL_RANGE_BREAK",
                      "LONG_LEFT_SHORT_RIGHT", (-2.1,), T-D, T, T, T+D)
    args = dict(left_lots=10, right_lots=20, as_of=T, locate=LOC, fee_per_share=0)
    assert open_from_setup(setup, A, B, **args).right.shares == -20
    assert open_from_setup(replace(setup, outcome_known_at=T+D), A, B, **args) is None
    assert open_from_setup(setup, B, A, **args) is None
    assert open_from_setup(replace(setup, direction="SHORT_LEFT_LONG_RIGHT"), A, B, **args) is None
