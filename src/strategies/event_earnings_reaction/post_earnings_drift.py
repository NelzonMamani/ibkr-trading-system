"""Point-in-time post-announcement drift hypotheses for the next regular session.

Daily observations are comparable corporate-action-adjusted total-return indices.
An independent benchmark is required. The supplied exchange schedule must start
before the release and cover the decision session, with no omitted trading days.
Thresholds are project assumptions. BEARISH is an observation, not an order.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from math import isfinite
from statistics import median, stdev, fmean
from zoneinfo import ZoneInfo

from src.strategies.common.intraday_replay import covered_replay_close_sessions

NY = ZoneInfo("America/New_York")
METHODS = frozenset({"PEAD_ANALYST_SURPRISE", "PEAD_SEASONAL_SUE", "PEAD_EPS_REVENUE_CONFIRMATION",
                     "PEAD_ANNOUNCEMENT_ABNORMAL_RETURN", "PEAD_ANALYST_REVISION_BREADTH",
                     "PEAD_MUTED_THEN_CONFIRMED"})


@dataclass(frozen=True)
class QuarterlyEPS:
    # Sequential fiscal quarter index, e.g. fiscal year * 4 + fiscal quarter - 1
    fiscal_index: int
    eps: float
    known_at: datetime


@dataclass(frozen=True)
class AnalystRevision:
    analyst: str
    target_quarter: int
    prior: float
    prior_at: datetime
    revised: float
    revised_at: datetime


@dataclass(frozen=True)
class DriftClose:
    at: datetime
    known_at: datetime
    stock: float
    benchmark: float


@dataclass(frozen=True)
class DriftEvidence:
    con_id: int
    event_id: str
    released_at: datetime
    actual_known_at: datetime
    forecast_known_at: datetime
    fiscal_index: int
    eps: float
    forecast_eps: float
    # Nominal close on a share basis directly comparable to the EPS.
    pre_release_share_price: float
    price_known_at: datetime
    benchmark_id: int
    source: str
    closes: tuple[DriftClose, ...]
    decision_close: datetime  # Scheduled close of the current open session.
    schedule_known_at: datetime
    eps_history: tuple[QuarterlyEPS, ...] = ()
    revenue: float | None = None
    forecast_revenue: float | None = None
    revisions: tuple[AnalystRevision, ...] = ()


def _known(t):
    return isinstance(t, datetime) and t.utcoffset() is not None


def _number(x):
    return type(x) in (float,int) and isfinite(x)


def _direction(x, limit):
    return "LONG" if x >= limit else "BEARISH" if x <= -limit else None


def _seasonal(e):
    rows=e.eps_history
    if not isinstance(rows, tuple) or len(rows) != 12:
        return None
    for i,r in enumerate(rows):
        if (not isinstance(r,QuarterlyEPS) or r.fiscal_index != e.fiscal_index-12+i
                or not _number(r.eps) or not _known(r.known_at) or r.known_at >= e.released_at
                or i and r.known_at <= rows[i-1].known_at):
            return None
    # Eight prior year-over-year innovations fit the seasonal random walk with drift.
    changes=[rows[i].eps-rows[i-4].eps for i in range(4,12)]
    sigma=stdev(changes)
    if sigma <= 1e-8:
        return None
    innovation=e.eps-rows[-4].eps
    return _direction((innovation-fmean(changes))/sigma,1.)


def _revisions(e,now):
    if not isinstance(e.revisions, tuple) or len(e.revisions)<3:
        return None
    analysts=set()
    revisions=[]
    for r in e.revisions:
        if (not isinstance(r,AnalystRevision) or not isinstance(r.analyst,str) or not r.analyst.strip()
                or r.analyst in analysts or r.target_quarter != e.fiscal_index+1
                or not _number(r.prior) or not _number(r.revised)
                or not _known(r.prior_at) or not _known(r.revised_at)
                or not e.released_at-timedelta(days=90)<=r.prior_at<e.released_at<r.revised_at<=now):
            return None
        analysts.add(r.analyst)
        revisions.append(r.revised-r.prior)
    breadth=sum((r>0)-(r<0) for r in revisions)/len(revisions)
    direction=_direction(breadth,2/3)
    return direction if direction == _direction(median(revisions)/e.pre_release_share_price,.001) else None


def drift_signal(method, evidence, *, con_id, event_id, released_at, as_of):
    e=evidence
    if (method not in METHODS or not isinstance(e,DriftEvidence) or not _known(as_of)
            or not _known(released_at) or e.released_at != released_at or e.event_id != event_id
            or not isinstance(event_id,str) or not event_id.strip() or type(con_id) is not int
            or con_id<=0 or type(e.con_id) is not int or e.con_id!=con_id or type(e.benchmark_id) is not int
            or e.benchmark_id<=0 or e.benchmark_id==con_id or not isinstance(e.source,str) or not e.source.strip()
            or type(e.fiscal_index) is not int or not _known(e.actual_known_at) or not _known(e.forecast_known_at)
            or not e.forecast_known_at<released_at<=e.actual_known_at<=as_of
            or not _known(e.schedule_known_at) or e.schedule_known_at>as_of
            or not _known(e.decision_close) or e.decision_close.astimezone(NY).date()!=as_of.astimezone(NY).date()
            or not time(9,30)<=as_of.astimezone(NY).time() or as_of>=e.decision_close
            or not all(_number(v) for v in (e.eps,e.forecast_eps,e.pre_release_share_price))
            or not _known(e.price_known_at) or not e.price_known_at < released_at
            or e.pre_release_share_price<=0 or not isinstance(e.closes,tuple) or not 2 <=len(e.closes)<=61):
        return None
    for c in e.closes:
        if (not isinstance(c,DriftClose) or not _known(c.at) or not _known(c.known_at)
                or not c.at<=c.known_at<=as_of or not all(_number(v) and v>0 for v in (c.stock,c.benchmark))):
            return None
    before, initial=e.closes[:2]
    if not before.at <= e.price_known_at < released_at <= initial.at:
        return None
    times=tuple(c.at for c in e.closes)+(e.decision_close,)
    if not covered_replay_close_sessions(times):
        return None
    unexpected=(e.eps-e.forecast_eps)/e.pre_release_share_price
    surprise=_direction(unexpected,.005)
    first=(initial.stock/before.stock-1)-(initial.benchmark/before.benchmark-1)
    if method=="PEAD_ANALYST_SURPRISE":
        return surprise
    if method=="PEAD_SEASONAL_SUE":
        return _seasonal(e)
    if method=="PEAD_EPS_REVENUE_CONFIRMATION":
        if not all(_number(x) and x>0 for x in (e.revenue,e.forecast_revenue)):
            return None
        revenue=_direction(e.revenue/e.forecast_revenue-1,.02)
        return surprise if surprise==revenue else None
    if method=="PEAD_ANNOUNCEMENT_ABNORMAL_RETURN":
        return _direction(first,.02)
    if method=="PEAD_ANALYST_REVISION_BREADTH":
        return _revisions(e,as_of)
    if len(e.closes)<3 or abs(first)>.01:
        return None
    last=e.closes[-1]
    follow=(last.stock/initial.stock-1)-(last.benchmark/initial.benchmark-1)
    return surprise if surprise==_direction(follow,.015) else None


@dataclass(frozen=True)
class DriftHoldingPlan:
    """Predeclared close-to-close schedule, including the entry session's close."""
    event_id: str
    con_id: int
    method: str
    known_at: datetime
    source: str
    closes: tuple[datetime, ...]


def drift_deadline(plan,evidence,method,*,now):
    if (method not in METHODS or not isinstance(plan,DriftHoldingPlan)
            or not isinstance(evidence,DriftEvidence) or not _known(now)
            or type(plan.con_id) is not int or plan.con_id!=evidence.con_id
            or plan.event_id!=evidence.event_id or plan.method!=method
            or not isinstance(plan.source,str) or not plan.source.strip()
            or not _known(plan.known_at) or not plan.known_at < evidence.released_at
            or not isinstance(plan.closes,tuple) or not 2<=len(plan.closes)<=60
            or len(evidence.closes)-2+len(plan.closes)>60
            or any(not _known(t) for t in plan.closes)
            or plan.closes[0]!=evidence.decision_close or now>=plan.closes[0]
            or not evidence.closes):
        return None
    if not covered_replay_close_sessions((evidence.closes[-1].at,)+plan.closes):
        return None
    return plan.closes[-1]
