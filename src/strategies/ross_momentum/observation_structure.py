"""Retrospective P01 alignment evidence. No admission, sizing or execution."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from src.strategies.common.patterns.pullback_utils import has_contiguous_candle_history
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection


_WIDTH = {"10s": 10, "1m": 60, "5m": 300}


def _closed(bars, end, seconds):
    return (bars and not abcd_candle_rejection(bars, observed_at_utc=end, require_clock=True)
            and bars[-1].timestamp + timedelta(seconds=seconds) == end
            and has_contiguous_candle_history(bars, seconds)
            and all(b.volume > 0 for b in bars))


def _shape(frame, end, width):
    """Compare pre-break dips in the existing cup detector's 14-bar horizon.

    The last completed bar is withheld. Rim equality is exact, so near
    retests stay measurable without imposing a new price tolerance.
    """
    bars = frame[-14:-1]
    if len(bars) != 13 or not _closed(bars, end - timedelta(seconds=width), width):
        return dict(status="MISSING_HISTORY")
    peaks = [i for i in range(1, len(bars)-1)
             if bars[i-1].high < bars[i].high > bars[i+1].high]
    if len(peaks) < 2:
        return dict(status="MISSING_SWINGS")
    a, b = peaks[-2:]
    first, second = bars[a+1:b], bars[b+1:]
    left, right = bars[a].high, bars[b].high
    low1, low2 = min(x.low for x in first), min(x.low for x in second)
    depth1, depth2 = left - low1, right - low2
    if min(depth1, depth2) <= 0:
        return dict(status="NO_DIP")
    shorter = len(second) < len(first)
    shallower = depth2 < depth1
    if right > left or max(x.high for x in second) > left:
        status = "RIM_ALREADY_BROKEN"
    elif low2 < low1:
        status = "FIRST_LOW_LOST"
    elif right == left and shorter and shallower:
        status = "SHORT_SHALLOW_HANDLE"
    elif right < left and low2 >= low1 and len(second) >= len(first):
        status = "FAILED_CHALLENGE_BASE_HELD"
    else:
        status = "MIXED"
    return dict(status=status, first_high=left, second_high=right,
                first_low=low1, second_low=low2, first_bars=len(first),
                second_bars=len(second), shorter=shorter, shallower=shallower)


def structure_study(stock, frames, events, at):
    """One observation per contract, trigger price and traded 10s close crossing.

    Repeated reviews can join the same key. Never merge a slow signal on
    multiple possible crosses, missing evidence or unequal trigger prices.
    """
    groups, unresolved, shapes = {}, [], {}
    micro = frames.get("10s", ())
    for event in events:
        tf = event.get("timeframe")
        if tf not in _WIDTH or not all(k in event for k in ("trigger_cents","bar_close_utc","family","event_id")):
            unresolved.append(str(event.get("event_id", "UNKNOWN")))
            continue
        width = _WIDTH[tf]
        end = datetime.fromisoformat(event["bar_close_utc"]).astimezone(timezone.utc)
        event_id = event["event_id"]
        cents = event["trigger_cents"]
        if (end > at or end.timestamp() % width or type(cents) is not int or cents <= 0
                or event_id != f"{stock.con_id}:{event['family']}:{tf}:{int(end.timestamp())}"):
            unresolved.append(event_id)
            continue
        if tf not in shapes:
            bars = [bar for bar in frames.get(tf, ()) if bar.timestamp < end]
            shapes[tf] = _shape(bars, end, width)
        start = end - timedelta(seconds=width+10)
        path = [bar for bar in micro if start <= bar.timestamp < end]
        if len(path) != width//10 + 1 or not _closed(path, end, 10):
            unresolved.append(event_id)
            continue
        level = Decimal(cents) / 100
        closes = [Decimal(str(bar.close)) for bar in path]
        crosses = [bar.timestamp + timedelta(seconds=10)
                   for bar, before, after in zip(path[1:], closes, closes[1:])
                   if before <= level < after]
        if len(crosses) != 1 or closes[-1] <= level:
            unresolved.append(event_id)
            continue
        key = f"{stock.con_id}:{cents}:{int(crosses[0].timestamp())}"
        groups.setdefault(key, set()).add(event_id)
    return dict(execution_allowed=False, resolved_count=len(groups),
                groups={k: sorted(v) for k, v in groups.items()},
                unresolved=sorted(set(unresolved)), shape_by_timeframe=shapes)
