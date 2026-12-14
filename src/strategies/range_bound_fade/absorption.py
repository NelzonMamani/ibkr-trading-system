"""Look for signed trading at a swept edge, then a completed inward price break."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isclose, isfinite
from statistics import median

from src.strategies.common.intraday_replay import aware_time


ABSORPTION_METHODS = {"FOOTPRINT_ABSORPTION_FADE": 2}


@dataclass(frozen=True)
class FootprintLevel:
    price: float
    buyer_initiated: int
    seller_initiated: int


@dataclass(frozen=True)
class RangeFootprint:
    symbol: str
    con_id: int
    source: str
    bar_start: datetime
    received: datetime
    levels: tuple[FootprintLevel, ...]


def detect_absorption(method, side, bars, bounds, replay, assessed_at):
    receipt = replay.footprint
    if (method not in ABSORPTION_METHODS or side not in ("LONG", "SHORT")
            or len(bars) != len(bounds) or len(bars) < 5
            or not isinstance(receipt, RangeFootprint)
            or receipt.symbol != replay.candidate.symbol or type(receipt.con_id) is not int
            or receipt.con_id != replay.candidate.con_id or not isinstance(receipt.source, str)
            or not receipt.source.strip() or not isinstance(receipt.levels, tuple)
            or len(receipt.levels) < 2):
        return None
    probe, confirm = bars[-2:]
    start, received, now, confirmed = map(aware_time, (
        receipt.bar_start, receipt.received, assessed_at, confirm.timestamp))
    if (None in (start, received, now, confirmed) or start != probe.timestamp
            or confirmed != start + timedelta(minutes=1)
            or not confirmed <= received <= confirmed + timedelta(minutes=1) <= now):
        return None
    levels = receipt.levels
    if any(not isinstance(level, FootprintLevel) or type(level.price) not in (int, float)
           or not isfinite(level.price) or not probe.low <= level.price <= probe.high
           or type(level.buyer_initiated) is not int or type(level.seller_initiated) is not int
           or min(level.buyer_initiated, level.seller_initiated) < 0
           or level.buyer_initiated + level.seller_initiated == 0 for level in levels):
        return None
    prices = {level.price for level in levels}
    if (len(prices) != len(levels) or not isclose(min(prices), probe.low)
            or not isclose(max(prices), probe.high)
            or sum(v.buyer_initiated + v.seller_initiated for v in levels) != probe.volume
            or probe.volume < 1.25 * median(b.volume for b in bars[:-2])):
        return None
    lo, hi = bounds[-1]
    width = hi - lo
    if not width > 0:
        return None
    long = side == "LONG"
    if long:
        qualifies = (lo - .15 * width <= probe.low < lo <= probe.close
                     and confirm.low > probe.low and confirm.close > probe.high)
        edge = [v for v in levels if v.price <= lo + .05 * width]
        aggressive = sum(v.seller_initiated for v in edge)
        other = sum(v.buyer_initiated for v in edge)
        trigger, stop = probe.high, probe.low
    else:
        qualifies = (hi + .15 * width >= probe.high > hi >= probe.close
                     and confirm.high < probe.high and confirm.close < probe.low)
        edge = [v for v in levels if v.price >= hi - .05 * width]
        aggressive = sum(v.buyer_initiated for v in edge)
        other = sum(v.seller_initiated for v in edge)
        trigger, stop = probe.low, probe.high
    if not qualifies or aggressive < .35 * probe.volume or aggressive < 2 * other:
        return None
    # A later quote inside the range cannot restore an already reached target.
    midpoint = (hi + lo) / 2
    if (long and confirm.high >= midpoint) or (not long and confirm.low <= midpoint):
        return None
    return trigger, stop, midpoint
