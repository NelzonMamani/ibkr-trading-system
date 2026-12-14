from math import exp, sin, cos

import pytest

from src.strategies.pairs_divergence_reversion.dependence import copula_scores, factor_scores


def sample(width):
    rows = [(100, 54, 80)]
    for i in range(60):
        factor = 0.009 * sin(0.71 * i)
        daily = (1.3 * factor + 0.003 * cos(i), factor + 0.002 * sin(1.7 * i), factor)
        rows.append(tuple(price * exp(change) for price, change in zip(rows[-1], daily)))
    return [r[:width] for r in rows]


@pytest.mark.parametrize("func,method,width", [(copula_scores, "GAUSSIAN_COPULA", 2),
                                               (factor_scores, "SECTOR_RESIDUAL", 3)])
def test_extreme_direction_symmetry_and_prefix(func, method, width):
    train = sample(width)
    current = list(train[-1])
    current[0] *= 1.07
    current[1] *= .94
    result = func(method, train, [current])
    assert result[0] > 2
    swap = lambda r: (r[1], r[0], *r[2:])
    assert func(method, list(map(swap, train)), [swap(current)])[0] == pytest.approx(-result[0])
    assert func(method, train, [current, train[-1]])[0] == result[0]


@pytest.mark.parametrize("func,method,width", [(copula_scores, "GAUSSIAN_COPULA", 2),
                                               (factor_scores, "SECTOR_RESIDUAL", 3)])
def test_inadequate_formation_and_invalid_inputs(func, method, width):
    train = sample(width)
    assert func(method, train[:20], train[-1:]) is None
    assert func(method, [train[0]] * 31, train[-1:]) is None
    assert func(method, train, [[0] * width]) is None
    assert func("unknown", train, train[-1:]) is None


def test_copula_ignores_common_extreme_without_relatively_cheap_leg():
    train = sample(2)
    assert copula_scores("GAUSSIAN_COPULA", train,
                         [tuple(v * 1.5 for v in train[-1])]) == (0.0,)


def test_factor_rejects_redundant_legs():
    train = [(r[0], r[0] * 2, r[2]) for r in sample(3)]
    assert factor_scores("SECTOR_RESIDUAL", train, train[-1:]) is None


def test_external_pca_freezes_fit_and_is_invariant_to_peer_order():
    from src.strategies.pairs_divergence_reversion.dependence import pca_scores
    train = [(*r, r[2] * exp(0.002 * cos(i))) for i, r in enumerate(sample(3))]
    l, r, p, q = train[-1]
    held = [(l * 1.07, r * .94, p, q)]
    score = pca_scores("PCA_RESIDUAL", train, held)
    assert score[0] > 2
    assert pca_scores("PCA_RESIDUAL", train, held + [train[-1]])[0] == score[0]
    permute = lambda a: (a[0], a[1], a[3], a[2])
    assert pca_scores("PCA_RESIDUAL", list(map(permute, train)), list(map(permute, held))) == pytest.approx(score)


def test_pca_rejects_missing_or_unsuitable_peer_panel():
    from src.strategies.pairs_divergence_reversion.dependence import pca_scores
    base = sample(3)
    assert pca_scores("PCA_RESIDUAL", base, base[-1:]) is None
    for extra in (lambda r: 10, lambda r: 1 / r[2]):
        train = [(*r, extra(r)) for r in base]
        assert pca_scores("PCA_RESIDUAL", train, train[-1:]) is None
    assert pca_scores("PCA_RESIDUAL", [(*r, r[2] * 2) for r in base], base[-1:]) is None
