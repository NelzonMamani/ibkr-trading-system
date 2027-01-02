"""Research-only limit-price and retest timing, on observed quote receipts.

The caller provides a previously validated decision book, same-scope
continuity, session eligibility, a fixed plan, and an explicit cost model.
Never infer a passive fill from a bid touch, a trade print, or a candle.
A modeled full fill requires a marketable observed ask with enough size
after the applicable receipt/source 500ms boundary.
"""
from dataclasses import dataclass
from typing import Callable

@dataclass(frozen=True)
class EntryPolicy:
    improvement_cents:int=0
    wait_us:int=3_000_000
    mode:str='limit'
    retest_hold_us:int=150_000
    delay_us:int=500_000

    def __post_init__(self):
        if type(self.improvement_cents) is not int or not 0<=self.improvement_cents<=10:
            raise ValueError('invalid price improvement')
        if self.mode not in ('limit','retest') or self.wait_us<self.delay_us or self.delay_us<500_000 or self.retest_hold_us<0:
            raise ValueError('invalid policy')

@dataclass(frozen=True)
class EntryWitness:
    status:str
    index:int|None=None
    decision_us:int|None=None
    receipt_us:int|None=None
    raw_ask:int|None=None
    paid:int|None=None
    market_supported:bool=False
    order_live_us:int|None=None

def first_witness(path,now,plan,policy,*,clock='strict',eligible:Callable,
                  linked:Callable,same_session:Callable,adverse:Callable,
                  qualifies:Callable=lambda t:True)->EntryWitness:
    if clock not in ('strict','receipt'):raise ValueError('invalid clock')
    if not path or path[0].receipt>=now or not eligible(path[0],now):return EntryWitness('invalid_decision')
    first=path[0];deadline=now+policy.wait_us
    desired=first.ask-policy.improvement_cents
    if desired<=plan.stop:return EntryWitness('price_below_stop')
    # A resting-limit order is fixed at originating decision. A retest watch
    # does not send an order until a later actual bid recovery/hold witness.
    decision=now if policy.mode=='limit' else None
    lowest=first.bid;seen_pullback=False;hold_since=None;held_bid=None
    for i,q in enumerate(path[1:],1):
        if q.receipt>deadline:return EntryWitness('timeout',decision_us=decision)
        if not linked(path[i-1],q) or not same_session(now,q.receipt):
            return EntryWitness('broken_book',decision_us=decision)
        if q.bid<=plan.stop:return EntryWitness('stop_before_fill',decision_us=decision)
        if decision is None:
            if q.receipt<=now:continue
            if q.bid<lowest:lowest=q.bid;hold_since=held_bid=None
            if lowest<=first.bid-max(1,policy.improvement_cents):seen_pullback=True
            # An actual observable rebound, never the retrospective trough
            # as an entry decision. A hold restarts below its initial
            # confirmed bid; a higher interim bid does not reset the hold.
            if seen_pullback and q.bid>=lowest+1 and q.ask<=first.ask:
                if hold_since is None or q.bid<held_bid:
                    hold_since=q.receipt;held_bid=q.bid
                if q.receipt-hold_since>=policy.retest_hold_us:
                    t=q.receipt+1
                    if eligible(q,t) and qualifies(t):
                        decision=t
                        # no price chasing after confirmation; the original
                        # cap is still enforced and quote ask <= original ask.
                        desired=first.ask
                    else:hold_since=held_bid=None
            else:hold_since=held_bid=None
            continue
        arrival=decision+policy.delay_us
        if q.receipt<arrival or (clock=='strict' and q.market<arrival):continue
        # No assumed limit fill just because a trade touched the bid.
        paid=q.ask+adverse(q.ask,plan.extra)
        if q.ask>desired or paid>plan.cap or q.ask_size<plan.n:continue
        return EntryWitness('filled',i,decision,q.receipt,q.ask,paid,q.market>=arrival,arrival)
    return EntryWitness('end_of_evidence',decision_us=decision)
