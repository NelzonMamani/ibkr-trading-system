"""Activate a registered seasonal hypothesis using causal evidence in SIM."""
from dataclasses import dataclass
from datetime import datetime, time
from statistics import fmean

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import positive_number
from .calendar_windows import CalendarRule, CalendarSchedule, calendar_matches
from .conditioned_calendar import january_prior_losers
from .edge import SeasonalStudy, match_trade_window, qualify_edge
from .event_calendar import event_windows
from .intraday_clock import NY, ClockPrice, clock_setup
from .monthly_cross_section import monthly_seasonal_ranks
from .seasonal_replay import _known_quote


@dataclass(frozen=True)
class CalendarSelection:
    rule: CalendarRule
    schedule: CalendarSchedule
    open_at: datetime
    close_at: datetime


@dataclass(frozen=True)
class EventSelection:
    variant: str
    event_id: str
    events: tuple
    sessions: tuple
    releases: tuple = ()


@dataclass(frozen=True)
class ClockSelection:
    kind: str
    sessions: tuple
    marks: tuple
    slot: int = 0
    closures: tuple = ()


@dataclass(frozen=True)
class MonthlyRankSelection:
    calendar: CalendarSelection
    returns: tuple
    members: tuple
    benchmark_id: int
    membership_known_at: datetime
    years: int = 5


@dataclass(frozen=True)
class JanuaryReboundSelection:
    calendar: CalendarSelection
    receipts: tuple
    members: frozenset
    membership_known_at: datetime


@dataclass(frozen=True)
class PriceConfirmation:
    marks: tuple[ClockPrice, ...]
    benchmark: tuple[ClockPrice, ...] = ()
    benchmark_id: int | None = None
    family: str = 'SF_TIME_BASED_SEASONALITY'


@dataclass(frozen=True)
class SeasonalCandidate:
    symbol: str
    con_id: int
    selection: object
    study: SeasonalStudy
    confirmation: PriceConfirmation


def _window(selection, con_id, now):
    if isinstance(selection, JanuaryReboundSelection):
        s = selection.calendar
        if s.rule.name != 'JANUARY_FIRST_FIVE':
            return None
        window = _window(s, con_id, now)
        if window and con_id in january_prior_losers(now.astimezone(NY).date(), s.schedule,
                as_of=now, universe=selection.members, membership_known_at=selection.membership_known_at,
                receipts=selection.receipts):
            return 'JANUARY_PRIOR_LOSER_REBOUND', *window[1:]
    elif isinstance(selection, MonthlyRankSelection):
        s = selection.calendar
        if s.rule.name != 'MONTH_OF_YEAR':
            return None
        current = now.astimezone(NY)
        ranks = monthly_seasonal_ranks(selection.returns, selection.members, benchmark_id=selection.benchmark_id,
                                      target_year=current.year, target_month=current.month, as_of=now,
                                      membership_known_at=selection.membership_known_at, years=selection.years)
        window = _window(s, con_id, now)
        if window and ranks[0][0] == con_id and ranks[0][1] > 0 and ranks[0][1] > ranks[1][1]:
            return f'SAME_MONTH_CROSS_SECTION:{current.month}:{selection.years}:{selection.benchmark_id}', *window[1:]
    elif isinstance(selection, CalendarSelection):
        start, end = selection.open_at, selection.close_at
        if (start.utcoffset() is None or end.utcoffset() is None or start != now
                or start.astimezone(NY).time() != time(9,30)
                or end.astimezone(NY).date() != start.astimezone(NY).date()
                or end.astimezone(NY).time() not in (time(13), time(16))):
            return None
        if calendar_matches(selection.rule, start.astimezone(NY).date(), selection.schedule, as_of=now):
            return f'{selection.rule.name}:{selection.rule.value}', start, end
    elif isinstance(selection, ClockSelection):
        match = clock_setup(selection.kind, con_id, selection.sessions, selection.marks, as_of=now, slot=selection.slot, closures=selection.closures)
        if match:
            return f'{selection.kind}:{selection.slot}', match.start, match.end
    elif isinstance(selection, EventSelection):
        kwargs = {'releases': selection.releases} if selection.releases else {}
        for match in event_windows(selection.events, selection.sessions, as_of=now, con_id=con_id, **kwargs):
            if match.event_id == selection.event_id and match.variant == selection.variant and match.start == now:
                return match.variant, match.start, match.end
    return None


def _prices(marks, con_id, now):
    if (type(con_id) is not int or con_id <= 0 or len(marks) < 3 or
            any(not isinstance(m, ClockPrice) or type(m.con_id) is not int or m.con_id != con_id
                or not positive_number(m.price) or not m.at <= m.known_at <= now or m.at >= now for m in marks)
            or any(a.at >= b.at for a, b in zip(marks, marks[1:]))):
        return ()
    return tuple(m.price for m in marks)


def seasonal_signal(row, quote, now):
    if not _known_quote(quote, now, row.symbol, row.con_id):
        return None
    window = _window(row.selection, row.con_id, now)
    if not window:
        return None
    name, start, end = window
    confirm = row.confirmation
    family = confirm.family
    key = f'{family}/{name}'
    edge = qualify_edge(row.study, as_of=now, con_id=row.con_id, variant=key)
    rule = row.selection.rule if isinstance(row.selection, CalendarSelection) else None
    if not edge.qualified or not match_trade_window(row.study, start=start, end=end, calendar_rule=rule):
        return None
    prices = _prices(confirm.marks, row.con_id, now)
    spread_bps = (quote.ask-quote.bid)/quote.bid*10000
    if not prices or spread_bps > row.study.round_trip_cost_bps:
        return None
    stop = min(prices[-3:])
    trigger = 'XL_MEASURED_MOVE'
    if family == 'SF_DAILY_TREND_PULLBACK':
        if len(prices) < 21 or len({m.at.astimezone(NY).date() for m in confirm.marks}) != len(prices):
            return None
        ema = fmean(prices[:20])
        for price in prices[20:-1]:
            ema += 2/21 * (price-ema)
        if not (prices[-1] <= ema and quote.bid > ema and stop < quote.bid):
            return None
        trigger = 'XL_EMA_RECLAIM'
    elif family in ('SF_TIME_BASED_SEASONALITY', 'SF_MACRO_REGIME_SHIFT'):
        if quote.bid <= max(prices[-3:]):
            return None
        if family == 'SF_MACRO_REGIME_SHIFT':
            bench = _prices(confirm.benchmark, confirm.benchmark_id, now)
            if (confirm.benchmark_id == row.con_id or len(bench) < 22
                    or not bench[-2] <= fmean(bench[-22:-2]) or bench[-1] <= fmean(bench[-21:-1])):
                return None
    else:
        return None
    return TradeIntent(symbol=row.symbol, direction='LONG', strategy_name='TimeBasedSeasonalityStrategy',
                       confidence=0.5, rationale=f'{key} matched at {start.isoformat()}',
                       trader_type='QUANT', synthetic=True, setup_family_id=family, trigger_id=trigger,
                       pattern_name=name, decision_id=f'P17/{row.con_id}/{start.isoformat()}/{key}',
                       stop_loss_price=stop, take_profit_price=quote.ask+2*(quote.ask-stop),
                       invalidation_level=stop, setup_metadata={'con_id':row.con_id, 'window_start':start.isoformat(),
                       'window_end':end.isoformat(), 'decision_at':now.isoformat(), 'hypothesis':key,
                       'adjusted_p':edge.adjusted_p})
