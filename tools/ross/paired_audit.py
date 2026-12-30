"""Offline controls for signal and exit experiments. No execution authority."""
from decimal import Decimal
from math import isfinite
from src.strategies.ross_momentum.setup_progress import _sample

def prebreak(bars, edge, decision, width, level):
    """Use two completed bars on one contract/request. Do not borrow a later print."""
    if (decision.utcoffset() is None or width not in (10,60,300) or edge%width
        or decision.timestamp()<edge or not isfinite(level) or level<=0):
        return 'INVALID'
    previous=None
    frames=[]
    for end in (edge-width,edge):
        prints=[]
        for start in range(end-width,end,5):
            row=bars.get(start)
            sample=_sample(row,start) if row else None
            if not sample or sample[2]>decision or previous and sample[2]<previous:
                return 'UNVERIFIED'
            previous=sample[2]
            if sample[1]: prints.append(sample)
        if not prints: return 'IDLE'
        frames.append((prints[-1][0][3],max(p[0][1] for p in prints),min(p[0][2] for p in prints),sum(p[1] for p in prints)))
    (before,_,_,v0),(close,high,low,v1)=frames
    if not before<=level<close: return 'NO_CROSS'
    return dict(cross=True,upper_half=high>low and close*2>high+low,
                increasing_volume=v1>v0,clearance_cents=float(close-level))


def conservative(name, result, risk):
    """Limit favorable target and scale-out jumps. No improvement on adverse fills."""
    if not isfinite(risk) or risk<=0: raise ValueError('risk')
    if result.get('state')!='OBSERVED': return None
    gap=result.get('max_gap_s')
    if gap is None or not isfinite(gap) or not 0<=gap<=2: return None
    gross=result.get('gross_cents')
    if gross is None or not isfinite(gross):return None
    if name=='HALF_OFF_AT_ONE':
        first=result.get('first_leg_cents')
        if first is not None:
            if not isfinite(first) or first<risk: return None
            second=2*gross-first
            if result['reason']=='TARGET': second=min(second,2*risk)
            return (risk+second)/2
        if result['reason']=='TARGET':
            # Both thresholds reached on one receipt.
            return min(gross,1.5*risk)
    if result['reason']=='TARGET':
        return min(gross,(3 if name=='FIXED_3R' else 2)*risk)
    return gross


def protected_trail(entered,ask,bid,stop,trigger,ticks,horizon=30,hold=.25):
    """Run adaptive protection and an early two-receipt invalidation on one stream."""
    from tools.ross.adaptive_trail import AdaptiveTrail
    from datetime import timedelta
    if not 0<stop<bid<=ask or not stop<trigger<=ask or hold<0:
        return ('INVALID',None,None)
    trail=AdaptiveTrail(entered,ask,stop,horizon)

    last=0
    below=None
    defended=bid>=trigger
    armed=True
    for age,value in ticks:
        price=Decimal(str(value))
        if not isfinite(age) or age<=0 or age<last or not price.is_finite() or price<=0:
            return ('INVALID',None,None)
        if age-last>2:
            return ('GAP',None,None)
        last=age
        trail.bid(entered+timedelta(seconds=age),price)
        if trail.exit:
            return trail.exit['reason'],trail.exit['gross_cents'],age
        if price>=ask+2*(ask-stop) or age>10:
            armed=False
        if not armed: continue
        if price>=trigger:
            defended=True
            below=None
        elif defended:
            if below is None: below=age
            elif age>below and age-below>=hold:
                return ('FAILED_BREAK',float(price-ask),age)
    return ('INCOMPLETE',None,None)


def signal_audit(row, bars, books):
    """Separate hypothetical quote admission from exits on the original path."""
    from datetime import datetime, timedelta
    from tools.ross.replay_guards import first_book, failure_path
    from tools.ross.research_checks import spread_check

    ready = datetime.fromisoformat(row["decision"])
    close = datetime.fromisoformat(row["bar_close_utc"])
    trigger, stop = row["trigger"], row["stop"]
    width = {"10s": 10, "1m": 60, "5m": 300}.get(row["timeframe"])
    result = dict(execution_allowed=False, fill_inferred=False,
                  candle=prebreak(bars, int(close.timestamp()), ready, width, trigger),
                  quote_trials={}, original_path={})
    books = tuple(books)
    for name, age, fraction, limit in (
        ("baseline", None, None, None), ("one_second", 1, None, None),
        ("half_second", .5, None, None), ("guarded", 1, .5, 20),
    ):
        state, book = first_book(books, ready, close + timedelta(seconds=10),
                                 trigger, stop, age, fraction, limit)
        trial = result["quote_trials"][name] = dict(state=state)
        if book:
            at, bid, ask, _ = book
            trial.update(delay_s=(at-ready).total_seconds(), risk_cents=ask-stop,
                         spread=spread_check(ask, bid, stop))
    if not row.get("opening") or row.get("execution_allowed") is not False:
        return result
    ticks = row["opening"]["validated_path"]
    entered = datetime.fromisoformat(row["entry"])
    ask, bid = row["ask"], row["bid"]
    if entered < ready or not 0 < stop < trigger <= ask or not stop < bid <= ask:
        return result
    for horizon in (30, 60, 120):
        outcomes = row.get("callback_horizons", {}).get(str(horizon), {})
        marks = {name: conservative(name, item, ask-stop) for name, item in outcomes.items()}
        result["original_path"][str(horizon)] = dict(
            conservative_cents=marks,
            matched=len(marks) == 18 and None not in marks.values(),
            protected_trail={str(hold): protected_trail(entered, ask, bid, stop, trigger,
                                                       ticks, horizon, hold)
                             for hold in (0, .25, 1)},
            confirmed_failure={str(hold): failure_path(ask, bid, stop, trigger, ticks,
                                                       hold=hold, horizon=horizon)
                               for hold in (0, .25, 1)},
        )
    return result
