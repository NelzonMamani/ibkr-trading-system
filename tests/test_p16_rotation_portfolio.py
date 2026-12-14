from dataclasses import replace
from datetime import datetime, timedelta, timezone
import pytest
from src.strategies.cross_sectional_relative_strength_rotation.portfolio import (
    RotationBook, RotationQuote, rebalance_rotation,
)

T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
Q = tuple(RotationQuote(i, T, 9.9, 10.1, 1000, 1000) for i in (1, 2, 3))


def run(book=RotationBook(100), ranked=(1, 2), quotes=Q, **changes):
    controls = dict(ranked_at=T-timedelta(minutes=1), as_of=T, target_count=1, exit_rank=1)
    return rebalance_rotation(book, ranked, quotes, **(controls | changes))


def test_long_only_cost_and_spread():
    result = run(fee_per_share=.1)
    assert result.book.holdings == ((1,9),)
    assert result.book.cash == pytest.approx(8.2)
    assert result.fees == pytest.approx(.9)
    assert result.estimated_spread_cost == pytest.approx(.9)
    assert result.gross_traded == pytest.approx(90.9)


def test_buffer_and_cash_reinvestment():
    book = RotationBook(0, ((2,10),))
    assert run(book, exit_rank=2).selected == (2,)
    conserved = run(book)
    assert conserved.book.holdings == () and conserved.unfilled == ((1,9),)
    assert conserved.book.cash == 99
    switched = run(book, reinvest_sales=True)
    assert switched.book.holdings == ((1,9),)
    assert [f.shares for f in switched.fills] == [-10,9]


def test_empty_rank_exits_and_depth_limits():
    result = run(RotationBook(0, ((1,10),)), (), (replace(Q[0], bid_size=4),))
    assert result.book.holdings == ((1,6),) and result.unfilled == ((1,-6),)


def test_rank_age_and_multiple_slots():
    x = run(target_count=2, exit_rank=2, maximum_weight=.3)
    assert x.book.holdings == ((1,2),(2,2))
    with pytest.raises(ValueError):
        run(x.book)
    with pytest.raises(ValueError):
        run(valid_until=T)
    assert run(gross_turnover_cap=.2).book.holdings == ((1,1),)


@pytest.mark.parametrize("qs", [(), (Q[0],Q[0]), (replace(Q[0], at=T+timedelta(seconds=1)),),
    (replace(Q[0], at=T-timedelta(seconds=30)),), (replace(Q[0], ask=9),)])
def test_bad_marks_fail_before_fill(qs):
    with pytest.raises(ValueError):
        run(quotes=qs)


def test_explicit_weights_override_rank_buffer():
    book = RotationBook(100, ((3,2),))
    ranked = (1,2,3)
    result = run(book, ranked, target_count=2, exit_rank=3, target_weights={1:.2,2:.5})
    assert result.selected == (1,2)
    assert result.book.holdings == ((1,2),(2,5))
    with pytest.raises(ValueError):
        run(target_weights={1:1.1})


def test_settlement_blocks_later_decision_until_supplied_release_date():
    switch = run(RotationBook(0, ((2,10),)), sale_settles_at=T+timedelta(days=1))
    assert switch.book.unsettled == ((T+timedelta(days=1),99),)
    for elapsed, expected in ((timedelta(hours=1), ()), (timedelta(days=1), ((1,9),))):
        later = T+elapsed
        next_run = run(switch.book, as_of=later, ranked_at=later-timedelta(seconds=1),
                       quotes=tuple(replace(q, at=later) for q in Q))
        assert next_run.book.holdings == expected
