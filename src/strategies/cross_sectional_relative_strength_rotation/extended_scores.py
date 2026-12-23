"""Formation-window scores. The adapter verifies contracts, sessions and observation clocks."""
from math import isfinite, log
from statistics import StatisticsError, fmean, linear_regression, stdev


EXTENDED_METHODS = ("HIGH_52W_PROXIMITY", "FROG_IN_PAN", "MARKET_RESIDUAL_MOMENTUM",
                    "MOMENTUM_ACCELERATION", "RS_LINE_BREAKOUT", "RS_LINE_RECLAIM")


def _prices(values, count):
    if not isinstance(values, (tuple, list)) or len(values) < count:
        return None
    window = values[-count:]
    try:
        valid = all(type(price) in (float, int) and isfinite(price) and price > 0 for price in window)
    except OverflowError:
        return None
    return window if valid else None


def _returns(values):
    return [log(b) - log(a) for a, b in zip(values, values[1:])]


def extended_score(method, closes, *, benchmark_closes=None, highs=None):
    """Higher is stronger. One observation per completed, aligned trading session."""
    if method in ("RS_LINE_BREAKOUT", "RS_LINE_RECLAIM"):
        count = 65 if method == "RS_LINE_BREAKOUT" else 51
        prices, market = _prices(closes, count), _prices(benchmark_closes, count)
        if prices is None or market is None or len(closes) != len(benchmark_closes):
            return None
        line = [log(price) - log(index) for price, index in zip(prices, market)]
        if method == "RS_LINE_BREAKOUT":
            # 63-session resistance. Require today's fresh break and reject an
            # already active breakout on the immediately preceding observation.
            prior, current = max(line[:-2]), max(line[1:-1])
        else:
            # Crossing the concurrent 50-day geometric moving average of the ratio.
            prior, current = fmean(line[:-1]), fmean(line[1:])
        if line[-2] > prior or line[-1] <= current:
            return None
        return line[-1] - current
    if method == "HIGH_52W_PROXIMITY":
        prices, peaks = _prices(closes, 252), _prices(highs, 252)
        if prices is None or peaks is None or len(closes) != len(highs):
            return None
        if any(peak < close for peak, close in zip(peaks, prices)):
            return None
        return prices[-1] / max(peaks)
    if method == "FROG_IN_PAN":
        prices = _prices(closes, 253)
        if prices is None:
            return None
        formation = prices[:-21]
        if formation[-1] <= formation[0]:
            return None
        # Among positive-momentum names, invert information discreteness so that
        # more up days for a given winner yield a higher score. Flat days count in N.
        moves = _returns(formation)
        return sum((move > 0) - (move < 0) for move in moves) / len(moves)
    if method == "MARKET_RESIDUAL_MOMENTUM":
        prices, market = _prices(closes, 253), _prices(benchmark_closes, 253)
        if prices is None or market is None or len(closes) != len(benchmark_closes):
            return None
        stock_r, market_r = _returns(prices), _returns(market)
        # 168 sessions to fit, 63 to score, skip latest 21. A one-factor adaptation.
        try:
            fit = linear_regression(market_r[:168], stock_r[:168])
        except StatisticsError:
            return None
        residuals = [y - fit.intercept - fit.slope*x
                     for x, y in zip(market_r[168:-21], stock_r[168:-21])]
        risk = stdev(residuals)
        if not isfinite(risk) or risk < 1e-10:
            return None
        value = fmean(residuals) / risk
        return value if isfinite(value) else None
    if method == "MOMENTUM_ACCELERATION":
        prices = _prices(closes, 127)
        if prices is None:
            return None
        previous = log(prices[63]) - log(prices[0])
        recent = log(prices[-1]) - log(prices[63])
        return recent - previous if recent > 0 else None
    return None
