"""Research-only partial continuation assessment, with no order permission.

Prices are integer cents. Timestamps are integer microseconds. Caller
supplies receipt-ordered actual books for one verified contract and session,
from the position
entry through a current discretionary exit trigger and independent costs.
"""
from dataclasses import dataclass, field
from statistics import median
from bisect import bisect_right
from typing import Sequence, Callable

SECOND=1_000_000
_ALLOWED=frozenset({'TARGET','EXTEND_DEADLINE','EXTEND_TIME','STALL',
                    'stalled_gain','EXTEND_STALL'})

@dataclass(frozen=True)
class Book:
    received_us: int
    source_us: int
    session: str
    stream: int
    subscription: int
    bid_cents: int
    ask_cents: int
    bid_size: int
    ask_size: int
    valid: bool=True

@dataclass(frozen=True)
class PartialPlan:
    first_quantity: int
    runner_quantity: int
    protected_stop_cents: int
    trigger_us: int
    expires_after_us: int=150*SECOND
    stale_peak_after_us: int=90*SECOND
    allows_order: bool=field(default=False,init=False)

def _ordinary(x: Book, n: int=1) -> bool:
    ints=(x.received_us,x.source_us,x.stream,x.subscription,x.bid_cents,
          x.ask_cents,x.bid_size,x.ask_size)
    return (all(type(v) is int for v in ints) and x.valid is True and bool(x.session)
            and 0<x.source_us<=x.received_us and x.received_us-x.source_us<=2*SECOND
            and 0<x.bid_cents<x.ask_cents and x.bid_size>=n and x.ask_size>0)

def _chain(a: Book,b: Book) -> bool:
    return (0<b.received_us-a.received_us<=2*SECOND and b.source_us>=a.source_us
            and (a.session,a.stream,a.subscription)==(b.session,b.stream,b.subscription))

def assess(history: Sequence[Book], *,shares: int,paid_cents: int,stop_cents: int,
           cost_floor_bid_cents: int,existing_exit_reason: str) -> PartialPlan|None:
    """Fixed 20s higher-lows, median advance and risk/cost cushion rule.

    The entire history must end at the current decision; the result neither
    authorizes nor submits an order. No bars, projections or future fills.
    """
    if (any(type(x) is not int for x in (shares,paid_cents,stop_cents,cost_floor_bid_cents))
            or shares<2 or not 0<stop_cents<paid_cents<=cost_floor_bid_cents
            or existing_exit_reason not in _ALLOWED or not history):
        return None
    last=history[-1]
    if not _ordinary(last,shares):return None
    b,a=last.bid_cents,last.ask_cents
    if (not 0<a-b<=2 or 50*(a-b)>b
            or min(last.bid_size,last.ask_size)<10*shares
            or 5*last.bid_size<2*(last.bid_size+last.ask_size)
            or b-paid_cents<2*(paid_cents-stop_cents) or b-cost_floor_bid_cents<4):
        return None
    t=last.received_us
    times=[x.received_us for x in history]
    if any(x>y for x,y in zip(times,times[1:])):return None
    start=bisect_right(times,t-20*SECOND)-1
    if start<0 or t-20*SECOND-times[start]>SECOND:return None
    window=history[start:]
    if not all(_ordinary(x,shares) for x in window):return None
    if any(not _chain(x,y)for x,y in zip(window,window[1:])):return None
    samples=[]
    for u in range(t-20*SECOND,t+1,SECOND):
        x=history[bisect_right(times,u)-1]
        if u-x.received_us>SECOND:return None
        samples.append(x)
    bids=[x.bid_cents for x in samples]
    if (median(bids[10:])<=median(bids[:10]) or bids[-1]<=bids[0]
            or min(bids[10:])<min(bids[:10])
            or sum(x<y for x,y in zip(bids,bids[1:]))<2
            or max(bids)-bids[-1]>2
            or max(x.ask_cents-x.bid_cents for x in samples)>12):
        return None
    first=(shares+1)//2
    return PartialPlan(first,shares-first,stop_cents,t)

def protected_floor(plan: PartialPlan,*,paid_cents: int,actual_first_bid: int,
                    total_net_for_runner_bid: Callable[[int],int]) -> int|None:
    """Find first positive aggregate net for both actual sale quantities.

    The callback must model the first observed tranche and all fees, given an
    integer hypothetical second bid and the same single contract. If no
    strictly profitable aggregate net is feasible at a runner bid no
    higher than the actual first bid, return None and abstain. Otherwise
    the threshold is not an estimated executable price. A caller must
    verify the first sale itself.
    """
    if (not isinstance(plan,PartialPlan) or min(plan.first_quantity,plan.runner_quantity)<=0
            or type(paid_cents) is not int or type(actual_first_bid)is not int
            or paid_cents<=plan.protected_stop_cents or actual_first_bid<=0):
        raise ValueError('invalid actual-position terms')
    stop=plan.protected_stop_cents
    first_positive=next((b for b in range(stop,max(stop+1,actual_first_bid+1))
                         if total_net_for_runner_bid(b)>0),None)
    if first_positive is None:return None
    floor=max(stop,paid_cents,first_positive)
    return floor if floor<=actual_first_bid and total_net_for_runner_bid(floor)>0 else None
