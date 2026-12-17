from dataclasses import replace

import pytest

from src.strategies.cross_sectional_relative_strength_rotation.classic_scores import classic_scores
from src.strategies.cross_sectional_relative_strength_rotation.rotation_demo import demo_snapshots
from test_p16_rotation_replay import run


def panel():
    return {1: [100 + i + i%3 for i in range(253)], 2: [400-i + i%4 for i in range(253)]}


@pytest.mark.parametrize("method,start,skip", [
    ("RETURN_21", 21, 0), ("RETURN_63", 63, 0), ("RETURN_126",126,0), ("RETURN_252",252,0),
    ("MOMENTUM_6_1",126,21), ("MOMENTUM_12_1",252,21),
])
def test_formation_endpoints(method,start,skip):
    p = panel()
    scores = classic_scores(method,p)
    assert scores[1] == pytest.approx(p[1][-1-skip]/p[1][-1-start]-1)
    assert scores[1] > scores[2]


@pytest.mark.parametrize("method", ["MOMENTUM_6_1","MOMENTUM_12_1","MULTI_HORIZON_6_12",
                                    "RISK_ADJUSTED_MULTI_HORIZON"])
def test_skipped_returns_never_change_score(method):
    p = panel()
    before = classic_scores(method,p)
    p[1][-21:] = [1]*21
    assert before[1] > before[2]
    assert classic_scores(method,p) == before


def test_sharpe_uses_known_risk_free_and_rejects_bad_inputs():
    p = panel()
    a = classic_scores("EXCESS_SHARPE_63",p,risk_free_returns=[0]*252)
    b = classic_scores("EXCESS_SHARPE_63",p,risk_free_returns=[.001]*252)
    assert b[1] < a[1] and a[1] > a[2]
    assert classic_scores("EXCESS_SHARPE_63",p) is None
    assert classic_scores("EXCESS_SHARPE_63",p,risk_free_returns=[0]*63) is None
    p[2] = [100]*253
    assert classic_scores("EXCESS_SHARPE_63",p,risk_free_returns=[0]*252) is None
    assert classic_scores("RISK_ADJUSTED_MULTI_HORIZON",p) is None


def test_incomplete_or_poisoned_cohort_fails_closed():
    p = panel()
    p[1][-2] = float("nan")
    assert classic_scores("RETURN_21",p) is None
    assert classic_scores("RETURN_21",{1:[10]*23,2:[20]*22}) is None
    assert classic_scores("RETURN_21",{1:[10]*21,2:[20]*21}) is None
    assert classic_scores("MULTI_HORIZON_6_12",{1:[10]*253,2:[30]*253}) == {1:0,2:0}


def test_rotation_replay_refuses_a_close_outside_float_range():
    frame, _ = demo_snapshots()
    prices = dict(frame.prices)
    prices[101] = (10**400, *prices[101][1:])

    with pytest.raises(ValueError, match="unqualified cross-sectional scores"):
        run([replace(frame, prices=prices)])

    step, = run([frame])
    assert step.ranking == (101, 102)
    assert step.rebalance.book.holdings == ((101, 36),)


def test_classic_scores_refuse_a_risk_free_return_outside_float_range():
    prices = panel()
    risk_free_returns = [0] * 252
    assert classic_scores("EXCESS_SHARPE_63", prices, risk_free_returns=risk_free_returns) is not None
    risk_free_returns[-1] = 10**400
    assert classic_scores("EXCESS_SHARPE_63", prices, risk_free_returns=risk_free_returns) is None
