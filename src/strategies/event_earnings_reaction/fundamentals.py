"""Research signals from the first observed earnings release and pre-event comparators.

Reported/expected values must share units, fiscal period, currency and basis.
Each optional comparator is bound to the same instrument/event envelope by its
producer. Percent cutoffs are simulation policy, not fitted return forecasts.
"""
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from statistics import median, stdev


@dataclass(frozen=True)
class Comparison:
    metric: str
    period_end: date
    actual: float
    expected: float
    expected_at: datetime
    basis: str
    expected_basis: str
    source: str
    expectation_source: str
    unit: str


@dataclass(frozen=True)
class EarningsFacts:
    symbol: str
    con_id: int
    event_id: str
    released_at: datetime
    observed_at: datetime
    period_end: date
    metrics: tuple
    # Analyst EPS predictions: distinct contributor ID, prediction and timestamp.
    eps_panel: tuple = ()


METHODS = frozenset({
    "CONSENSUS_EPS_SURPRISE", "LOSS_NARROWING", "PROFIT_TURNAROUND", "REVENUE_SURPRISE",
    "EPS_REVENUE_CONFIRMATION", "ANALYST_DISPERSION_SURPRISE", "OPERATING_MARGIN_SURPRISE",
    "CASH_FLOW_CONFIRMATION", "GAAP_ADJUSTED_CONFIRMATION", "GUIDANCE_VS_CONSENSUS",
    "GUIDANCE_REVISION", "BEAT_AND_RAISE", "GUIDANCE_DIVERGENCE",
})
_UNITS = {"EPS":"USD_PER_SHARE", "GAAP_EPS":"USD_PER_SHARE", "ADJUSTED_EPS":"USD_PER_SHARE",
          "REVENUE":"USD", "OPERATING_MARGIN":"FRACTION", "OPERATING_CASH_FLOW":"USD",
          "FORWARD_EPS":"USD_PER_SHARE", "PRIOR_GUIDANCE_EPS":"USD_PER_SHARE"}


def _aware(d):
    return isinstance(d,datetime) and d.utcoffset() is not None


def _number(n):
    return type(n) in (float,int) and abs(n) <= 1e20 and isfinite(n)


def _signed(delta, threshold):
    if delta >= threshold:
        return 1
    if delta <= -threshold:
        return -1
    return 0


def _move(row):
    if row is None:
        return 0
    if row.metric == "OPERATING_MARGIN":
        return _signed(row.actual-row.expected,.01)
    if row.metric in ("REVENUE","OPERATING_CASH_FLOW"):
        if row.expected <= 0 or row.metric=="REVENUE" and row.actual <= 0:
            return 0
        floor = .02 if row.metric=="REVENUE" else .05
        return _signed(row.actual-row.expected,floor*row.expected)
    # A two-cent minimum keeps a tiny or zero consensus from magnifying noise.
    return _signed(row.actual-row.expected,max(.02,abs(row.expected)*.05))


def _panel_surprise(rows, eps, event):
    if not eps or not isinstance(rows,tuple) or len(rows)<3:
        return 0
    estimates=[]
    seen=set()
    for item in rows:
        if not isinstance(item,tuple) or len(item)!=3:
            return 0
        analyst, value, stamp=item
        if (type(analyst) is not str or not analyst.strip() or analyst in seen or not _number(value)
                or not _aware(stamp) or not stamp <= eps.expected_at < event.released_at):
            return 0
        seen.add(analyst)
        estimates.append(value)
    central=median(estimates)
    if abs(central-eps.expected)>1e-8:
        return 0
    return _signed(eps.actual-central,max(.02,2*stdev(estimates)))


def _rows(event, as_of):
    output={}
    if (type(event.period_end) is not date or not _aware(event.observed_at)
            or not _aware(event.released_at) or not event.released_at <= event.observed_at <= as_of
            or event.period_end >= event.released_at.date() or not isinstance(event.metrics,tuple)):
        return {}
    for row in event.metrics:
        if (not isinstance(row,Comparison) or type(row.metric) is not str or row.metric not in _UNITS
                or row.metric in output or row.unit!=_UNITS[row.metric] or type(row.period_end) is not date
                or not all(type(v) is str and v.strip() for v in (row.basis,row.source,row.expectation_source))
                or row.basis!=row.expected_basis or not _number(row.actual) or not _number(row.expected)
                or not _aware(row.expected_at) or row.expected_at>=event.released_at):
            return {}
        if row.metric in ("FORWARD_EPS","PRIOR_GUIDANCE_EPS"):
            if row.period_end <= event.period_end or row.period_end < event.released_at.date():
                return {}
        elif row.period_end != event.period_end:
            return {}
        if row.metric=="GAAP_EPS" and row.basis!="GAAP" or row.metric=="ADJUSTED_EPS" and row.basis!="ADJUSTED":
            return {}
        output[row.metric]=row
    headline=output.get("EPS")
    if headline:
        matching=output.get({"GAAP":"GAAP_EPS","ADJUSTED":"ADJUSTED_EPS"}.get(headline.basis))
        if matching and matching.actual != headline.actual:
            return {}
    forecast, prior = output.get("FORWARD_EPS"), output.get("PRIOR_GUIDANCE_EPS")
    if (forecast and prior and (forecast.period_end,forecast.basis)==(prior.period_end,prior.basis)
            and forecast.actual != prior.actual):
        return {}
    return output


def fundamental_direction(method, facts, *, symbol, con_id,event_id,as_of):
    if (method not in METHODS or not isinstance(facts,EarningsFacts) or not _aware(as_of)
            or type(con_id) is not int or con_id<=0 or type(facts.con_id) is not int
            or not all(type(v) is str and v.strip() for v in (symbol,event_id))
            or (facts.symbol,facts.con_id,facts.event_id)!=(symbol,con_id,event_id)):
        return None
    rows=_rows(facts,as_of)
    eps=rows.get("EPS")
    score=_move(eps)
    if method=="CONSENSUS_EPS_SURPRISE":
        side=score
    elif method=="PROFIT_TURNAROUND":
        side=score if eps and eps.actual*eps.expected < 0 else 0
    elif method=="LOSS_NARROWING":
        side=score if eps and max(eps.actual,eps.expected)<0 else 0
    elif method=="ANALYST_DISPERSION_SURPRISE":
        side=_panel_surprise(facts.eps_panel,eps,facts)
    elif method in ("REVENUE_SURPRISE","OPERATING_MARGIN_SURPRISE","GUIDANCE_VS_CONSENSUS","GUIDANCE_REVISION"):
        key={"REVENUE_SURPRISE":"REVENUE","OPERATING_MARGIN_SURPRISE":"OPERATING_MARGIN",
             "GUIDANCE_VS_CONSENSUS":"FORWARD_EPS","GUIDANCE_REVISION":"PRIOR_GUIDANCE_EPS"}[method]
        side=_move(rows.get(key))
    elif method=="GAAP_ADJUSTED_CONFIRMATION":
        side=_move(rows.get("GAAP_EPS"))
        if side!=_move(rows.get("ADJUSTED_EPS")):
            side=0
    else:
        key={"EPS_REVENUE_CONFIRMATION":"REVENUE","CASH_FLOW_CONFIRMATION":"OPERATING_CASH_FLOW",
             "BEAT_AND_RAISE":"PRIOR_GUIDANCE_EPS","GUIDANCE_DIVERGENCE":"FORWARD_EPS"}[method]
        other=_move(rows.get(key))
        if method=="GUIDANCE_DIVERGENCE":
            side=other if other==-score else 0  # Direction follows the forward outlook.
        else:
            side=score if score==other else 0
    return {1:"LONG",-1:"SHORT"}.get(side)
