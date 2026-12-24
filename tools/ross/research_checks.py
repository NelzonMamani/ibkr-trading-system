"""Offline checks only. No eligibility or order authority."""
from decimal import Decimal
from src.strategies.ross_momentum.setup_progress import _sample


def close_check(bars, decision, edge, width, trigger):
    """Compare completed traded closes on one epoch/contract/request to a frozen level."""
    if width not in (10,60,300) or edge%width or decision.timestamp()<edge or trigger<=0:
        return 'INVALID'
    closes=[]
    for end in (edge-width,edge):
        close=None
        for t in range(end-width,end,5):
            row=bars.get(t)
            sample=_sample(row,t) if row else None
            if not sample or sample[2]>decision:
                return 'UNVERIFIED'
            if sample[1]:
                close=sample[0][-1]
        if close is None:
            return 'IDLE'
        closes.append(close)
    if closes[1]<=trigger:
        return 'AT_OR_BELOW'
    return 'CROSSED' if closes[0]<=trigger else 'ALREADY_ABOVE'


def spread_check(ask,bid,stop):
    ask,bid,stop=map(lambda v:Decimal(str(v)),(ask,bid,stop))
    if not all(x.is_finite() for x in (ask,bid,stop)) or not 0<stop<bid<=ask:
        return 'INVALID'
    return 'WIDE' if 2*(ask-bid)>ask-stop else 'PASS'


def common_path(grids, horizons=('30','60','120')):
    """Require identical opportunities across all requested policies and horizons."""
    names=None
    for h in horizons:
        grid=grids.get(h,{})
        outcomes=grid.get('outcomes',{})
        if not grid.get('matched') or len(outcomes)!=18 or (names and names!=set(outcomes)):
            return False
        names=set(outcomes)
        if any(x['state']!='OBSERVED' or x.get('gross_cents') is None or x.get('max_gap_s',999)>2 for x in outcomes.values()):
            return False
    return bool(names)


def guarded_trial(policies, cap=20):
    """One-second experiment. Entry-only fields control admission, future fields only score it."""
    fresh=policies['ONE_SECOND']
    if 'ask' not in fresh:
        return 'NO_BOOK'
    ask=fresh['ask']
    risk=fresh['risk_cents']
    if risk>cap:
        return 'RISK_CAP'
    if spread_check(ask,fresh['bid'],ask-risk)!='PASS':
        return 'SPREAD_OR_STOP'
    return fresh['state']
