"""Optional market gates. Inputs are contemporaneous, complete, aligned formation series."""
from math import log
from statistics import fmean

from .extended_scores import _prices


REGIME_METHODS = ("MARKET_TREND_200", "DUAL_CASH_12_1", "BREADTH_200")


def allow_regime(method, *, closes, benchmark_closes=None, cash_closes=None, universe_closes=None):
    """False on unknown data. Cash is a supplied total-return series. Breadth is >50%."""
    if method == "MARKET_TREND_200":
        market = _prices(benchmark_closes, 200)
        return market is not None and market[-1] > fmean(market)
    if method == "DUAL_CASH_12_1":
        prices, cash = _prices(closes, 253), _prices(cash_closes, 253)
        if prices is None or cash is None or len(closes) != len(cash_closes):
            return False
        return log(prices[-22]) - log(prices[0]) > log(cash[-22]) - log(cash[0])
    if method == "BREADTH_200":
        if not isinstance(universe_closes, (list, tuple)) or len(universe_closes) < 2:
            return False
        above = 0
        for series in universe_closes:
            window = _prices(series, 200)
            if window is None:
                return False
            above += window[-1] > fmean(window)
        return above * 2 > len(universe_closes)
    return False
