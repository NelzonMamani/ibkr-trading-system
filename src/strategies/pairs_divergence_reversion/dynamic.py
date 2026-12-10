"""Formation-only OU fit and sequential Kalman innovations for paired daily closes.

Inputs are the caller's validated synchronous adjusted prices at equal session
intervals. Scores and positive hedge coefficients describe a relative-price
model in log prices. They do not specify executable share quantities.
"""
from math import isfinite, log, sqrt
from statistics import StatisticsError, fmean, linear_regression

from .partial_spread import partial_scores

DYNAMIC_METHODS = ("OU_EQUILIBRIUM", "KALMAN_INNOVATION", "PARTIAL_COINTEGRATION_FILTER")
_MIN_FORMATION = 40


def _ou_scores(formation, outcomes):
    # Regress log left on log right, then fit a discrete AR(1) to the spread.
    right, left = zip(*((r, l) for l, r in formation))
    hedge = linear_regression(right, left)
    if hedge.slope <= 0:
        return None
    residuals = [l - hedge.slope*r - hedge.intercept for l, r in formation]
    ar = linear_regression(residuals[:-1], residuals[1:])
    if not 0 < ar.slope < 1:
        return None
    half_life = -log(2) / log(ar.slope)
    if half_life > len(formation) / 4:
        return None
    equilibrium = ar.intercept / (1 - ar.slope)
    innovations = [b - ar.intercept - ar.slope*a for a, b in zip(residuals, residuals[1:])]
    sigma = sqrt(fmean(e*e for e in innovations) / (1-ar.slope**2))
    if sigma <= 1e-8:
        return None
    return tuple((l - hedge.slope*r - hedge.intercept - equilibrium) / sigma for l, r in outcomes)


def _kalman_scores(formation, outcomes):
    # The first half seeds the fit. From then on each close gets scored against
    # its prior state before it can update that state. Center x for conditioning.
    n = len(formation) // 2
    seed = formation[:n]
    center = fmean(r for _, r in seed)
    xs = [r-center for _, r in seed]
    ys = [l for l, _ in seed]
    fit = linear_regression(xs, ys)
    a, b = fit.intercept, fit.slope
    xx = sum(x*x for x in xs)
    noise = sum((y-a-b*x)**2 for x, y in zip(xs, ys)) / (n-2)
    if b <= 0 or xx <= 1e-12 or noise <= 1e-16:
        return None
    p00, p01, p11 = noise/n, 0.0, noise/xx
    # Fixed research process noise at 1% of seed parameter uncertainty per step.
    q00, q11 = .01*p00, .01*p11
    scores = []
    rest = formation[n:]
    for i, (y, right) in enumerate(rest + outcomes):
        x = right-center
        p00 += q00
        p11 += q11
        v0, v1 = p00+p01*x, p01+p11*x
        variance = noise + v0 + x*v1
        if variance <= 0 or b <= 0:
            return None
        innovation = y-a-b*x
        if i >= len(rest):
            scores.append(innovation / sqrt(variance))
        a += v0*innovation/variance
        b += v1*innovation/variance
        p00 -= v0*v0/variance
        p01 -= v0*v1/variance
        p11 -= v1*v1/variance
    return tuple(scores)


def dynamic_scores(method, formation, outcomes):
    """Return one signed score per outcome. Positive means left rich to right."""
    if method not in DYNAMIC_METHODS or len(formation) < _MIN_FORMATION or not outcomes:
        return None
    try:
        if any(type(p) not in (int, float) or not isfinite(p) or p <= 0
               for pair in (*formation, *outcomes) for p in pair):
            return None
        history = tuple((log(l), log(r)) for l, r in formation)
        held_out = tuple((log(l), log(r)) for l, r in outcomes)
        detector = {"OU_EQUILIBRIUM": _ou_scores, "KALMAN_INNOVATION": _kalman_scores,
                    "PARTIAL_COINTEGRATION_FILTER": partial_scores}[method]
        scores = detector(history, held_out)
        return scores if scores and all(map(isfinite, scores)) else None
    except (StatisticsError, OverflowError, TypeError, ValueError, ZeroDivisionError):
        return None
