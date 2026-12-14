"""Range fades with point-in-time price, oscillator and volume-profile evidence."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isclose, isfinite, sqrt
from statistics import fmean, pstdev


VALUE_METHODS = {
    "BOLLINGER_BAND_REENTRY": 2,
    "BOLLINGER_SECOND_TEST": 4,
    "VWAP_DEVIATION_REENTRY": 2,
    "RSI_EXTREME_EXIT": 2,
    "RSI_PRICE_DIVERGENCE": 4,
    "STOCHASTIC_EXTREME_EXIT": 2,
    "PROFILE_VALUE_EDGE_REJECTION": 2,
    "PROFILE_FAILED_AUCTION_REENTRY": 2,
}


VALUE_FAMILIES = {method: "SF_RANGE_BOUND_FADE" for method in VALUE_METHODS}
VALUE_FAMILIES.update({
    "VWAP_DEVIATION_REENTRY": "SF_VWAP_FADE",
    "PROFILE_VALUE_EDGE_REJECTION": "SF_KEY_LEVEL_RECLAIM",
    "PROFILE_FAILED_AUCTION_REENTRY": "SF_RANGE_FAILURE",
})
VALUE_TRIGGERS = {method: "XL_LIQUIDITY_SWEEP_RECLAIM" for method in VALUE_METHODS}


@dataclass(frozen=True)
class RangeVolumeProfile:
    symbol: str
    con_id: int
    start: datetime
    end: datetime
    received_at: datetime
    tick_size: float
    bins: tuple[tuple[float, float], ...]


def _number(value):
    return type(value) in (float, int) and isfinite(value)


def _profile_levels(profile, formation, probe):
    if not isinstance(profile, RangeVolumeProfile) or not isinstance(profile.symbol, str) or not profile.symbol.strip():
        return None
    if type(profile.con_id) is not int or profile.con_id <= 0 or not _number(profile.tick_size) or profile.tick_size <= 0:
        return None
    stamps = (profile.start, profile.end, profile.received_at, formation[0].timestamp,
              formation[-1].timestamp, probe.timestamp)
    if any(not isinstance(ts, datetime) or ts.utcoffset() is None for ts in stamps):
        return None
    if (profile.start != formation[0].timestamp or profile.end != formation[-1].timestamp + timedelta(minutes=1)
            or not profile.end <= profile.received_at <= probe.timestamp):
        return None
    # Require a full contiguous ladder: omitted intermediate bins can change the value area.
    if not isinstance(profile.bins, tuple) or len(profile.bins) < 3:
        return None
    prices, sizes = [], []
    for row in profile.bins:
        if not isinstance(row, tuple) or len(row) != 2:
            return None
        price, size = row
        if not (_number(price) and price > 0 and _number(size) and size >= 0):
            return None
        if not isclose(price / profile.tick_size, round(price / profile.tick_size), rel_tol=0, abs_tol=1e-6):
            return None
        if prices and not isclose(price-prices[-1], profile.tick_size, rel_tol=1e-8, abs_tol=1e-10):
            return None
        prices.append(price)
        sizes.append(size)
    if (not isclose(prices[0], min(b.low for b in formation), abs_tol=1e-9)
            or not isclose(prices[-1], max(b.high for b in formation), abs_tol=1e-9)
            or not isclose(sum(sizes), sum(b.volume for b in formation), rel_tol=1e-9)
            or sizes.count(max(sizes)) != 1):
        return None
    poc = sizes.index(max(sizes))
    low = high = poc
    total = sizes[poc]
    required_volume = .7 * sum(sizes)
    while total < required_volume:
        left = sizes[low-1] if low else -1
        right = sizes[high+1] if high+1 < len(sizes) else -1
        # Both tied adjacent bins are included; do not introduce a directional tie preference.
        if left >= right:
            low -= 1
            total += left
        if right >= left:
            high += 1
            total += right
    return prices[low], prices[poc], prices[high]


def _rsi(closes):
    changes = [b-a for a, b in zip(closes, closes[1:])]
    gain = fmean(max(d, 0) for d in changes[:14])
    loss = fmean(max(-d, 0) for d in changes[:14])
    for change in changes[14:]:
        gain = (13*gain + max(change, 0)) / 14
        loss = (13*loss + max(-change, 0)) / 14
    return 100 * gain / (gain+loss) if gain+loss else 50


def detect_value(method, side, bars, bounds, profile=None):
    if method not in VALUE_METHODS or side not in ("LONG", "SHORT") or len(bars) != len(bounds):
        return None
    size = VALUE_METHODS[method]
    formed, suffix = bars[:-size], bars[-size:]
    if len(formed) < 6:
        return None
    sign = 1 if side == "LONG" else -1
    lows = [b.low if sign == 1 else -b.high for b in suffix]
    highs = [b.high if sign == 1 else -b.low for b in suffix]
    closes = [sign*b.close for b in suffix]
    history = [sign*b.close for b in formed]
    lo, hi = bounds[-1]
    near, far = (lo, hi) if sign == 1 else (-hi, -lo)
    width = far-near
    midpoint = (near+far)/2
    if not (width > 0 and closes[-1] > sign*suffix[-1].open and closes[-1] > closes[-2]):
        return None
    target = midpoint
    if method.startswith("PROFILE_"):
        levels = _profile_levels(profile, formed, suffix[0])
        if levels is None:
            return None
        floor, center, ceiling = levels
        edge = floor if sign == 1 else -ceiling
        target = sign*center
        if not (lows[0] < edge < closes[-1] and lows[-1] > lows[0]):
            return None
        if method == "PROFILE_VALUE_EDGE_REJECTION" and not edge < closes[0] < target:
            return None
        if method == "PROFILE_FAILED_AUCTION_REENTRY" and not closes[0] < edge:
            return None
        trigger = max(edge, closes[0])
    elif method == "RSI_PRICE_DIVERGENCE":
        if len(history) < 15:
            return None
        first_rsi = _rsi(history + closes[:1])
        retest_rsi = _rsi(history + closes[:3])
        if not (lows[0] <= near+.15*width and lows[2] < min(near, lows[0])
                and lows[1] > lows[0] and closes[1] > closes[0] and closes[2] < closes[1]
                and retest_rsi > first_rsi and lows[3] > lows[2]
                and closes[3] > max(near, highs[2])):
            return None
        trigger = max(near, highs[2])
    elif method == "BOLLINGER_SECOND_TEST":
        if len(history) < 20:
            return None
        window = history[-20:]
        first_band = fmean(window) - 2*pstdev(window)
        retest_window = (history + closes[:2])[-20:]
        retest_band = fmean(retest_window) - 2*pstdev(retest_window)
        if not (lows[0] < first_band and lows[0] <= near + .15*width
                and closes[1] > closes[0] and lows[1] > lows[0]
                and retest_band < lows[2] < lows[0] and closes[2] < closes[1]
                and closes[3] > highs[1]):
            return None
        trigger, target = highs[1], far
    else:
        if lows[0] > near + .20*width or lows[-1] < lows[0]:
            return None
        if method in ("RSI_EXTREME_EXIT", "STOCHASTIC_EXTREME_EXIT"):
            if len(history) < 15:
                return None
            if method == "RSI_EXTREME_EXIT":
                pre = _rsi(history + closes[:1])
                post = _rsi(history + closes)
                threshold = 30
            else:
                def k(window):
                    bottom = min(b.low for b in window)
                    top = max(b.high for b in window)
                    if top == bottom:
                        return 50
                    value = 100*(window[-1].close-bottom)/(top-bottom)
                    return value if sign == 1 else 100-value
                pre, post, threshold = k(bars[-15:-1]), k(bars[-14:]), 20
            if not (pre < threshold <= post and lows[0] < near < closes[-1]):
                return None
            trigger = max(near, closes[0])
        else:
            if method == "BOLLINGER_BAND_REENTRY":
                if len(history) < 20:
                    return None
                window = history[-20:]
                center, deviation = fmean(window), pstdev(window)
            else:
                total = sum(b.volume for b in formed)
                if total <= 0:
                    return None
                typical = [sign*(b.high+b.low+b.close)/3 for b in formed]
                center = sum(p*b.volume for p,b in zip(typical, formed))/total
                deviation = sqrt(sum(b.volume*(p-center)**2 for p,b in zip(typical, formed))/total)
            trigger = center - 2*deviation
            target = center
            if deviation <= 0 or not closes[0] < trigger < closes[-1]:
                return None
    stop = min(lows[:-1])
    if lows[-1] <= stop or highs[-1] >= target:
        return None
    if not stop < closes[-1] < target or closes[-1] <= trigger:
        return None
    return sign*trigger, sign*stop, sign*target
