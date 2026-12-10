"""Measure compression on completed bars and release on a separate trigger bar."""

from math import isfinite
from statistics import fmean, pstdev


def _bands(bars):
    closes = [bar.close for bar in bars]
    center = fmean(closes)
    half_width = 2 * pstdev(closes)
    return center - half_width, center + half_width, 2 * half_width / center


def _keltner(bars, period):
    # Finite-window Keltner variant: SMA close and 1.5 times simple mean true range.
    current = bars[-period:]
    ranges = [max(bar.high, previous.close) - min(bar.low, previous.close)
              for previous, bar in zip(bars[-period-1:-1], current)]
    center = fmean(bar.close for bar in current)
    width = 1.5 * fmean(ranges)
    return center - width, center + width


def measure_squeeze(bars, variant, period, lookback):
    if (type(period) is not int or period < 3 or type(lookback) is not int or lookback < 1
            or variant not in {"BANDWIDTH", "KELTNER"}):
        return None
    required = period + (lookback if variant == "BANDWIDTH" else 1) + 1
    if len(bars) < required:
        return None
    bars = bars[-required:]
    if any(not all(isfinite(x) and x > 0 for x in (b.low, b.high, b.open, b.close, b.volume))
           or not b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high for b in bars):
        return None
    prior = bars[:-1]
    low, high, width = _bands(prior[-period:])
    _, release_high, release_width = _bands(bars[-period:])
    if bars[-1].close <= max(high, bars[-1].open) or release_width <= width:
        return None
    info = {"squeeze_variant": variant, "band_period": period, "pre_break_upper_band": high,
            "pre_break_bandwidth": width, "release_bandwidth": release_width}
    if variant == "BANDWIDTH":
        widths = [_bands(prior[i:i+period])[2] for i in range(lookback)]
        if width > min(widths) or width >= max(widths):
            return None
        info.update(bandwidth_lookback=lookback, prior_min_bandwidth=min(widths))
    else:
        kc_low, kc_high = _keltner(prior, period)
        _, release_kc_high = _keltner(bars, period)
        if low < kc_low or high > kc_high or release_high <= release_kc_high:
            return None
        info.update(pre_break_keltner_low=kc_low, pre_break_keltner_high=kc_high,
                    release_upper_band=release_high, release_keltner_high=release_kc_high)
    return info
