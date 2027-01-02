"""Offline/read-only quote evidence health, not trade or order authority.

Heartbeat, trades and independent side arrivals do not advance the paired
book timestamp. A new valid book after a silence is fresh at that receipt
but does not establish the missing continuous quote history.
All times in integer microseconds, prices/sizes from observed evidence.
"""
from dataclasses import dataclass
from typing import Hashable

@dataclass(frozen=True)
class Book:
    receipt_us:int
    source_us:int
    scope:Hashable
    bid:int
    ask:int
    bid_size:int
    ask_size:int
    verified:bool

@dataclass(frozen=True)
class Health:
    state:str
    last_pair_receipt_us:int|None
    last_usable_receipt_us:int|None
    last_source_us:int|None
    last_heartbeat_us:int|None
    chain_start_us:int|None
    discontinuity:str|None

class QuoteHealth:
    def __init__(self,*,receipt_limit_us=1_000_000,source_limit_us=2_000_000,chain_gap_us=2_000_000):
        if min(receipt_limit_us,source_limit_us,chain_gap_us)<=0:
            raise ValueError('time limits must be positive')
        self.receipt_limit=receipt_limit_us;self.source_limit=source_limit_us;self.gap=chain_gap_us
        self.book=None;self.last_usable=None;self.heartbeat=None;self.chain_start=None
        self.state='NO_PAIRED_BOOK';self.discontinuity=None
    def note_heartbeat(self,receipt_us):
        if self.heartbeat is not None and receipt_us<self.heartbeat:raise ValueError('heartbeat clock regression')
        self.heartbeat=receipt_us
    def observe(self,q):
        prior=self.book;reason=None
        if prior is not None:
            if q.scope!=prior.scope:
                reason='SCOPE_CHANGE';self.last_usable=None
            elif q.receipt_us<=prior.receipt_us:
                self.state='RECEIPT_AMBIGUOUS';self.chain_start=None;self.discontinuity='RECEIPT_AMBIGUOUS'
                return self.state
            elif q.source_us<prior.source_us:reason='SOURCE_REGRESSION'
            elif q.receipt_us-prior.receipt_us>self.gap:reason='PAIR_SILENCE'
            elif self.state!='VALID':reason='RECOVERY_AFTER_INVALID'
        self.book=q
        age=q.receipt_us-q.source_us
        if age<0:state='SOURCE_FUTURE'
        elif age>self.source_limit:state='SOURCE_STALE'
        elif min(q.bid,q.ask)<=0:state='MISSING_PRICE'
        elif min(q.bid_size,q.ask_size)<=0:state='MISSING_SIZE'
        elif q.bid==q.ask:state='LOCKED'
        elif q.bid>q.ask:state='CROSSED'
        elif reason=='SOURCE_REGRESSION':state='SOURCE_REGRESSION'
        elif not q.verified:state='UNVERIFIED'
        else:state='VALID'
        if state=='VALID':
            if self.chain_start is None or reason is not None:self.chain_start=q.receipt_us
            self.last_usable=q.receipt_us
        else:self.chain_start=None
        self.state=state;self.discontinuity=reason if state=='VALID' else state
        return state
    def at(self,now_us):
        q=self.book;state=self.state;chain=self.chain_start
        if self.heartbeat is not None and now_us<self.heartbeat:raise ValueError('query before observed heartbeat')
        if q is not None:
            if now_us<q.receipt_us:raise ValueError('query before observed pair')
            if state=='VALID' and (now_us-q.receipt_us>self.receipt_limit or now_us-q.source_us>self.source_limit):
                state='STALE_PAIR';chain=None
        return Health(state,q.receipt_us if q is not None else None,self.last_usable,
            q.source_us if q is not None else None,self.heartbeat,chain,self.discontinuity)
