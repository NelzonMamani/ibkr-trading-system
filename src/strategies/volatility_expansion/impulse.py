"""Directional shock entries with a baseline that ends before the initiating move."""

from statistics import median

from src.strategies.common.intraday_replay import covered_regular_session_window
from src.strategies.range_bound_fade.session_level_fades import _prior_range


METHODS = {
    "PARTICIPATION_IMPULSE": ("SF_VOLATILITY_EXPANSION", "XL_RANGE_BREAK"),
    "TWO_BAR_ACCELERATION": ("SF_VOLATILITY_EXPANSION", "XL_RANGE_BREAK"),
    "OUTSIDE_BAR_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "FAILED_OPPOSITE_BREAK_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "INTRADAY_BREAKAWAY_GAP_HOLD": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "OVERNIGHT_FULL_GAP_EXTENSION": ("SF_VOLATILITY_EXPANSION", "XL_HOD_BREAK"),
}

_TWO_BARS = {"TWO_BAR_ACCELERATION", "FAILED_OPPOSITE_BREAK_EXPANSION", "INTRADAY_BREAKAWAY_GAP_HOLD"}


def detect(method, side, bars, replay, assessed_at):
    if method not in METHODS or side not in ("LONG", "SHORT"):
        return None
    count = 2 if method in _TWO_BARS else 1
    length = replay.baseline_bars
    if type(length) is not int or length < 3 or len(bars) < count + length:
        return None
    baseline = bars[-count-length:-count]
    typical = median(b.high-b.low for b in baseline)
    volume = median(b.volume for b in baseline)
    if typical <= 0 or volume <= 0:
        return None
    long = side == "LONG"
    sign = 1 if long else -1

    def aligned(b):
        return (sign*b.open, b.high if long else -b.low,
                b.low if long else -b.high, sign*b.close)

    ceiling = max(aligned(b)[1] for b in baseline)
    floor = min(aligned(b)[2] for b in baseline)
    o, h, low, c = aligned(bars[-1])
    first_o, first_h, first_l, first_c = aligned(bars[-count])
    spread = h-low
    if not (spread > 0 and c > o and c >= low + .65*spread and c > ceiling):
        return None
    trigger = ceiling
    stop = low
    if method == "PARTICIPATION_IMPULSE":
        if not (spread >= 1.8*typical and c-o >= .65*spread and bars[-1].volume >= 1.6*volume):
            return None
    elif method == "OUTSIDE_BAR_EXPANSION":
        prior_o, prior_h, prior_l, prior_c = aligned(baseline[-1])
        if not (prior_c < prior_o and low < prior_l and h > prior_h
                and spread >= 1.5*typical and bars[-1].volume >= 1.25*volume):
            return None
    elif method == "TWO_BAR_ACCELERATION":
        first_spread = first_h-first_l
        if not (first_c > max(first_o, ceiling) and first_spread >= 1.25*typical
                and c > first_h and spread >= 1.15*first_spread and low >= first_l
                and bars[-1].volume > bars[-2].volume >= 1.2*volume):
            return None
        trigger = first_h
    elif method == "FAILED_OPPOSITE_BREAK_EXPANSION":
        if not (first_c < floor and first_c < first_o and first_l < floor
                and first_c <= first_l+.4*(first_h-first_l) and c > first_h
                and spread >= 1.5*typical and bars[-1].volume > max(volume, bars[-2].volume)):
            return None
        stop = min(first_l, low)
    elif method == "INTRADAY_BREAKAWAY_GAP_HOLD":
        if not (first_l > ceiling and first_c > first_o and first_h-first_l >= typical
                and bars[-2].volume >= 1.5*volume and low > ceiling and c > first_h):
            return None
        trigger, stop = first_h, ceiling
    else:
        window = covered_regular_session_window(assessed_at)
        if window is None or bars[0].timestamp != window.current_open:
            return None
        prior = _prior_range(replay, window, 1, side)
        if prior is None:
            return None
        prior_edge = prior[1] if long else -prior[0]
        if (min(aligned(b)[2] for b in bars) <= prior_edge or
                h <= max(aligned(b)[1] for b in bars[:-1]) or
                c <= max(aligned(b)[1] for b in bars[:-1]) or
                spread < 1.4*typical or bars[-1].volume < 1.3*volume):
            return None
        trigger = max(aligned(b)[1] for b in bars[:-1])
    # Project observed ranges from the trigger; available reward shrinks as the entry runs away.
    distance = max(ceiling-floor, typical, spread, first_h-first_l)
    target = trigger + 2.5 * distance
    if not stop < c < target or min(sign*stop, sign*target) <= 0:
        return None
    return sign*trigger, sign*stop, sign*target
