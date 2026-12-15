"""Synthetic PMH_BREAK experiment only. No strategy, order or intent interface."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Context, Decimal as D, localcontext
from zoneinfo import ZoneInfo

from src.adapters.brokers.ibkr.ibkr_client import NativePriceRule

from src.setup_engine.setup_families.ross_families import GapGoPattern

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
    increment: D | None
    source: str
    rule: NativePriceRule | None = None


@dataclass(frozen=True)
class Observation:
    outcome: str
    pmh: D
    stop: D
    cross_end: datetime | None = None
    confirmation_close: D | None = None
    subsequent_bars: int = 0
    adverse_move: D | None = None


def price(value):
    return (type(value) is D and value.is_finite() and value > 0
            and -12 <= value.as_tuple().exponent <= 9 and value.adjusted() <= 9)


def _tick_lookup(grid, contract_key, route, opening):
    """Check fixture consistency only. No live ownership or broker authentication."""
    rule = grid.rule
    if rule is None:
        if contract_key is not None or route is not None or not price(grid.increment):
            raise ValueError("missing tick evidence")
        return grid.increment
    if (grid.increment is not None or type(rule) is not NativePriceRule
            or rule.status != "COMPLETE" or rule.source != "IBKR_CONTRACT_DETAILS_AND_MARKET_RULE"
            or type(contract_key) is not tuple or len(contract_key) != 7
            or type(contract_key[0]) is not int or contract_key[0] != grid.security
            or not all(type(v) is str for v in contract_key[1:])
            or not contract_key[1].strip() or contract_key[2:4] != ("STK", "USD")
            or type(rule.contract_key) is not tuple or rule.contract_key != contract_key
            or type(rule.contract_key[0]) is not int
            or type(route) is not str or not route.strip() or route != rule.route
            or type(rule.rule_id) is not int or rule.rule_id <= 0
            # price_rule_snapshot issues one-based sequences in at most 1024 slots.
            # Require structurally possible receipts, without claiming authentication.
            or type(rule.client_id) is not int or rule.client_id < 0
            or type(rule.connection_epoch) is not int or rule.connection_epoch < 0
            or type(rule.qualification_request) is not int or rule.qualification_request <= 0
            or type(rule.request_sequence) is not int or not 1 <= rule.request_sequence <= 1024
            or not isinstance(rule.completed_at, datetime) or rule.completed_at.utcoffset() is None
            or not grid.start <= rule.completed_at <= opening):
        raise ValueError("conflicting tick evidence")
    if type(rule.bands) is not tuple or not 1 <= len(rule.bands) <= 1024:
        raise ValueError("invalid tick bands")
    prior = None
    with localcontext(Context(prec=32)):
        for row in rule.bands:
            if type(row) is not tuple or len(row) != 2:
                raise ValueError("invalid tick band")
            edge, tick = row
            if (not price(tick) or type(edge) is not D or not edge.is_finite()
                    or (edge != 0 if prior is None else not price(edge) or edge <= prior)
                    or (edge and edge % tick)):
                raise ValueError("invalid tick band")
            prior = edge
    return rule.increment


def replay(bars: tuple[Bar, ...], grids: tuple[Grid, ...], *, security: int,
           source: str, as_of: datetime, contract_key: tuple | None = None,
           route: str | None = None) -> Observation:
    """One complete synthetic tape per selected security. Starts are inclusive.

    Use a constant fixture grid or a route-bound band schedule. No inference from quote precision.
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
            or not grid.start <= opening < now < grid.end):
        raise ValueError("invalid tick evidence")
    outcome, stop, cross = GapGoPattern._offline_pmh_measurement(
        pmh, _tick_lookup(grid, contract_key, route, opening), bars[boundary-1].close, bars[boundary:])
    if cross is None:
        return Observation(outcome, pmh, stop)
    # Fixed observation horizon, including bars after failure. Measure the
    # price path from the completed confirmation, never a simulated position.
    after = boundary + (cross - opening) // STEP
    confirmation = bars[after - 1].close
    tail = bars[after:]
    adverse = None
    if tail:
        with localcontext(Context(prec=32)):
            adverse = max(D(0), confirmation - min(bar.low for bar in tail))
    return Observation(outcome, pmh, stop, cross, confirmation, len(tail), adverse)


@dataclass(frozen=True)
class ReplaySample:
    security: int
    source: str
    as_of: datetime
    bars: tuple[Bar, ...]
    grids: tuple[Grid, ...]
    contract_key: tuple | None = None
    route: str | None = None


@dataclass(frozen=True)
class ReplayComparison:
    total: int
    invalid: int
    off_grid: int
    ambiguous: int
    no_cross: int
    incomplete_followup: int
    matched: tuple[Observation, ...]

    @property
    def crosses(self):
        return self.incomplete_followup + len(self.matched)

    @property
    def cross_rate(self):
        denominator = self.crosses + self.no_cross
        return self.crosses / denominator if denominator else None

    @property
    def grid_exclusion_rate(self):
        denominator = self.total - self.invalid
        return self.off_grid / denominator if denominator else None


def compare_replays(samples: tuple[ReplaySample, ...], *, followup_bars: int) -> ReplayComparison:
    """Compare one tape per security/session with a common opening cutoff.

    Use the complete tape for cross frequency. For downside and terminal
    outcomes replay only through the requested number of bars after crossing.
    Late crosses remain in the frequency denominator even without follow-up.
    """
    if type(followup_bars) is not int or followup_bars < 1:
        raise ValueError("invalid follow-up")
    seen = set()
    cutoff = None
    invalid = off_grid = ambiguous = no_cross = incomplete = 0
    matched = []
    for sample in samples:
        if (type(sample) is not ReplaySample or type(sample.security) is not int
                or sample.security <= 0 or not isinstance(sample.as_of, datetime)
                or sample.as_of.utcoffset() is None):
            raise ValueError("invalid sample identity or clock")
        local = sample.as_of.astimezone(NY)
        key = (sample.security, local.date())
        if key in seen:
            raise ValueError("duplicate security session")
        seen.add(key)
        if cutoff is not None and local.time() != cutoff:
            raise ValueError("inconsistent opening cutoff")
        cutoff = local.time()
        kwargs = dict(security=sample.security, source=sample.source,
                      contract_key=sample.contract_key, route=sample.route)
        try:
            observation = replay(sample.bars, sample.grids, as_of=local, **kwargs)
        except ValueError as exc:
            if str(exc) in ("off-grid reference or stop", "off-grid confirmation"):
                off_grid += 1
            elif str(exc) == "ambiguous cross and stop":
                ambiguous += 1
            else:
                invalid += 1
            continue
        if observation.cross_end is None:
            no_cross += 1
        elif observation.subsequent_bars < followup_bars:
            incomplete += 1
        else:
            end = observation.cross_end + followup_bars * STEP
            count = len(sample.bars) - observation.subsequent_bars + followup_bars
            matched.append(replay(sample.bars[:count], sample.grids, as_of=end, **kwargs))
    return ReplayComparison(len(seen), invalid, off_grid, ambiguous, no_cross,
                            incomplete, tuple(matched))
