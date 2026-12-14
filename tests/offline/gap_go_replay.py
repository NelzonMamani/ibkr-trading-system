"""Synthetic PMH_BREAK experiment only. No strategy, order or intent interface."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal as D

from src.setup_engine.setup_families.ross_families import GapGoPattern
from zoneinfo import ZoneInfo

from src.market_data.session_pct_change import resolve_market_session_context

NY = ZoneInfo("America/New_York")
STEP = timedelta(seconds=10)


@dataclass(frozen=True)
class Bar:
    start: datetime
    security: int
    source: str
    open: D
    high: D
    low: D
    close: D
    duration: timedelta = STEP


@dataclass(frozen=True)
class Grid:
    security: int
    start: datetime
    end: datetime
    increment: D
    source: str


@dataclass(frozen=True)
class Observation:
    outcome: str
    pmh: D
    stop: D
    cross_end: datetime | None = None


def price(value):
    return (type(value) is D and value.is_finite() and value > 0
            and -12 <= value.as_tuple().exponent <= 9 and value.adjusted() <= 9)


def replay(bars: tuple[Bar, ...], grids: tuple[Grid, ...], *, security: int,
           source: str, as_of: datetime) -> Observation:
    """One complete synthetic tape per selected security. Starts are inclusive.

    Fixture grids are constant over all prices. No inference from quote precision.
    Invalid evidence raises ValueError. Terminal events cannot rearm on recross.
    """
    if (type(security) is not int or security <= 0 or not isinstance(source, str)
            or not source.strip() or not isinstance(as_of, datetime) or as_of.utcoffset() is None):
        raise ValueError("identity or clock")
    now = as_of.astimezone(NY)
    opening = now.replace(hour=9, minute=30, second=0, microsecond=0)
    start = opening.replace(hour=4, minute=0)
    if now < opening + STEP or resolve_market_session_context(now).phase != "RTH_OPEN":
        raise ValueError("outside opening phase")
    if not isinstance(bars, tuple) or not bars or type(bars[0]) is not Bar:
        raise ValueError("missing tape")
    # Minute history can establish the fixed level, never the previous 10s close.
    minute = timedelta(minutes=1)
    cadence = bars[0].duration
    if cadence not in (minute, STEP):
        raise ValueError("unsupported PRE cadence")
    count = (opening - start) // cadence
    overlap = 6 if cadence == minute else 0
    boundary = count + overlap
    if len(bars) != boundary + (now - opening) // STEP:
        raise ValueError("incomplete or future tape")
    for i, b in enumerate(bars):
        expected = start + i * cadence if i < count else opening + (i-boundary) * STEP
        if (type(b) is not Bar or type(b.security) is not int or b.security != security
                or b.source != source or b.duration != (cadence if i < count else STEP)
                or b.start != expected):
            raise ValueError("bar provenance or cadence")
        if not (all(map(price, (b.open, b.high, b.low, b.close)))
                and b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high):
            raise ValueError("invalid OHLC")
    if overlap:
        last = bars[count-1]
        witnesses = bars[count:boundary]
        if (last.open, last.high, last.low, last.close) != (
                witnesses[0].open, max(b.high for b in witnesses),
                min(b.low for b in witnesses), witnesses[-1].close):
            raise ValueError("conflicting final PRE minute")
    pmh = max(b.high for b in bars[:count])
    if not isinstance(grids, tuple) or len(grids) != 1 or type(grids[0]) is not Grid:
        raise ValueError("missing or ambiguous tick evidence")
    grid = grids[0]
    if (type(grid.security) is not int or grid.security != security
            or not isinstance(grid.source, str) or not grid.source.strip()
            or not isinstance(grid.start, datetime) or not isinstance(grid.end, datetime)
            or grid.start.utcoffset() is None or grid.end.utcoffset() is None
            or not grid.start <= opening < now < grid.end or not price(grid.increment)):
        raise ValueError("invalid tick evidence")
    outcome, stop, cross = GapGoPattern._offline_pmh_measurement(
        pmh, grid.increment, bars[boundary-1].close, bars[boundary:])
    return Observation(outcome, pmh, stop, cross)
