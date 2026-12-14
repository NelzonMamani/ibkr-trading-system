from random import Random

import pytest

from src.strategies.pairs_divergence_reversion.classic_pairs import (
    CLASSIC_METHODS, classic_scores, formation_distance,
)


def sample(independent=False):
    rng = Random(727)
    right, other = 100.0, 100.0
    rows = []
    for _ in range(160):
        right += rng.gauss(0, .8)
        other += rng.gauss(0, .8)
        rows.append((other if independent else 2 * right + rng.gauss(0, .3), right))
    return rows


@pytest.mark.parametrize("method", CLASSIC_METHODS)
def test_frozen_fit_and_out_of_sample_direction(method):
    rows = sample()
    base = rows[-1][1]
    shock = (2 * base + 10, base)
    scores = classic_scores(method, rows, [shock, (2 * base - 10, base)])
    assert scores[0] > 0 > scores[1]
    assert classic_scores(method, rows, [shock]) == scores[:1]


def test_distance_ranks_on_formation():
    assert formation_distance([(10, 5), (11, 5.5)]) == 0
    assert formation_distance([(10, 5), (12, 5)]) == pytest.approx(.04)


def test_independent_walks_fail_cointegration_gate():
    rows = sample(independent=True)
    assert classic_scores("ENGLE_GRANGER", rows, [rows[-1]]) is None


@pytest.mark.parametrize("method", CLASSIC_METHODS)
def test_missing_or_uninformative_history_rejected(method):
    for rows in ([(-1., 1.)] * 100, [(100., 100.)] * 100, sample()[:4]):
        assert classic_scores(method, rows, [(110., 100.)]) is None


def test_stationary_levels_are_not_qualified_as_cointegrated():
    rng = Random(32)
    rows = []
    for _ in range(160):
        right = 50 + rng.gauss(0, 2)
        rows.append((3 * right + rng.gauss(0, .2), right))
    assert classic_scores("STATIC_OLS", rows, [rows[-1]]) is not None
    assert classic_scores("ENGLE_GRANGER", rows, [rows[-1]]) is None


@pytest.mark.parametrize("method", ["ROBUST_LOG_RATIO", "EMPIRICAL_RATIO_TAIL"])
def test_monotone_training_ratio_has_no_completed_reversions(method):
    assert classic_scores(method, [(100 + i, 50) for i in range(100)], [(212, 50)]) is None


def test_empirical_extreme_is_finite_and_saturates():
    rows = sample()
    normal, extreme = classic_scores("EMPIRICAL_RATIO_TAIL", rows, [(400, 100), (4000, 100)])
    assert 2 < normal == extreme < 4


def test_mad_score_resists_one_formation_outlier():
    rows = [(100 + i % 7, 100) for i in range(140)]
    dirty = list(rows)
    dirty[-1] = (1e7, 100)
    holdout = [(109, 100)]
    clean_score = classic_scores("ROBUST_LOG_RATIO", rows, holdout)
    assert classic_scores("ROBUST_LOG_RATIO", dirty, holdout) == clean_score
