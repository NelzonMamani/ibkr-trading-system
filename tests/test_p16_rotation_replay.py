from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategies.cross_sectional_relative_strength_rotation.rotation_demo import demo_snapshots
from src.strategies.cross_sectional_relative_strength_rotation.rotation_replay import replay_snapshots


def run(frames):
    return replay_snapshots(frames, starting_cash=10000, method="RETURN_21", target_count=1,
                            exit_rank=1, maximum_weight=.45, fee_per_share=.01)


def test_two_folds_rotate_without_resetting_positions_or_cash():
    a, b = run(demo_snapshots())
    assert a.ranking == (101, 102) and b.ranking == (102, 101)
    sold, bought = b.rebalance.fills
    assert sold.shares == -dict(a.rebalance.book.holdings)[101] and bought.con_id == 102
    expected = a.rebalance.book.cash - sum(f.shares*f.price+f.fee for f in b.rebalance.fills)
    assert b.rebalance.book.cash == pytest.approx(expected)


def test_portfolio_replay_rejects_float_ids_in_the_declared_universe():
    first, _ = demo_snapshots()
    invalid = replace(first, universe=frozenset(float(cid) for cid in first.universe))
    with pytest.raises(ValueError, match="historical panel"):
        run((invalid,))
    result, = run((first,))
    assert result.ranking == (101, 102)


def test_future_history_bad_membership_or_overlapping_rebalances_rejected():
    a, b = demo_snapshots()
    for frames in ((a,replace(b, history_known_at=b.fill_at)), (replace(a, universe=frozenset({101})),),
                   (a,a), (replace(a, membership_known_at=a.ranked_at+timedelta(days=1)),)):
        with pytest.raises(ValueError):
            run(frames)
