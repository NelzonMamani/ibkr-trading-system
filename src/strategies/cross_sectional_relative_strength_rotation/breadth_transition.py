"""Measure breadth transitions on a fixed, aligned point-in-time comparison universe."""
from dataclasses import dataclass
from math import isfinite
from statistics import fmean


@dataclass(frozen=True)
class BreadthTransition:
    prior: float
    current: float
    signal: str


def breadth_transition(universe_closes, *, window=200, threshold=.5):
    """Emit the majority crossing once. The caller binds both dates to the same eligible universe."""
    if (type(window) is not int or window < 2 or type(threshold) not in (int, float)
            or not 0 < threshold < 1 or not isinstance(universe_closes, (tuple, list))
            or len(universe_closes) < 2):
        return None
    prior_count = current_count = 0
    history_length = None
    for series in universe_closes:
        if not isinstance(series, (list, tuple)) or len(series) < window + 1:
            return None
        if history_length is not None and len(series) != history_length:
            return None
        history_length = len(series)
        prices = series[-window-1:]
        if not all(type(p) in (float, int) and isfinite(p) and p > 0 for p in prices):
            return None
        prior_count += prices[-2] > fmean(prices[:-1])
        current_count += prices[-1] > fmean(prices[1:])
    prior, current = prior_count / len(universe_closes), current_count / len(universe_closes)
    if prior <= threshold < current:
        signal = "BREADTH_RECOVERY"
    elif current <= threshold < prior:
        signal = "BREADTH_DETERIORATION"
    else:
        signal = "UNCHANGED"
    return BreadthTransition(prior, current, signal)
