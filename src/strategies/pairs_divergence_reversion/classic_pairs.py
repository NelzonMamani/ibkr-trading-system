"""Formation-only classic pair measurements on aligned adjusted closing prices.

DISTANCE_NORMALIZED is a centered, formation-anchored distance variant.
ENGLE_GRANGER uses a constant in the first stage and zero augmentation lags.
The caller owns timestamp, security identity, selection, and execution.
"""
from bisect import bisect_left, bisect_right
from math import isfinite, log, sqrt
from statistics import NormalDist, StatisticsError, fmean, linear_regression, median, pstdev


CLASSIC_METHODS = ("DISTANCE_NORMALIZED", "LOG_RATIO", "STATIC_OLS", "ENGLE_GRANGER",
                   "ROBUST_LOG_RATIO", "EMPIRICAL_RATIO_TAIL")


def _valid(rows):
    return all(isinstance(row, (tuple, list)) and len(row) == 2
               and all(type(value) in (float, int) and isfinite(value) and value > 0
                       for value in row) for row in rows)


def formation_distance(formation):
    """Sum squared differences of formation-rebased prices; lower ranks first.

    Compare only candidate pairs observed on the same calendar and sample size.
    """
    if len(formation) < 2 or not _valid(formation):
        return None
    left_base, right_base = formation[0]
    distance = sum((left / left_base - right / right_base) ** 2 for left, right in formation)
    return distance if isfinite(distance) else None


def formation_hedge(method, formation):
    """Right shares per left share, or unit right-dollar exposure per left dollar.

    Level-based estimates presume quote and formation prices share an adjustment
    basis. Refetch/reform the pair after a corporate action.
    """
    if method not in CLASSIC_METHODS or len(formation) < 20 or not _valid(formation):
        return None
    if method in ("LOG_RATIO", "ROBUST_LOG_RATIO", "EMPIRICAL_RATIO_TAIL"):
        return ("DOLLARS", 1.0)
    if method == "DISTANCE_NORMALIZED":
        ratio = formation[0][0] / formation[0][1]
    else:
        left, right = zip(*formation)
        try:
            ratio = linear_regression(right, left).slope
        except (StatisticsError, OverflowError, ValueError):
            return None
    return ("SHARES", ratio) if isfinite(ratio) and ratio > 0 else None


def _df_tstat(series, *, intercept):
    """t-stat on the lagged level in a zero-lag Dickey-Fuller regression."""
    lag = series[:-1]
    changes = [following - prior for prior, following in zip(lag, series[1:])]
    if intercept:
        x_mean, y_mean = fmean(lag), fmean(changes)
        lag = [v - x_mean for v in lag]
        changes = [v - y_mean for v in changes]
    ssx = sum(x*x for x in lag)
    if ssx == 0:
        return None
    slope = sum(x*y for x, y in zip(lag, changes)) / ssx
    sse = sum((y - slope*x)**2 for x, y in zip(lag, changes))
    if sse <= 0:
        return None
    dof = len(lag) - 1 - int(intercept)
    return slope * sqrt(dof * ssx / sse)


def _df_critical(n):
    # MacKinnon (2010), constant, one series, 5% finite-sample quantile.
    return -2.86154 - 2.8903/n - 4.234/n**2 - 40.04/n**3


def _i_one_candidate(series):
    differences = [y - x for x, y in zip(series, series[1:])]
    level_stat = _df_tstat(series, intercept=True)
    difference_stat = _df_tstat(differences, intercept=True)
    return (level_stat is not None and difference_stat is not None
            and level_stat >= _df_critical(len(series)-1)
            and difference_stat < _df_critical(len(differences)-1))


def _robust_scores(method, history, observed):
    # Require at least one completed return from each formation quartile to the
    # median on a subsequent bar. A monotone ratio can never qualify.
    ordered = sorted(history)
    n = len(ordered)
    center = median(ordered)
    low, high = ordered[(n-1)//4], ordered[3*(n-1)//4]
    if not low < center < high:
        return None
    saw_low = saw_high = reverted_low = reverted_high = False
    for value in history:
        reverted_low |= saw_low and value >= center
        reverted_high |= saw_high and value <= center
        saw_low |= value <= low
        saw_high |= value >= high
    if not (reverted_low and reverted_high):
        return None
    if method == "ROBUST_LOG_RATIO":
        width = 1.4826 * median([abs(v-center) for v in ordered])
        if width <= 1e-12:
            return None
        return tuple((v-center)/width for v in observed)
    if n < 60:
        return None
    # Smoothed empirical CDF: midpoint ranks for ties, finite scores outside
    # both formation extremes. The Gaussian quantile just sets a common scale.
    normal = NormalDist()
    return tuple(normal.inv_cdf((bisect_left(ordered,v) + bisect_right(ordered,v) + 1)/(2*(n+1)))
                 for v in observed)


def classic_scores(method, formation, outcomes):
    """Return holdout z-scores using one frozen formation fit, or None."""
    if (method not in CLASSIC_METHODS or len(formation) < 20 or not outcomes
            or not _valid(formation) or not _valid(outcomes)):
        return None
    rows = tuple(formation) + tuple(outcomes)
    n = len(formation)
    try:
        if method == "DISTANCE_NORMALIZED":
            left_base, right_base = formation[0]
            series = [left/left_base - right/right_base for left, right in rows]
        elif method in ("LOG_RATIO", "ROBUST_LOG_RATIO", "EMPIRICAL_RATIO_TAIL"):
            series = [log(left) - log(right) for left, right in rows]
            if method != "LOG_RATIO":
                return _robust_scores(method, series[:n], series[n:])
        else:
            left_prices, right_prices = zip(*formation)
            fit = linear_regression(right_prices, left_prices)
            if not isfinite(fit.slope) or fit.slope <= 0:
                return None
            series = [left - (fit.intercept + fit.slope * right) for left, right in rows]
            if method == "ENGLE_GRANGER":
                if n < 60 or not all(_i_one_candidate(leg) for leg in (left_prices, right_prices)):
                    return None
                stat = _df_tstat(series[:n], intercept=False)
                # MacKinnon (2010), two I(1) series, first-stage constant, 5%.
                critical = -3.33613 - 6.1101/(n-1) - 6.823/(n-1)**2
                if stat is None or stat >= critical:
                    return None
        center, width = fmean(series[:n]), pstdev(series[:n])
        if not isfinite(width) or width <= 1e-12:
            return None
        scores = tuple((value-center)/width for value in series[n:])
        return scores if all(isfinite(score) for score in scores) else None
    except (StatisticsError, OverflowError, ValueError):
        return None
