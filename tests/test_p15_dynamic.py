from math import exp
from random import Random

import pytest

from src.strategies.pairs_divergence_reversion.dynamic import DYNAMIC_METHODS, dynamic_scores


def history():
    rng = Random(23)
    resid = 0.0
    pairs = []
    for i in range(120):
        r = 4.5 + .003*i
        resid = .73*resid + rng.gauss(0, .003)
        pairs.append((exp(.15+1.1*r+resid), exp(r)))
    return tuple(pairs)


@pytest.mark.parametrize("method", DYNAMIC_METHODS)
def test_signed_scores_are_causal_and_price_scale_invariant(method):
    h = partial_history(True) if method == "PARTIAL_COINTEGRATION_FILTER" else history()
    l, r = h[-1]
    obs = ((l*1.08,r), (l*.97,r))
    scores = dynamic_scores(method, h, obs)
    assert scores[0] > 2 and scores[1] < -2
    assert dynamic_scores(method, h, obs[:1]) == scores[:1]
    scaled = tuple((p*3, q) for p, q in h)
    assert dynamic_scores(method, scaled, tuple((p*3,q) for p,q in obs)) == pytest.approx(scores)


@pytest.mark.parametrize("method", DYNAMIC_METHODS)
def test_rejects_bad_evidence(method):
    h = history()
    assert dynamic_scores(method, h[:8], h[-1:]) is None
    assert dynamic_scores(method, h, ((20,0),)) is None
    assert dynamic_scores(method, ((100,50),)*60, h[-1:]) is None
    assert dynamic_scores(method, h, ((True,50),)) is None


def test_duplicate_held_out_price_updates_only_kalman_model():
    h = history()
    l, r = h[-1]
    obs = ((l*1.09,r),)*2
    a,b = dynamic_scores("OU_EQUILIBRIUM",h,obs)
    assert a == b
    a,b = dynamic_scores("KALMAN_INNOVATION",h,obs)
    assert a > b > 0

def partial_history(include_transient):
    rng = Random(0)
    permanent = transient = 0.0
    pairs = []
    for i in range(250):
        right = 4 + .002*i
        permanent += rng.gauss(0, .001)
        transient = .3*transient + rng.gauss(0, .005)
        left = .15 + 1.1*right + permanent
        pairs.append((exp(left + (transient if include_transient else 0)), exp(right)))
    return tuple(pairs)


def test_partial_screen_rejects_seeded_pure_random_walk():
    h = partial_history(False)
    assert dynamic_scores("PARTIAL_COINTEGRATION_FILTER", h, h[-1:]) is None
