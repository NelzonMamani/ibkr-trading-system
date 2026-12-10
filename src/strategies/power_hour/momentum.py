"""Measure dated closing-hour momentum before admitting a directional price break."""

from dataclasses import replace
from datetime import timedelta
from statistics import median

from src.strategies.common.intraday_replay import (
    bound_replay_history, covered_regular_session_window,
)
from src.strategies.range_bound_fade.session_level_fades import _prior_range


METHODS = {name: ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK") for name in (
    "SPY_FIRST_HALF_HOUR_TO_CLOSE", "OPENING_MOMENTUM_CARRY",
    "PENULTIMATE_HALF_HOUR_CARRY", "SPY_RELATIVE_LEADERSHIP",
    "MARKET_ALIGNED_LATE_DRIVE", "RISING_PARTICIPATION_DRIVE",
)}
SPY_CON_ID = 756733
_MINUTE = timedelta(minutes=1)


def _benchmark(bars, replay, now):
    history = replay.benchmark_history
    if history is None or replay.candidate.symbol == "SPY" or replay.candidate.con_id == SPY_CON_ID:
        return None
    row = replace(replay.candidate, symbol="SPY", con_id=SPY_CON_ID)
    receipt = bound_replay_history(history, row=row, assessed_at=now)
    if receipt is None or history.request_id == replay.history.request_id:
        return None
    request, _, completed = receipt
    if (request.bar_size_setting != "1 min" or request.what_to_show != "TRADES"
            or request.timestamp_semantics != "UTC_BAR_START" or type(request.use_rth) is not int
            or request.use_rth != 1 or type(request.format_date) is not int or request.format_date != 2
            or request.chart_options_empty is not True or request.duration_str != "1 D"
            or len(history) != len(bars) or bars[-1].timestamp + _MINUTE > completed
            or any(left.timestamp != right.timestamp or left.volume <= 0
                   for left, right in zip(history, bars))):
        return None
    return history


def detect(method, side, bars, replay, assessed_at):
    count = replay.baseline_bars
    if method not in METHODS or side not in ("LONG", "SHORT") or type(count) is not int or count < 4:
        return None
    window = covered_regular_session_window(assessed_at)
    if window is None or len(bars) < max(62, count + 1):
        return None
    last = bars[-1]
    if (bars[0].timestamp != window.current_open or not window.current_close - 60*_MINUTE <= last.timestamp
            or not last.timestamp + _MINUTE <= assessed_at < window.current_close):
        return None
    sign = 1 if side == "LONG" else -1
    formation = bars[-count-1:-1]
    if method in {"SPY_FIRST_HALF_HOUR_TO_CLOSE", "PENULTIMATE_HALF_HOUR_CARRY"}:
        if last.timestamp < window.current_close - 30*_MINUTE:
            return None
    if method == "SPY_FIRST_HALF_HOUR_TO_CLOSE":
        if ((replay.symbol, replay.candidate.con_id) != ("SPY", SPY_CON_ID)
                or _prior_range(replay, window, 1, side) is None):
            return None
        signal = bars[29].close / replay.previous_history[-1].close - 1
    elif method == "OPENING_MOMENTUM_CARRY":
        signal = bars[29].close / bars[0].open - 1
        if sign * (formation[-1].close - bars[29].close) <= 0:
            return None
    elif method == "PENULTIMATE_HALF_HOUR_CARRY":
        first = (window.current_close - 60*_MINUTE - window.current_open) // _MINUTE
        signal = bars[first+29].close / bars[first-1].close - 1
    elif method in {"SPY_RELATIVE_LEADERSHIP", "MARKET_ALIGNED_LATE_DRIVE"}:
        benchmark = _benchmark(bars, replay, assessed_at)
        if benchmark is None:
            return None
        stock = bars[-2].close / bars[-32].close - 1
        market = benchmark[-2].close / benchmark[-32].close - 1
        if sign*stock < .001:
            return None
        signal = stock - market if method == "SPY_RELATIVE_LEADERSHIP" else market
    else:
        # Distinguish sustained participation from one large final print.
        prior = bars[-31:-11]
        recent = bars[-11:-1]
        if (median(b.volume for b in recent) < 1.5 * median(b.volume for b in prior)
                or sum(sign*(b.close-b.open) > 0 for b in recent) < 7):
            return None
        signal = recent[-1].close / recent[0].open - 1
    if sign*signal < .001:
        return None
    high, low = max(b.high for b in formation), min(b.low for b in formation)
    trigger = high if sign == 1 else low
    stop = min(b.low for b in formation[-2:]) if sign == 1 else max(b.high for b in formation[-2:])
    target = trigger + sign*(high-low)
    extreme = last.high if sign == 1 else last.low
    if (sign*(last.close-trigger) <= 0 or sign*(last.close-last.open) <= 0
            or sign*(target-extreme) <= 0 or last.volume < 1.25*median(b.volume for b in formation)):
        return None
    return trigger, stop, target
