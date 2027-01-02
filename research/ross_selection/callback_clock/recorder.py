"""Pure offline capture diagnostics; does not connect, subscribe or trade.

A receipt timestamp records when a callback was observed, not when its
market event occurred. Precision is source-specified; no trade timestamp or
last-side timestamp may be assigned to an asynchronous bid/ask pair.
"""
from dataclasses import dataclass
from decimal import Decimal,InvalidOperation
from enum import Enum

M=1_000_000
class Timing(str,Enum):
    CONFIRMED='CONFIRMED'
    INTERVAL_OVERLAP='INTERVAL_OVERLAP'
    BEFORE='BEFORE'
    FUTURE='FUTURE'
    MISSING='MISSING'

@dataclass(frozen=True)
class SourceInterval:
    floor_us:int
    precision_us:int
    def __post_init__(self):
        if type(self.floor_us) is not int or type(self.precision_us) is not int or self.floor_us<0 or self.precision_us not in (1,1000,M) or self.floor_us%self.precision_us:
            raise ValueError('explicit valid source precision/alignment required')
    def against(self,deadline_us:int,received_us:int):
        if self.floor_us>received_us:return Timing.FUTURE
        if received_us<deadline_us:return Timing.BEFORE
        if self.floor_us>=deadline_us:return Timing.CONFIRMED
        if self.floor_us+self.precision_us>deadline_us:return Timing.INTERVAL_OVERLAP
        return Timing.BEFORE

@dataclass(frozen=True)
class Scope:
    epoch:int
    con_id:int
    stream_id:int
    paired_request_id:int
@dataclass(frozen=True)
class Capture:
    scope:Scope
    receipt_us:int
    monotonic_ns:int|None
    callback_seq:int|None
    paired_seq:int|None
    source:SourceInterval|None
    request_sent_us:int
    bid:str
    ask:str
    bid_size:int
    ask_size:int
    atomic_pair:bool
    market_data_live:bool
    feed_conflict:bool=False

def cent_value(raw):
    """No price rounding, including a rounded legacy bid/ask snapshot."""
    try:x=Decimal(raw)*100
    except (InvalidOperation,TypeError,ValueError):return None
    if not x.is_finite() or x<=0 or x!=x.to_integral_value():return None
    return int(x)

def diagnose(c:Capture,previous:Capture|None=None,deadline_us:int|None=None,max_age_us=2*M,max_gap_us=2*M):
    """Return separate price, lifecycle, source, recorder and latency evidence.

    A gap in a per-paired-request sequence is a recorder integrity warning,
    while a global sequence jump can contain unrelated callbacks. Never
    infer that a missing sequence represents an executable book. Old data
    with no monotonic/paired sequence remains UNKNOWN for those fields.
    """
    reasons=[];warnings=[]
    if not c.atomic_pair:reasons.append('ASYNCHRONOUS_OR_CACHED_SIDES')
    if not c.market_data_live or c.feed_conflict:reasons.append('FEED_NOT_CONFIRMED_LIVE')
    b,a=cent_value(c.bid),cent_value(c.ask)
    if b is None or a is None:reasons.append('INVALID_OR_OFF_GRID_PRICE')
    elif b>=a:reasons.append('LOCKED' if b==a else 'CROSSED')
    if type(c.bid_size) is not int or type(c.ask_size) is not int or min(c.bid_size,c.ask_size)<=0:reasons.append('INVALID_SIZE')
    if c.source is None:reasons.append('NO_ATOMIC_SOURCE_CLOCK')
    else:
        age=c.receipt_us-c.source.floor_us
        if age<0:reasons.append('SOURCE_FUTURE')
        elif age>max_age_us:
            reasons.append('SOURCE_AGE_NOT_VERIFIED')
            if c.receipt_us-(c.source.floor_us+c.source.precision_us)<max_age_us:warnings.append('SOURCE_AGE_PRECISION_OVERLAP')
        k=c.source.against(c.request_sent_us,c.receipt_us)
        if k!=Timing.CONFIRMED:reasons.append('REQUEST_BOUNDARY_'+k.value)
    if c.monotonic_ns is None:warnings.append('MISSING_MONOTONIC_CLOCK')
    if c.paired_seq is None:warnings.append('MISSING_PAIRED_SEQUENCE')
    if previous is not None:
        if c.scope!=previous.scope:reasons.append('SCOPE_CHANGE')
        elif c.paired_seq is not None and previous.paired_seq is not None and c.paired_seq!=previous.paired_seq+1:
            reasons.append('PAIR_SEQUENCE_DISCONTINUITY')
        dt=c.receipt_us-previous.receipt_us
        if dt<=0:reasons.append('RECEIPT_ORDER_BREAK')
        if dt>max_gap_us:reasons.append('PAIRED_RECEIPT_GAP')
        if c.source and previous.source and c.source.floor_us<previous.source.floor_us:reasons.append('SOURCE_REGRESSION')
        if c.monotonic_ns is not None and previous.monotonic_ns is not None:
            d=c.monotonic_ns-previous.monotonic_ns
            if d<=0:reasons.append('MONOTONIC_ORDER_BREAK')
            elif abs(d//1000-dt)>50_000:reasons.append('WALL_MONOTONIC_DISAGREEMENT')
        # Global sequence can legitimately jump between pair callbacks.
        if c.callback_seq is not None and previous.callback_seq is not None and c.callback_seq<=previous.callback_seq:
            reasons.append('GLOBAL_CALLBACK_SEQUENCE_REGRESSION')
    if deadline_us is None or c.source is None:deadline=Timing.MISSING
    else:deadline=c.source.against(deadline_us,c.receipt_us)
    return dict(atomic_source_supported=not reasons,reasons=tuple(reasons),warnings=tuple(warnings),
        latency_evidence=deadline.value,strict_witness=not reasons and deadline==Timing.CONFIRMED)
