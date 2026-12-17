"""Research allocation from synchronized net USD sleeve returns; residual capital stays in cash."""
from dataclasses import dataclass
from datetime import date, datetime
from math import expm1, fsum, hypot, isfinite, log1p, sqrt
from statistics import fmean
from zoneinfo import ZoneInfo

METHODS = frozenset({
    "EQUAL_WEIGHT", "INVERSE_VOLATILITY", "INVERSE_DOWNSIDE_RISK",
    "EQUAL_RISK_CONTRIBUTION", "CUSTOM_RISK_BUDGET", "MINIMUM_VARIANCE",
    "VOLATILITY_TARGET", "NET_MOMENTUM_ROTATION", "RISK_ADJUSTED_ROTATION",
    "TAIL_LOSS_BUDGET", "CASH_RESERVE",
})
SLEEVES = frozenset(f"P{i:02}" for i in range(1,20))


@dataclass(frozen=True)
class SleeveReturn:
    sleeve: str
    session: date
    known_at: datetime
    net_return: float
    source: str


def _number(x):
    return type(x) in (float,int) and abs(x) <= 1e100 and isfinite(x)


def _series(receipts, eligible, now):
    by_name = {s: {} for s in eligible}
    sources = {}
    local = ZoneInfo("America/New_York")
    today = now.astimezone(local).date()
    for r in receipts:
        if not isinstance(r, SleeveReturn) or not isinstance(r.known_at, datetime) or r.known_at.utcoffset() is None:
            return None
        if type(r.sleeve) is not str:
            return None
        if r.known_at > now or r.sleeve not in by_name:
            continue
        if (type(r.session) is not date or r.session >= today or r.session.weekday() > 4
                or r.session > r.known_at.astimezone(local).date() or not _number(r.net_return)
                or not -1 < r.net_return <= 10 or not isinstance(r.source, str) or not r.source.strip()
                or r.source != sources.setdefault(r.sleeve,r.source) or r.session in by_name[r.sleeve]):
            return None
        by_name[r.sleeve][r.session] = r.net_return
    calendars = [sorted(rows)[-63:] for rows in by_name.values()]
    days = calendars[0]
    if (len(days) < 21 or any(c != days for c in calendars) or (today-days[-1]).days > 5
            or any((b-a).days > 5 for a,b in zip(days,days[1:]))):
        return None
    return [[by_name[name][day] for day in days] for name in eligible]


def _covariance(series):
    centered = []
    for row in series:
        mean = fmean(row)
        centered.append([r-mean for r in row])
    n = len(series[0])-1
    # Fixed 10% shrinkage toward diagonal regularizes nearly collinear sleeves.
    return [[fsum(a*b for a,b in zip(x,y))/n * (1 if i==j else .9)
             for j,y in enumerate(centered)] for i,x in enumerate(centered)]


def _unit(values):
    total = fsum(values)
    return [v/total for v in values] if total > 0 else []


def _dot(a,b):
    return fsum(x*y for x,y in zip(a,b))


def _risk_weights(cov, budgets):
    # Solve (Cx)i * xi = bi by positive coordinate descent, then normalize.
    x = [sqrt(b/cov[i][i]) for i,b in enumerate(budgets)]
    for _ in range(500):
        for i,b in enumerate(budgets):
            cross = fsum(row*x[j] for j,row in enumerate(cov[i]) if j != i)
            root = hypot(cross, 2*sqrt(cov[i][i]*b))
            x[i] = 2*b/(root+cross) if cross >= 0 else (root-cross)/(2*cov[i][i])
        if max(abs(x[i]*_dot(row,x)-b)/b for i,(row,b) in enumerate(zip(cov,budgets))) < 1e-7:
            return _unit(x)
    return []


def _minimum_variance(cov):
    n = len(cov)
    w = [1/n]*n
    for _ in range(2500):
        grad = [_dot(row,w) for row in cov]
        src = max((i for i in range(n) if w[i]>0), key=grad.__getitem__)
        dst = min(range(n),key=grad.__getitem__)
        improvement = grad[src]-grad[dst]
        if improvement <= 1e-7 * max(cov[i][i] for i in range(n)):
            return w
        amount = min(w[src], improvement/(cov[src][src]+cov[dst][dst]-2*cov[src][dst]))
        w[src] -= amount
        w[dst] += amount
    return []


def _invalid(strict, reason):
    if strict:
        raise ValueError(reason)
    return {}


def sleeve_weights(method, observations, *, eligible, as_of, risk_budget=1.0, sleeve_cap=1.0,
                   annual_vol_target=.10, budgets=None, tail_loss_target=.015,
                   exposures=None, issuer_cap=None, pause_drawdown=None, resume_drawdown=.05, strict=False):
    """Output long capital weights; external caller supplies independently eligible sleeve IDs.

    Trailing 21–63 aligned completed sessions. The sample is supplier-certified.
    Per-sleeve concentration caps leave excess in cash. They may change risk contributions.
    """
    if (not isinstance(method,str) or method not in METHODS or not isinstance(as_of,datetime) or as_of.utcoffset() is None
            or not isinstance(eligible,(list,tuple,set,frozenset)) or len(eligible)<2
            or any(type(s) is not str or s not in SLEEVES for s in eligible)
            or len(set(eligible)) != len(eligible) or not isinstance(observations,(tuple,list))
            or any(not _number(v) or not 0 <= v <= 1 for v in (risk_budget,sleeve_cap))
            or not _number(annual_vol_target) or not 0 < annual_vol_target <= 1
            or not _number(tail_loss_target) or not 0 < tail_loss_target <= 1):
        return _invalid(strict,"invalid allocation inputs or insufficient breadth")
    if method=="CASH_RESERVE":
        return {}
    names = sorted(eligible)
    series = _series(observations,names,as_of)
    if series is None:
        return _invalid(strict,"missing or inconsistent return history")
    n = len(names)
    weights = [1/n]*n
    cov = _covariance(series)
    vol = [sqrt(cov[i][i]) for i in range(n)]
    if min(vol) <= 1e-10:
        return _invalid(strict,"unmeasurable sleeve volatility")
    if method in {"INVERSE_VOLATILITY","VOLATILITY_TARGET"}:
        weights = _unit([1/v for v in vol])
    elif method == "INVERSE_DOWNSIDE_RISK":
        downside = [sqrt(fmean(min(x,0)**2 for x in row)) for row in series]
        if min(downside) <= 1e-10:
            return _invalid(strict,"unmeasurable downside risk")
        weights = _unit([1/v for v in downside])
    elif method in {"EQUAL_RISK_CONTRIBUTION","CUSTOM_RISK_BUDGET"}:
        targets = weights
        if method == "CUSTOM_RISK_BUDGET":
            if (not isinstance(budgets,dict) or set(budgets)!=set(names)
                    or any(not _number(v) or not 0<v<=1 for v in budgets.values())
                    or abs(fsum(budgets.values())-1)>1e-9):
                return _invalid(strict,"invalid custom risk budget")
            targets = [budgets[s] for s in names]
        weights = _risk_weights(cov,targets)
    elif method == "MINIMUM_VARIANCE":
        weights = _minimum_variance(cov)
    elif method in {"NET_MOMENTUM_ROTATION","RISK_ADJUSTED_ROTATION"}:
        momentum = [expm1(fsum(log1p(x) for x in row)) for row in series]
        scores = momentum if method=="NET_MOMENTUM_ROTATION" else [r/v for r,v in zip(momentum,vol)]
        winners = [i for i,x in enumerate(scores) if x==max(scores) and x>0]
        weights = [1/len(winners) if i in winners else 0 for i in range(n)]
    if not weights:
        return _invalid(strict,"allocation solver failed")
    if method == "VOLATILITY_TARGET":
        sigma = sqrt(252*_dot(weights,[_dot(row,weights) for row in cov]))
        risk_budget *= min(1.,annual_vol_target/sigma)
    elif method == "TAIL_LOSS_BUDGET":
        daily = sorted(_dot(weights,x) for x in zip(*series))
        tail = max(1,(len(daily)+19)//20)
        loss = -fmean(daily[:tail])
        if loss <= 0:
            return _invalid(strict,"unmeasurable tail loss")
        risk_budget *= min(1.,tail_loss_target/loss)
    return _constrain(weights, names, series, risk_budget, sleeve_cap, pause_drawdown,
                      resume_drawdown, exposures, issuer_cap, as_of, strict)


def _constrain(weights, names, series, risk_budget, sleeve_cap, pause_drawdown,
               resume_drawdown, exposures, issuer_cap, as_of, strict):
    """Apply identical concentration and pause rules to model and shadow targets."""
    target = {name:min(sleeve_cap, risk_budget*w) for name,w in zip(names,weights)
              if min(sleeve_cap,risk_budget*w)>0}
    if pause_drawdown is not None:
        if (not _number(pause_drawdown) or not _number(resume_drawdown)
                or not 0 <= resume_drawdown < pause_drawdown < 1):
            return _invalid(strict,"invalid drawdown thresholds")
        target = {name:target[name] for name,row in zip(names,series)
                  if name in target and not _drawdown_paused(row,pause_drawdown,resume_drawdown)}
    if issuer_cap is None and exposures is None:
        return target
    return _cap_shared_issuers(target, names, exposures, issuer_cap, as_of, strict)


@dataclass(frozen=True)
class SleeveExposure:
    """Full long issuer weights within one sleeve, aggregated across share classes; rest is cash."""
    sleeve: str
    known_at: datetime
    source: str
    holdings: tuple[tuple[int,float], ...]


def _drawdown_paused(row, pause, resume):
    # Reconstruct the hysteresis on the specified panel's trailing window.
    # This is a strategy-return series, observed even when its capital budget is paused.
    wealth = peak = 1.
    locked = False
    for r in row:
        wealth *= 1 + r
        peak = max(wealth, peak)
        drawdown = 1 - wealth / peak
        if drawdown >= pause:
            locked = True
        elif drawdown <= resume:
            locked = False
    return locked


def _cap_shared_issuers(target, names, exposures, limit, now, strict):
    if not _number(limit) or not 0 < limit <= 1 or not isinstance(exposures,(list,tuple)):
        return _invalid(strict,"invalid or incomplete issuer look-through")
    holdings = {}
    totals = {}
    for item in exposures:
        if (not isinstance(item,SleeveExposure) or type(item.sleeve) is not str or item.sleeve not in names or item.sleeve in holdings
                or not isinstance(item.known_at,datetime) or item.known_at.utcoffset() is None
                or not 0 <= (now-item.known_at).total_seconds() <= 5*86400
                or not isinstance(item.source,str) or not item.source.strip()
                or not isinstance(item.holdings,tuple)):
            return _invalid(strict,"invalid or incomplete issuer look-through")
        issuers = {}
        for pair in item.holdings:
            if type(pair) is not tuple or len(pair) != 2:
                return _invalid(strict,"invalid or incomplete issuer look-through")
            issuer, fraction = pair
            if (type(issuer) is not int or issuer <= 0 or issuer in issuers
                    or not _number(fraction) or not 0 < fraction <= 1):
                return _invalid(strict,"invalid or incomplete issuer look-through")
            issuers[issuer] = fraction
            totals[issuer] = totals.get(issuer,0) + fraction*target.get(item.sleeve,0)
        if fsum(issuers.values()) > 1+1e-10:
            return _invalid(strict,"invalid or incomplete issuer look-through")
        holdings[item.sleeve] = issuers
    if set(holdings) != set(names):
        return _invalid(strict,"invalid or incomplete issuer look-through")
    # Clip every sleeve contributing to a breach by the same fraction. Multiple
    # breaches take the tightest clip, so reducing one issuer cannot increase another.
    return {s:w*min([1.] + [limit/totals[i] for i in holdings[s] if totals[i]>limit])
            for s,w in target.items()}
