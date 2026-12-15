"""Cross-sectional formation scores on synchronized, completed adjusted-close panels.

Horizons use counts of trading sessions. Skip-21 variants omit all of the last
21 returns, approximating prior 2–12 calendar-month momentum. The caller binds
instruments, dates and point-in-time universe. Higher scores rank first.
"""
from math import isfinite, sqrt
from statistics import fmean, stdev, pstdev

_RETURN_WINDOWS = {
    "RETURN_21": (21, 0), "RETURN_63": (63, 0),
    "RETURN_126": (126, 0), "RETURN_252": (252, 0),
    "MOMENTUM_6_1": (126, 21), "MOMENTUM_12_1": (252, 21),
}
CLASSIC_METHODS = frozenset(_RETURN_WINDOWS) | {
    "MULTI_HORIZON_6_12", "RISK_ADJUSTED_MULTI_HORIZON", "EXCESS_SHARPE_63",
}


def _number(value):
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def _window(prices, start, skip):
    return prices[-1-skip] / prices[-1-start] - 1


def _standardize(scores):
    average = fmean(scores.values())
    dispersion = pstdev(scores.values())
    return {key: (value-average)/dispersion if dispersion else 0.0 for key, value in scores.items()}


def classic_scores(method, closes_by_id, *, risk_free_returns=None):
    """Return all cohort scores or None. No asset is silently dropped.

    The Sharpe variant takes a synchronized vector of daily simple risk-free
    returns, one per panel return. Multi-horizon weights are equal; the
    volatility-adjusted variant uses each return window's sample volatility.
    """
    if (not isinstance(method, str) or method not in CLASSIC_METHODS
            or not isinstance(closes_by_id, dict) or len(closes_by_id) < 2):
        return None
    needed = _RETURN_WINDOWS.get(method, (63 if method == "EXCESS_SHARPE_63" else 252, 0))[0]
    if not all(type(key) is int and key > 0 and isinstance(values, (tuple, list))
               and len(values) > needed and all(_number(p) and p > 0 for p in values)
               for key, values in closes_by_id.items()):
        return None
    lengths = {len(values) for values in closes_by_id.values()}
    if len(lengths) != 1:
        return None
    if method == "EXCESS_SHARPE_63" and (
        not isinstance(risk_free_returns, (tuple, list)) or len(risk_free_returns) != lengths.pop()-1
        or not all(_number(r) and r > -1 for r in risk_free_returns)
    ):
        return None
    if method != "EXCESS_SHARPE_63" and risk_free_returns is not None:
        return None

    scores, short, long = {}, {}, {}
    for key, prices in closes_by_id.items():
        if method in _RETURN_WINDOWS:
            scores[key] = _window(prices, *_RETURN_WINDOWS[method])
        elif method == "EXCESS_SHARPE_63":
            excess = [b/a - 1 - r for a,b,r in zip(prices[-64:-1], prices[-63:], risk_free_returns[-63:])]
            if not all(map(isfinite, excess)):
                return None
            dispersion = stdev(excess)
            if dispersion <= 1e-12:
                return None
            scores[key] = fmean(excess) / dispersion * sqrt(252)
        else:
            for horizon, store in ((126, short), (252, long)):
                value = _window(prices, horizon, 21)
                if method == "RISK_ADJUSTED_MULTI_HORIZON":
                    sample = prices[-1-horizon:-21]
                    returns = [b/a - 1 for a,b in zip(sample, sample[1:])]
                    if not all(map(isfinite, returns)):
                        return None
                    volatility = stdev(returns) * sqrt(252)
                    if volatility <= 1e-12:
                        return None
                    value /= volatility
                if not isfinite(value):
                    return None
                store[key] = value
    if short:
        a, b = _standardize(short), _standardize(long)
        scores = {key: 0.5*a[key] + 0.5*b[key] for key in a}
    return scores if all(map(isfinite, scores.values())) else None
