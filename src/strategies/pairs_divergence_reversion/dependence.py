"""Formation-only dependence screens on aligned adjusted-close observations."""
from bisect import bisect_left, bisect_right
from math import isfinite, log, sqrt
from statistics import NormalDist, StatisticsError, correlation, fmean, linear_regression, pstdev

_NORMAL = NormalDist()


def _log_rows(rows, width):
    if any(not isinstance(row, (tuple, list)) or len(row) != width or
           any(type(value) not in (float, int) or not isfinite(value) or value <= 0
               for value in row) for row in rows):
        raise ValueError("invalid aligned close")
    return [tuple(log(value) for value in row) for row in rows]


def _returns(rows):
    return [tuple(y - x for x, y in zip(prior, current))
            for prior, current in zip(rows, rows[1:])]


def _normal_score(ordered, value):
    """Smoothed empirical CDF with midranks, bounded even beyond observed tails."""
    rank = (bisect_left(ordered, value) + bisect_right(ordered, value)) / 2
    return _NORMAL.inv_cdf((rank + 0.5) / (len(ordered) + 1))


def copula_scores(method, formation, outcomes):
    """Conservative two-tail conditional Gaussian scores; positive means left rich.

    Both conditional dislocations must point to opposite legs. The weaker side
    determines the score. The Gaussian approximation has symmetric dependence.
    """
    if method != "GAUSSIAN_COPULA" or len(formation) < 31 or not outcomes:
        return None
    try:
        train = _log_rows(formation, 2)
        test = _log_rows(outcomes, 2)
        returns = _returns(train)
        left, right = zip(*returns)
        left_ordered, right_ordered = sorted(left), sorted(right)
        rho = correlation([_normal_score(left_ordered, x) for x in left],
                          [_normal_score(right_ordered, y) for y in right])
        if not 0 < rho < 1 - 1e-8:
            return None
        scale = sqrt(1 - rho * rho)
        scores = []
        for x, y in _returns([train[-1], *test]):
            u = _normal_score(left_ordered, x)
            v = _normal_score(right_ordered, y)
            left_condition = (u - rho * v) / scale
            right_condition = (v - rho * u) / scale
            if left_condition > 0 > right_condition:
                scores.append(min(left_condition, -right_condition))
            elif left_condition < 0 < right_condition:
                scores.append(-min(-left_condition, right_condition))
            else:
                scores.append(0.0)
        return tuple(scores)
    except (ValueError, StatisticsError, OverflowError):
        return None


def factor_scores(method, formation, outcomes):
    """Estimate stock returns against sector returns, then compare residual paths.

    Requires a positive factor beta in both legs. Fit their intercepts and hedge
    right-leg returns in beta-left / beta-right proportion. Center and scale
    cumulative residual divergence on the formation path only.
    """
    if method != "SECTOR_RESIDUAL" or len(formation) < 31 or not outcomes:
        return None
    try:
        train = _log_rows(formation, 3)
        test = _log_rows(outcomes, 3)
        returns = _returns(train)
        return _residual_scores(returns, _returns([train[-1], *test]))
    except (ValueError, StatisticsError, OverflowError):
        return None


def _residual_scores(returns, held_out):
    left, right, sector = zip(*returns)
    left_fit = linear_regression(sector, left)
    right_fit = linear_regression(sector, right)
    if min(left_fit.slope, right_fit.slope) <= 1e-8:
        return None
    hedge = left_fit.slope / right_fit.slope

    def residual_step(row):
        lret, rret, sret = row
        return (lret - left_fit.intercept - left_fit.slope * sret
                - hedge * (rret - right_fit.intercept - right_fit.slope * sret))

    path = [0.0]
    for row in returns:
        path.append(path[-1] + residual_step(row))
    center, width = fmean(path), pstdev(path)
    if width <= 1e-8:
        return None
    value = path[-1]
    scores = []
    for row in held_out:
        value += residual_step(row)
        scores.append((value - center) / width)
    return tuple(scores) if all(map(isfinite, scores)) else None


def _market_component(panel):
    """First PC of standardized peer returns, requiring a coherent common factor."""
    series = tuple(zip(*panel))
    means = tuple(map(fmean, series))
    widths = tuple(map(pstdev, series))
    if min(widths) <= 1e-8:
        return None

    def standardized(row):
        return tuple((v - m) / w for v, m, w in zip(row, means, widths))

    columns = tuple(zip(*map(standardized, panel)))
    matrix = tuple(tuple(fmean(a * b for a, b in zip(left, right)) for right in columns)
                   for left in columns)
    # Strictly positive off-diagonals select a common directional component
    # and make the positive principal vector unique.
    if min(min(row) for row in matrix) <= 0:
        return None
    size = len(columns)
    weights = (1 / sqrt(size),) * size
    for _ in range(128):
        product = tuple(sum(a * b for a, b in zip(row, weights)) for row in matrix)
        magnitude = sqrt(sum(v * v for v in product))
        updated = tuple(v / magnitude for v in product)
        change = max(abs(a - b) for a, b in zip(weights, updated))
        weights = updated
        if change < 1e-8:
            if magnitude / size < 0.5:
                return None

            def project(row):
                return sum(w * v for w, v in zip(weights, standardized(row)))

            return project
    return None


def pca_scores(method, formation, outcomes):
    """Project external peer returns on a frozen first PC and score the pair residual.

    Columns 0,1 are the traded stocks; all other columns are synchronous external
    peers. At least two peers and 30 formation returns are required. The caller
    binds each column to a distinct instrument and owns point-in-time selection.
    """
    if method != "PCA_RESIDUAL" or len(formation) < 31 or not outcomes:
        return None
    if not isinstance(formation[0], (tuple, list)) or len(formation[0]) < 4:
        return None
    width = len(formation[0])
    try:
        train = _log_rows(formation, width)
        test = _log_rows(outcomes, width)
        formation_returns = _returns(train)
        held_out = _returns([train[-1], *test])
        project = _market_component([row[2:] for row in formation_returns])
        if project is None:
            return None

        def projected(rows):
            return [(row[0], row[1], project(row[2:])) for row in rows]

        return _residual_scores(projected(formation_returns), projected(held_out))
    except (ValueError, StatisticsError, OverflowError):
        return None
