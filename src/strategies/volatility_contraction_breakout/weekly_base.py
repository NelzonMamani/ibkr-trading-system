"""Completed-week levels for equity swing setups observed in synthetic replay."""
from itertools import groupby

from src.strategies.common.intraday_replay import covered_replay_close_sessions


WEEKLY_VARIANTS = {"WEEKLY_FLAT_BASE", "THREE_WEEKS_TIGHT"}


def weekly_levels(history, current_open, variant):
    # A preceding calendar week brackets the first measured week. The current
    # week's bars, if present, must still respect the frozen levels.
    key = lambda bar: bar.timestamp.date().isocalendar()[:2]
    weeks = [list(group) for _, group in groupby(history, key)]
    current_week = current_open.date().isocalendar()[:2]
    incomplete = weeks.pop() if weeks and key(weeks[-1][0]) == current_week else []
    count = 5 if variant == "WEEKLY_FLAT_BASE" else 3
    if len(weeks) < count + 2:
        return None
    prior, base = weeks[-count-1], weeks[-count:]
    proof = [weeks[-count-2][-1], *prior, *(bar for week in base for bar in week), *incomplete]
    if not covered_replay_close_sessions(tuple(bar.timestamp for bar in proof)):
        return None
    if any(bar.volume <= 0 for bar in proof):
        return None
    ceiling = max(bar.high for week in base for bar in week)
    floor = min(bar.low for week in base for bar in week)
    if prior[-1].close <= prior[0].open or any(bar.high > ceiling or bar.low <= floor for bar in incomplete):
        return None
    if variant == "WEEKLY_FLAT_BASE":
        if floor < 0.85 * ceiling or ceiling <= floor:
            return None
    elif variant == "THREE_WEEKS_TIGHT":
        closes = [prior[-1].close, *(week[-1].close for week in base)]
        if any(abs(close / prev - 1) > 0.015 for prev, close in zip(closes, closes[1:])):
            return None
    else:
        return None
    return ceiling, floor, base[-1][-1].timestamp
