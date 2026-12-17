"""Market regime observations on synchronized total returns in a declared US equity universe.

Thresholds are project hypotheses. Risk-on and risk-off denote permissions for
risk budgets, not expected returns or instructions to buy the index.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from itertools import combinations
from math import exp, log1p, sqrt
from statistics import correlation, fmean, median, pstdev, StatisticsError
from zoneinfo import ZoneInfo


METHODS = frozenset({"SMA_TREND", "ABSOLUTE_MOMENTUM", "VOLATILITY_LEVEL",
                     "VOLATILITY_ACCELERATION", "DOWNSIDE_VOLATILITY", "DRAWDOWN_RECOVERY",
                     "BREADTH_PARTICIPATION", "CORRELATION_CONTAGION", "DISPERSION_BREADTH",
                     "TREND_EFFICIENCY", "VIX_TERM_STRUCTURE", "IMPLIED_REALIZED_SPREAD", "QUOTED_LIQUIDITY_STRESS"})
VOLATILITY_METHODS = frozenset({"VOLATILITY_LEVEL", "VOLATILITY_ACCELERATION", "DOWNSIDE_VOLATILITY", "VIX_TERM_STRUCTURE", "IMPLIED_REALIZED_SPREAD"})
_PEER_METHODS = frozenset({"BREADTH_PARTICIPATION", "CORRELATION_CONTAGION", "DISPERSION_BREADTH", "QUOTED_LIQUIDITY_STRESS"})
_NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class MarketDay:
    at: datetime
    known_at: datetime
    benchmark_return: float
    # Stable contract ID and total return over identical close-to-close interval.
    peer_returns: tuple = ()


@dataclass(frozen=True)
class VolIndexClose:
    symbol: str
    underlying: str
    at: datetime
    known_at: datetime
    points: float
    source: str


@dataclass(frozen=True)
class ClosingDepth:
    con_id: int
    at: datetime
    known_at: datetime
    bid: float
    ask: float
    bid_shares: int
    ask_shares: int
    source: str


@dataclass(frozen=True)
class MarketPanel:
    benchmark_id: int
    constituents: frozenset
    membership_known_at: datetime
    source: str
    scheduled_closes: tuple
    schedule_known_at: datetime
    days: tuple
    benchmark_symbol: str = ""
    vol_quotes: tuple = ()
    liquidity: tuple = ()


def _aware(d):
    return isinstance(d, datetime) and d.utcoffset() is not None


def _valid_return(v):
    return type(v) in (float, int) and -1 < v <= 10


def _validated(panel, as_of, needs_peers):
    if (not isinstance(panel, MarketPanel) or not _aware(as_of)
            or not isinstance(panel.days, tuple) or not panel.days
            or not isinstance(panel.scheduled_closes, tuple)
            or not _aware(panel.schedule_known_at) or not _aware(panel.membership_known_at)
            or type(panel.source) is not str or not panel.source.strip()
            or type(panel.benchmark_id) is not int or panel.benchmark_id <= 0):
        return None
    if needs_peers and (not isinstance(panel.constituents, frozenset) or len(panel.constituents) < 3
            or panel.benchmark_id in panel.constituents
            or any(type(c) is not int or c <= 0 for c in panel.constituents)):
        return None
    prev = None
    for stamp in panel.scheduled_closes:
        if not _aware(stamp):
            return None
        local = stamp.astimezone(_NY)
        if (local.weekday() > 4 or local.time() not in (time(13),time(16))
                or (prev is not None and not 0 < (local.date()-prev).days <= 5)):
            return None
        prev = local.date()
    expected = tuple(t for t in panel.scheduled_closes if t <= as_of)
    if (not expected or panel.schedule_known_at > expected[0]
            or needs_peers and panel.membership_known_at > expected[0]
            or as_of - expected[-1] > timedelta(days=4, hours=12)):
        return None
    days = []
    for row in panel.days:
        if not isinstance(row, MarketDay) or not _aware(row.known_at) or not _aware(row.at):
            return None
        if row.known_at > as_of:
            continue
        if row.at > row.known_at or not _valid_return(row.benchmark_return):
            return None
        if needs_peers:
            if not isinstance(row.peer_returns, tuple) or len(row.peer_returns) != len(panel.constituents):
                return None
            if any(not isinstance(p, tuple) or len(p) != 2 or type(p[0]) is not int
                   or not _valid_return(p[1]) for p in row.peer_returns):
                return None
            if {p[0] for p in row.peer_returns} != panel.constituents:
                return None
        days.append(row)
    if tuple(row.at for row in days) != expected:
        return None
    return days


def _bands(value, lower, upper):
    if value >= upper:
        return 'RISK_ON'
    if value <= lower:
        return 'RISK_OFF'
    return 'NEUTRAL'


def _participation(days):
    changes = {c: 0. for c, _ in days[0].peer_returns}
    for day in days:
        for cid, change in day.peer_returns:
            changes[cid] += log1p(change)
    return sum(v > 0 for v in changes.values()) / len(changes)


def _source(value):
    return isinstance(value, str) and bool(value.strip())


def _positive(v):
    return type(v) in (float, int) and 0 < v <= 1e15


def _vol_regime(method, panel, days, as_of):
    # VIX measures volatility on SPX; comparing it with an arbitrary stock
    # or bond series would estimate a different spread.
    if panel.benchmark_symbol != "SPX" or not isinstance(panel.vol_quotes, tuple):
        return None
    values = {}
    close = days[-1].at
    required = {"VIX", "VIX3M"} if method == "VIX_TERM_STRUCTURE" else {"VIX"}
    for row in panel.vol_quotes:
        if not isinstance(row,VolIndexClose) or not _aware(row.at) or not _aware(row.known_at):
            return None
        if row.known_at > as_of or row.at != close:
            continue
        if type(row.symbol) is not str:
            return None
        if row.symbol not in required:
            continue
        if (row.at > row.known_at or row.underlying != 'SPX' or row.symbol in values
                or not _source(row.source) or not _positive(row.points)):
            return None
        values[row.symbol] = row.points
    if values.keys() != required:
        return None
    if method == "VIX_TERM_STRUCTURE":
        return _bands(-values["VIX"]/values["VIX3M"], -1.05, -.95)
    realized = 100 * pstdev(row.benchmark_return for row in days[-20:]) * sqrt(252)
    spread = values["VIX"] - realized
    if spread <= -3:
        return "RISK_OFF"
    return "RISK_ON" if spread >= 3 and values["VIX"] <= 25 else "NEUTRAL"


def _liquidity(panel, days, as_of):
    if not isinstance(panel.liquidity, tuple) or len(days) < 21:
        return None
    dates = [d.at for d in days[-21:]]
    marks = {cid: {} for cid in panel.constituents}
    for q in panel.liquidity:
        if not isinstance(q, ClosingDepth) or not _aware(q.at) or not _aware(q.known_at):
            return None
        if q.known_at > as_of or q.at not in dates:
            continue
        if (type(q.con_id) is not int or q.con_id not in marks or q.at in marks[q.con_id]
                or q.at > q.known_at or not _source(q.source)
                or not all(_positive(v) for v in (q.bid,q.ask)) or q.ask <= q.bid
                or any(type(v) is not int or not 0 < v <= 10**15 for v in (q.bid_shares,q.ask_shares))):
            return None
        spread = 2*(q.ask-q.bid)/(q.ask+q.bid)
        depth = min(q.bid*q.bid_shares, q.ask*q.ask_shares)
        marks[q.con_id][q.at] = spread,depth
    spreads,depths = [],[]
    for values in marks.values():
        if len(values) != len(dates):
            return None
        historical = [values[t] for t in dates[:-1]]
        spread,depth = values[dates[-1]]
        spreads.append(spread/median(s for s,_ in historical))
        depths.append(depth/median(d for _,d in historical))
    s,d = median(spreads),median(depths)
    if s >= 1.5 and d <= .65:
        return "RISK_OFF"
    return "RISK_ON" if s <= 1.1 and d >= .9 else "NEUTRAL"


def classify(method, panel, *, as_of):
    if not isinstance(method,str) or method not in METHODS:
        return None
    days = _validated(panel, as_of, method in _PEER_METHODS)
    periods = {"SMA_TREND": 200, "ABSOLUTE_MOMENTUM": 63, "DRAWDOWN_RECOVERY": 252,
               "VOLATILITY_ACCELERATION": 80, "DISPERSION_BREADTH": 80}
    if not days or len(days) < periods.get(method,20):
        return None
    if method in {"VIX_TERM_STRUCTURE", "IMPLIED_REALIZED_SPREAD"}:
        return _vol_regime(method,panel,days,as_of)
    if method == "QUOTED_LIQUIDITY_STRESS":
        return _liquidity(panel,days,as_of)
    returns = [row.benchmark_return for row in days]
    recent = returns[-20:]
    if method == 'ABSOLUTE_MOMENTUM':
        return _bands(sum(log1p(r) for r in returns[-63:]), log1p(-.02), log1p(.02))
    if method == 'SMA_TREND':
        # Relative close levels avoid overflow from long daily return products.
        levels = [0.]
        for r in returns[-199:]:
            levels.append(levels[-1] + log1p(r))
        scale = max(levels)
        ratio = exp(levels[-1]-scale) / fmean(exp(x-scale) for x in levels)
        return _bands(ratio, .99, 1.01)
    if method == 'DRAWDOWN_RECOVERY':
        # Enter stress at -15%, retain until within 5% of the observed high.
        peak = level = 0.
        state = 'NEUTRAL'
        for r in returns[-252:]:
            level += log1p(r)
            peak = max(peak, level)
            drawdown = level - peak
            if drawdown <= log1p(-.15):
                state = 'RISK_OFF'
            elif drawdown >= log1p(-.05):
                state = 'RISK_ON'
        return state
    if method == 'VOLATILITY_LEVEL':
        return _bands(-pstdev(recent)*sqrt(252), -.25, -.15)
    if method == 'DOWNSIDE_VOLATILITY':
        downside = sqrt(252*fmean(min(r,0.)**2 for r in recent))
        return _bands(-downside, -.18, -.10)
    if method == 'VOLATILITY_ACCELERATION':
        background = pstdev(returns[-80:-20])
        if background <= 0:
            return None
        return _bands(-pstdev(recent)/background, -1.5, -.8)
    if method == 'TREND_EFFICIENCY':
        moves = [log1p(r) for r in recent]
        path = sum(abs(v) for v in moves)
        return _bands(sum(moves)/path, -.45, .45) if path else 'NEUTRAL'
    if method == 'BREADTH_PARTICIPATION':
        return _bands(_participation(days[-20:]), .30, .70)
    if method == 'DISPERSION_BREADTH':
        dispersion = [pstdev(v for _, v in row.peer_returns) for row in days[-80:]]
        background = fmean(dispersion[:60])
        if background <= 0:
            return None
        if fmean(dispersion[-20:]) < 1.25*background:
            return 'NEUTRAL'
        return _bands(_participation(days[-20:]), .30, .70)
    series = {cid: [dict(day.peer_returns)[cid] for day in days[-20:]] for cid in panel.constituents}
    try:
        corr = fmean(correlation(a,b) for a,b in combinations(series.values(),2))
    except StatisticsError:
        return None
    drift = sum(log1p(r) for r in recent)
    if corr >= .75 and drift < 0:
        return 'RISK_OFF'
    return 'RISK_ON' if corr < .50 and drift > 0 else 'NEUTRAL'
