"""Close-based P18 rules. The caller supplies consecutive, completed observations.

A transition is +1/-1 only on entering the corresponding state. Prices must
share one adjustment basis. Lookbacks count observations, not civil days.
"""
from math import isfinite, log
from statistics import fmean

TREND_RULES = {
    "PRICE_SMA": (200,),
    "PRICE_EMA": (200,),
    "DUAL_SMA": (50, 200),
    "DUAL_EMA": (50, 200),
    "TRIPLE_SMA": (20, 50, 200),
    "TRIPLE_EMA": (20, 50, 200),
    "MACD_SIGNAL": (12, 26, 9),
    "REGRESSION_SLOPE": (90,),
    "TIME_SERIES_MOMENTUM": (252,),
    "MULTI_HORIZON_MOMENTUM": (63, 126, 252),
}


def _sign(value):
    return int(value > 0) - int(value < 0)


def _finite_mean(values):
    try:
        return fmean(values)
    except OverflowError:
        # Finite inputs can overflow the sum even when their mean is representable.
        scale = max(abs(value) for value in values)
        return fmean(value / scale for value in values) * scale


def _ema_series(prices, period):
    result = [_finite_mean(prices[:period])]
    weight = 2 / (period + 1)
    for price in prices[period:]:
        result.append(result[-1] + weight * (price - result[-1]))
    return result


def _state(rule, prices, periods):
    if rule == "REGRESSION_SLOPE":
        period = periods[0]
        # Center both axes. With a positive denominator, covariance sets slope sign.
        ys = [log(x) for x in prices[-period:]]
        middle = (period - 1) / 2
        average = fmean(ys)
        return _sign(sum((i - middle) * (y - average) for i, y in enumerate(ys)))
    if rule in {"TIME_SERIES_MOMENTUM", "MULTI_HORIZON_MOMENTUM"}:
        # Multi-horizon unanimity enables a neutral state on disagreement.
        votes = [_sign(prices[-1] - prices[-1 - period]) for period in periods]
        return votes[0] if all(vote == votes[0] for vote in votes) else 0
    if rule == "MACD_SIGNAL":
        fast, slow, signal = periods
        fast_values = _ema_series(prices, fast)[slow-fast:]
        slow_values = _ema_series(prices, slow)
        line = [a-b for a, b in zip(fast_values, slow_values)]
        return _sign(line[-1] - _ema_series(line, signal)[-1])
    if rule.endswith("EMA"):
        averages = [_ema_series(prices, period)[-1] for period in periods]
    else:
        averages = [_finite_mean(prices[-period:]) for period in periods]
    if len(averages) == 1:
        return _sign(prices[-1] - averages[0])
    if all(a > b for a, b in zip(averages, averages[1:])):
        return 1
    if all(a < b for a, b in zip(averages, averages[1:])):
        return -1
    return 0


def trend_transition(method, closes, periods=None):
    """Return a fresh signed transition. Invalid evidence and warm-up yield zero.

    TIME_SERIES_MOMENTUM uses the return of the supplied series. With adjusted
    equity closes this is absolute price momentum. A replication of the excess
    return signal requires a series deflated by a point-in-time cash index.
    """
    if not isinstance(method, str) or method not in TREND_RULES:
        return 0
    if periods is None:
        periods = TREND_RULES[method]
    if not isinstance(periods, (tuple, list)) or len(periods) != len(TREND_RULES[method]):
        return 0
    if any(type(n) is not int or n < 1 for n in periods):
        return 0
    ordered = periods[:2] if method == "MACD_SIGNAL" else periods
    if any(a >= b for a, b in zip(ordered, ordered[1:])):
        return 0
    if not isinstance(closes, (tuple, list)):
        return 0
    needed = max(periods)
    if method in {"TIME_SERIES_MOMENTUM", "MULTI_HORIZON_MOMENTUM"}:
        needed += 1
    elif method == "MACD_SIGNAL":
        needed = periods[1] + periods[2] - 1
    if len(closes) <= needed:
        return 0
    try:
        if any(type(x) not in (int, float) or not isfinite(x) or x <= 0 for x in closes):
            return 0
    except OverflowError:
        return 0
    current = _state(method, closes, periods)
    return current if current and current != _state(method, closes[:-1], periods) else 0


METHODS = frozenset(TREND_RULES)


def detect(method, bars):
    """Long-only adapter for the normal validated bar stream."""
    return trend_transition(method, [bar.close for bar in bars]) == 1
