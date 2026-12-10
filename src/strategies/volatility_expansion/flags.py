"""Intraday flag continuations using a completed impulse, pause and fresh break."""

from math import isfinite
from statistics import median


METHODS = {
    "BULL_FLAG_BREAK": ("SF_BULL_FLAG", "XL_FLAG_BREAK"),
    "BEAR_FLAG_BREAK": ("SF_VOLATILITY_EXPANSION", "XL_FLAG_BREAK"),
    "TIGHT_SHELF_FLAG_BREAK": ("SF_TIGHT_FLAG", "XL_FLAG_BREAK"),
    "CONTRACTING_PENNANT_BREAK": ("SF_COMPRESSION_COIL", "XL_FLAG_BREAK"),
    "FLAG_EDGE_RECLAIM": ("SF_TIGHT_FLAG", "XL_FLAG_RECLAIM"),
    "FLAG_MEASURED_SECOND_LEG": ("SF_VOLATILITY_EXPANSION", "XL_MEASURED_MOVE"),
}


def detect(method, side, bars, replay, assessed_at):
    if (method not in METHODS or side not in ("LONG", "SHORT")
            or method == "BULL_FLAG_BREAK" and side != "LONG"
            or method == "BEAR_FLAG_BREAK" and side != "SHORT"):
        return None
    extended = method in ("FLAG_EDGE_RECLAIM", "FLAG_MEASURED_SECOND_LEG")
    suffix = 8 if extended else 7
    length = replay.baseline_bars
    if type(length) is not int or length < 3 or len(bars) < length + suffix:
        return None
    reference = bars[-length-suffix:-suffix]
    formation = bars[-suffix:]
    if any(not all(type(v) in (float, int) and isfinite(v) and v > 0
                   for v in (b.open, b.high, b.low, b.close, b.volume))
           or not b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
           for b in (*reference, *formation)):
        return None

    sign = 1 if side == "LONG" else -1
    def high(b):
        return b.high if sign == 1 else -b.low
    def low(b):
        return b.low if sign == 1 else -b.high

    pole = formation[:3]
    flag = formation[3:6]
    last = formation[-1]
    normal_range = median(b.high - b.low for b in reference)
    normal_vol = median(b.volume for b in reference)
    pole_vol = median(b.volume for b in pole)
    height = high(pole[-1]) - low(pole[0])
    if not (normal_range > 0 and height >= 3 * normal_range
            and all(sign*b.close > sign*b.open for b in pole)
            and sign*pole[0].close < sign*pole[1].close < sign*pole[2].close
            and high(pole[-1]) == max(map(high, pole))
            and sign*pole[-1].close > max(map(high, reference))
            and pole_vol >= 1.25*normal_vol):
        return None

    cap, floor = max(map(high, flag)), min(map(low, flag))
    width = cap-floor
    if not (0 < width <= .5*height and floor >= high(pole[-1]) - .5*height
            and cap <= high(pole[-1]) + .1*height
            and median(b.volume for b in flag) < pole_vol):
        return None
    if method in ("BULL_FLAG_BREAK", "BEAR_FLAG_BREAK"):
        tops, bottoms = list(map(high, flag)), list(map(low, flag))
        if not (tops[0] > tops[1] > tops[2] and bottoms[0] > bottoms[1] > bottoms[2]
                and abs((tops[0]-tops[2]) - (bottoms[0]-bottoms[2])) <= .3*width):
            return None
    if method in ("TIGHT_SHELF_FLAG_BREAK", "FLAG_EDGE_RECLAIM"):
        if width > .25*height or max(map(high, flag))-min(map(high, flag)) > .3*width:
            return None
    if method == "CONTRACTING_PENNANT_BREAK":
        if not (high(flag[0]) > high(flag[1]) > high(flag[2])
                and low(flag[0]) < low(flag[1]) < low(flag[2])):
            return None

    stop = floor
    trigger = cap
    if method == "FLAG_EDGE_RECLAIM":
        sweep = formation[-2]
        if not floor - width <= low(sweep) < floor or not low(sweep) < sign*sweep.close <= floor:
            return None
        trigger, stop = max(high(sweep), floor), low(sweep)
    if method == "FLAG_MEASURED_SECOND_LEG":
        escape = formation[-2]
        trigger = high(escape)
        if not (cap < sign*escape.close and cap <= low(last) and sign*last.close > trigger
                and escape.volume >= normal_vol):
            return None
        stop = cap

    target = cap + height
    flag_range = median(b.high-b.low for b in flag)
    if not (sign*last.close > max(trigger, sign*last.open) and low(last) > stop
            and last.high-last.low > 1.25*flag_range
            and last.volume >= 1.25*max(normal_vol, median(b.volume for b in flag))
            and high(last) < target and min(sign*trigger, sign*stop, sign*target) > 0):
        return None
    return sign*trigger, sign*stop, sign*target
