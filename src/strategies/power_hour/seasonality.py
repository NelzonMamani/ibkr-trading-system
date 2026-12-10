"""Late range break on increased participation versus the same prior-session minutes."""
from datetime import timedelta
from statistics import median

from src.strategies.common.intraday_replay import (
    bound_replay_history, contiguous_regular_bars, covered_regular_session_window,
)


METHODS = {"SAME_CLOCK_VOLUME_BREAK": ("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK")}


def detect(method, side, bars, replay, assessed_at):
    n = replay.baseline_bars
    if (method not in METHODS or side not in ("LONG", "SHORT") or type(n) is not int
            or n < 5 or len(bars) < n+3):
        return None
    minute = timedelta(minutes=1)
    window = covered_regular_session_window(assessed_at)
    if window is None:
        return None
    prior = covered_regular_session_window(window.previous_close-minute)
    if (prior is None or prior.current_close != window.previous_close
            or prior.current_close-prior.current_open != window.current_close-window.current_open):
        return None
    h = replay.previous_history
    stamp = bound_replay_history(h, row=replay.candidate, assessed_at=window.current_open)
    if stamp is None:
        return None
    spec, _, completed = stamp
    if (h.request_id == replay.history.request_id or h.contract_identity != replay.history.contract_identity
            or spec.bar_size_setting != "1 min" or spec.what_to_show != "TRADES"
            or type(spec.use_rth) is not int or spec.use_rth != 1
            or type(spec.format_date) is not int or spec.format_date != 2 or spec.timestamp_semantics != "UTC_BAR_START"
            or spec.duration_str != "1 D" or spec.chart_options_empty is not True or completed < prior.current_close):
        return None
    before = contiguous_regular_bars(h, prior.current_open)
    if len(before) != len(h) or len(before) != (prior.current_close-prior.current_open)//minute:
        return None
    i = (bars[-1].timestamp-window.current_open)//minute
    if not 2 <= i < len(before):
        return None
    peers = before[i-2:i+1]
    surge = bars[-3:]
    if (any(b.volume <= 0 for b in peers) or sum(b.volume for b in surge) < 1.5*sum(b.volume for b in peers)
            or sum(b.volume > p.volume for b,p in zip(surge,peers)) < 2):
        return None
    base = bars[-n-1:-1]
    current = bars[-1]
    long = side == "LONG"
    lo, hi = min(b.low for b in base), max(b.high for b in base)
    trigger = hi if long else lo
    stop = current.low if long else current.high
    target = trigger+(hi-lo) if long else trigger-(hi-lo)
    if (current.volume < 1.25*median(b.volume for b in base) or
            not (current.open <= trigger < current.close and current.high < target if long
                 else current.open >= trigger > current.close and current.low > target)):
        return None
    return trigger, stop, target
