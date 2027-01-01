"""Research-only risk-normalized partial continuation evidence.

Integer prices are cents, UTC timestamps microseconds and modeled net is
1/10,000 USD. The caller supplies a verified single-contract/session stream.
Neither a plan, floor nor exit observation authorizes an order or promises a
fill. A protected stop and upstream execution/cancellation evidence continue
to govern any position.
"""
from dataclasses import dataclass, field, replace
from bisect import bisect_right
from statistics import median
from math import ceil
from typing import Callable, Sequence
from .partial_runner import Book

SECOND = 1_000_000
_ALLOWED = frozenset({'TARGET', 'EXTEND_DEADLINE', 'EXTEND_TIME', 'STALL',
                      'stalled_gain', 'EXTEND_STALL'})

@dataclass(frozen=True)
class ContinuationPlan:
    first_quantity: int
    runner_quantity: int
    paid_cents: int
    stop_cents: int
    decision_us: int
    trail_cents: int
    maximum_hold_us: int = field(default=150*SECOND, init=False)
    stale_peak_us: int = field(default=60*SECOND, init=False)
    allows_order: bool = field(default=False, init=False)

@dataclass(frozen=True)
class TrailState:
    floor_cents: int
    peak_cents: int
    actual_first_sale_us: int
    last_peak_us: int
    allows_order: bool = field(default=False, init=False)

def _valid_terms(x: Book) -> bool:
    return (isinstance(x, Book) and bool(x.session)
            and all(type(v) is int for v in (x.received_us, x.source_us, x.stream,
                   x.subscription, x.bid_cents, x.ask_cents, x.bid_size, x.ask_size))
            and 0 < x.source_us <= x.received_us
            and x.received_us-x.source_us <= 2*SECOND
            and min(x.bid_cents, x.ask_cents, x.bid_size, x.ask_size) > 0)

def _ordinary(x: Book) -> bool:
    return _valid_terms(x) and x.valid is True and x.bid_cents < x.ask_cents

def _link(a: Book, b: Book) -> bool:
    return (0 < b.received_us-a.received_us <= 2*SECOND
            and b.source_us >= a.source_us
            and (a.session,a.stream,a.subscription)==(b.session,b.stream,b.subscription))

def _clean(window: Sequence[Book]) -> bool:
    # A locked intermediate observation can be retained only with a real
    # ordinary successor in 10 ms; never a locked sample or executable price.
    if not window or not _ordinary(window[0]): return False
    locked = None
    for a,b in zip(window,window[1:]):
        if not (_valid_terms(b) and _link(a,b)): return False
        if b.bid_cents == b.ask_cents:
            if locked is None: locked = b.received_us
            if b.received_us-locked > 10_000: return False
        elif not _ordinary(b) or locked is not None and b.received_us-locked>10_000:
            return False
        else:
            locked = None
    return locked is None

def assess(history: Sequence[Book], *, decision_us: int, shares: int,
           paid_cents: int, stop_cents: int, liquidation_net: int,
           existing_exit_reason: str) -> ContinuationPlan | None:
    """Evaluate the fixed 30s causal higher-low/median and >=2R profile.

    The liquidation estimate must include all modeled costs for this quantity,
    at the observed decision bid; it is a mark, not an assumed sale.
    """
    if (any(type(x)is not int for x in (decision_us,shares,paid_cents,stop_cents,liquidation_net))
            or shares<2 or not 0<stop_cents<paid_cents or liquidation_net<1000
            or existing_exit_reason not in _ALLOWED or not history
            or any(not isinstance(x,Book) for x in history)):
        return None
    last=history[-1]
    if not _ordinary(last) or last.received_us!=decision_us:return None
    b,a=last.bid_cents,last.ask_cents;risk=paid_cents-stop_cents
    if (not 0<a-b<=4 or 25*(a-b)>b
            or min(last.bid_size,last.ask_size)<10*shares
            or 4*last.bid_size<last.bid_size+last.ask_size
            or b-paid_cents<2*risk):return None
    times=[x.received_us for x in history]
    if any(type(t)is not int for t in times) or any(x>=y for x,y in zip(times,times[1:])):return None
    start=bisect_right(times,decision_us-30*SECOND)-1
    if start<0 or decision_us-30*SECOND-times[start]>SECOND:return None
    if not _clean(history[start:]):return None
    samples=[]
    for u in range(decision_us-30*SECOND,decision_us+1,SECOND):
        x=history[bisect_right(times,u)-1]
        if not _ordinary(x) or u-x.received_us>SECOND:return None
        samples.append(x)
    bids=[x.bid_cents for x in samples];half=len(bids)//2
    if (bids[-1]<=bids[0] or median(bids[half:])<=median(bids[:half])
            or min(bids[half:])<min(bids[:half]) or sum(x<y for x,y in zip(bids,bids[1:]))<2
            or max(bids)-bids[-1]>max(2,risk//2)):
        return None
    movements=[abs(y-x)for x,y in zip(bids,bids[1:])if y!=x]
    noise=max(1,median(movements)if movements else 1)
    first=(shares+1)//2
    return ContinuationPlan(first,shares-first,paid_cents,stop_cents,decision_us,
                            max(2,3*risk,ceil(2*noise)))

def initialize(plan: ContinuationPlan, *, actual_first_sale_us: int,
               actual_first_bid: int,
               total_net_for_runner_bid: Callable[[int],int]) -> TrailState|None:
    """Only after actual first-sale evidence; find strictly positive aggregate
    floor and ratchet to bid minus observed-noise/risk distance. Reject a first
    sale that does not support the floor. An exit observation is not a fill.
    """
    if not (isinstance(plan,ContinuationPlan) and
            min(plan.first_quantity,plan.runner_quantity,plan.trail_cents)>0
            and 0<plan.stop_cents<plan.paid_cents
            and type(actual_first_sale_us)is int and type(actual_first_bid)is int
            and actual_first_sale_us>=plan.decision_us+500_000 and actual_first_bid>0):
        return None
    low=max(plan.stop_cents,plan.paid_cents)
    positive=next((b for b in range(low,actual_first_bid+1)
                   if total_net_for_runner_bid(b)>0),None)
    if positive is None:return None
    floor=max(positive,actual_first_bid-plan.trail_cents)
    if floor>=actual_first_bid or total_net_for_runner_bid(floor)<=0:return None
    return TrailState(floor,actual_first_bid,actual_first_sale_us,actual_first_sale_us)

def observe(plan: ContinuationPlan,state: TrailState,book: Book) -> tuple[str,TrailState]:
    """Runner price observation; caller must independently prove continuity
    since the previous book, including locked periods and protective events.
    Return HOLD/EXIT_* or UNKNOWN; never a sale order or assumed fill.
    """
    if (not isinstance(plan,ContinuationPlan) or not isinstance(state,TrailState)
            or not _ordinary(book) or book.received_us<state.last_peak_us
            or book.received_us<state.actual_first_sale_us):
        return 'UNKNOWN',state
    t,b=book.received_us,book.bid_cents
    if b<=max(plan.stop_cents,state.floor_cents):return 'EXIT_FLOOR',state
    if book.bid_size<plan.runner_quantity:return 'EXIT_DEPTH',state
    if t-state.actual_first_sale_us>=plan.maximum_hold_us:return 'EXIT_TIME',state
    if b>state.peak_cents:
        state=replace(state,peak_cents=b,last_peak_us=t,
                      floor_cents=max(state.floor_cents,b-plan.trail_cents))
    if t-state.last_peak_us>=plan.stale_peak_us:return 'EXIT_STALL',state
    return 'HOLD',state
