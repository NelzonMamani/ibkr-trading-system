"""Intraday failed auctions at pre-observed opening or prior-session boundaries."""
from datetime import timedelta

from src.strategies.common.intraday_replay import (
    bound_replay_history, covered_regular_session_window, positive_number,
)


SESSION_METHODS = {
    "OPENING_FIVE_MINUTE_FAILED_EXTENSION": 2,
    "INITIAL_BALANCE_FAILED_EXTENSION": 2,
    "PREVIOUS_SESSION_EXTREME_REENTRY": 2,
    "AGED_TWENTY_SESSION_EXTREME_REENTRY": 2,
}


def _prior_range(replay, window, count, side):
    history = replay.previous_history
    receipt = bound_replay_history(history, row=replay.candidate, assessed_at=window.current_open)
    if receipt is None or len(history) != count:
        return None
    request, dispatched, _ = receipt
    if (history.request_id == replay.history.request_id or history.contract_identity != replay.history.contract_identity
            or request.bar_size_setting != "1 day" or request.what_to_show != "TRADES"
            or type(request.use_rth) is not int or request.use_rth != 1
            or type(request.format_date) is not int or request.format_date != 1
            or request.timestamp_semantics != "SIM_SESSION_CLOSE" or request.chart_options_empty is not True
            or dispatched < window.previous_close):
        return None
    expected_close = window.previous_close
    for i, bar in enumerate(reversed(history.bars)):
        if bar.timestamp != expected_close or not positive_number(bar.volume):
            return None
        if i + 1 < count:
            session = covered_regular_session_window(expected_close - timedelta(minutes=1))
            if session is None or session.current_close != expected_close or session.previous_close >= expected_close:
                return None
            expected_close = session.previous_close
    low = min(bar.low for bar in history)
    high = max(bar.high for bar in history)
    if count == 20:
        # The most recent occurrence must be at least four trading sessions old.
        recent = history.bars[-3:]
        if side == "LONG" and any(bar.low == low for bar in recent):
            return None
        if side == "SHORT" and any(bar.high == high for bar in recent):
            return None
    return low, high


def detect_session(method, side, bars, bounds, replay, assessed_at):
    if method not in SESSION_METHODS or side not in ("LONG", "SHORT") or len(bars) != len(bounds) or len(bars) < 3:
        return None
    window = covered_regular_session_window(assessed_at)
    if (window is None or bars[0].timestamp != window.current_open
            or any(b.timestamp != window.current_open + timedelta(minutes=i) or not positive_number(b.volume)
                   for i, b in enumerate(bars)) or bars[-1].timestamp + timedelta(minutes=1) > assessed_at):
        return None
    if method in ("PREVIOUS_SESSION_EXTREME_REENTRY", "AGED_TWENTY_SESSION_EXTREME_REENTRY"):
        count = 20 if method == "AGED_TWENTY_SESSION_EXTREME_REENTRY" else 1
        rails = _prior_range(replay, window, count, side)
        if rails is None:
            return None
        low, high = rails
    else:
        length = 5 if method == "OPENING_FIVE_MINUTE_FAILED_EXTENSION" else 60
        if len(bars) < length + 2:
            return None
        opening = bars[:length]
        low, high = min(b.low for b in opening), max(b.high for b in opening)
    if not (positive_number(low) and positive_number(high) and low < high):
        return None
    bottom, top = bounds[-1]
    if not (positive_number(bottom) and positive_number(top) and bottom < top):
        return None
    probe, recovery = bars[-2:]
    if method == "AGED_TWENTY_SESSION_EXTREME_REENTRY":
        if (side == "LONG" and min(b.low for b in bars[:-2]) < low
                or side == "SHORT" and max(b.high for b in bars[:-2]) > high):
            return None
    midpoint = (low + high) / 2
    # Require the local range and the predeclared session edge to agree.
    tolerance = 0.1 * min(high - low, top - bottom)
    last_inside = bars[-3].close
    if not low <= last_inside <= high:
        return None
    # The recovery must leave the nearer midpoint untraded until entry.
    local_midpoint = (bottom + top) / 2
    if side == "LONG":
        target = min(midpoint, local_midpoint)
        if (abs(bottom - low) <= tolerance and probe.close < low
                and recovery.low >= probe.low and low < recovery.close < midpoint
                and recovery.close > recovery.open and recovery.high < target):
            return low, probe.low, target
    else:
        target = max(midpoint, local_midpoint)
        if (abs(top - high) <= tolerance and probe.close > high
                and recovery.high <= probe.high and midpoint < recovery.close < high
                and recovery.close < recovery.open and recovery.low > target):
            return high, probe.high, target
    return None
