"""Offline research only. Never places orders or changes live parameters."""
from datetime import datetime,timedelta
from decimal import Decimal


def first_book(books, ready, deadline, trigger, stop, max_age=1, spread_fraction=None, cap=None):
    """Refuse to wait through invalidation, a feed change or reversed time."""
    origin = previous = None
    reason = 'NO_BOOK'
    for at,bid,ask,q in books:
        if at < ready:
            continue
        if at >= deadline:
            break
        stream = q['stream_id'],q['requested_utc']
        if previous is not None and (at<previous or stream!=origin):
            return 'STREAM_BREAK',None
        previous,origin = at,stream
        stamps=[datetime.fromisoformat(q[k+'_received_utc']) for k in ('bid','ask')]
        if q.get('book_source')=='TICK_BID_ASK':
            stamps.append(datetime.fromisoformat(q['book_market_utc']))
        if any(t.utcoffset() is None or t>at for t in stamps):
            return 'BAD_CLOCK',None
        if not 0 < stop < trigger or bid<=stop or bid>ask or ask<trigger:
            return 'INVALIDATED',None
        if max_age is not None and at-min(stamps)>timedelta(seconds=max_age):
            reason='STALE'
            continue
        if cap is not None and ask-stop>cap:
            return 'RISK_LIMIT',None
        if spread_fraction is not None and ask-bid>spread_fraction*(ask-stop):
            reason='SPREAD'
            continue
        return 'READY',(at,bid,ask,q)
    return reason,None


def failure_path(ask,bid,stop,trigger,ticks,hold=0,depth=0,window=10,horizon=30):
    """Confirm a breach on two separate receipts. Stop and target take priority."""
    if not 0<stop<bid<=ask or not stop<trigger<=ask:
        return 'INVALID',None,None
    defended=bid>=trigger
    prior=0
    below=None
    for age,p in ticks:
        p=Decimal(str(p))
        if not p.is_finite() or p<=0 or age<prior or age<=0:
            return 'INVALID',None,None
        if age-prior>2:
            return 'GAP',None,None
        prior=age
        if p<=stop: reason='STOP'
        elif age>=horizon: reason='TIME'
        elif p>=ask+2*(ask-stop):reason='TARGET'
        elif p>=trigger:
            defended=True
            below=None
            continue
        elif not defended or age>window or trigger-p<depth:
            below=None
            continue
        elif below is None:
            below=age
            continue
        elif age<=below or age-below<hold:
            continue
        else:reason='FAIL'
        return reason,float(p-ask),age
    return 'INCOMPLETE',None,None


def capped_mark(result,ask,stop):
    """Sensitivity only. Remove favorable target overshoot, retain full adverse moves."""
    reason,gross,age=result
    if gross is None:
        return None
    if not 0<stop<ask:
        raise ValueError('invalid risk')
    return min(gross,2*(ask-stop)) if reason=='TARGET' else gross
