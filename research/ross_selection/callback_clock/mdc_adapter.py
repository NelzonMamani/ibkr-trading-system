"""Proposed read-only MDC callback adapter. No network, storage or order API.

Prospective capture only: callers supply clocks sampled at actual callback
entry and the collector's global callback sequence. Never call now() to
backfill historical records. Caller serializes callbacks under its lock.
"""
from dataclasses import asdict,dataclass
from decimal import Decimal,InvalidOperation
from time import monotonic_ns,time_ns
from .recorder import Capture,Scope,SourceInterval,diagnose,M

@dataclass(frozen=True)
class CallbackClock:
    receipt_us:int
    monotonic_ns:int
    sampling_span_ns:int
    def __post_init__(self):
        if any(type(v) is not int or v<0 for v in (self.receipt_us,self.monotonic_ns,self.sampling_span_ns)):
            raise ValueError("invalid local clock sample")
    @classmethod
    def sample(cls,wall=time_ns,mono=monotonic_ns):
        before=mono(); utc=wall(); after=mono()
        if after<before:raise ValueError("monotonic source regressed")
        return cls(utc//1000,before+(after-before)//2,after-before)

def exact_size(v):
    try:d=Decimal(str(v))
    except (InvalidOperation,ValueError,TypeError):return None
    return int(d) if d.is_finite() and d>0 and d==d.to_integral_value() else None

class MdcPairRecorder:
    """Observe binding-scoped raw paired callbacks before legacy filtering.

    Returned payloads are diagnostics only. Unknown/unbound callbacks are
    explicit observations, not assigned guessed scope or market timestamps.
    Logger integration remains a caller responsibility.
    """
    def __init__(self,*,execution_allowed=False):
        if execution_allowed is not False:raise ValueError("READ_ONLY required")
        self.bindings={};self.previous={};self.pair_sequences={};self.seen_scopes=set()
    def bind(self,scope:Scope,*,symbol:str,request_sent_us:int):
        if scope in self.seen_scopes:raise ValueError("duplicate binding: new request identity required")
        if type(request_sent_us) is not int or request_sent_us<0 or not symbol:raise ValueError("invalid binding")
        self.bindings[scope]=(symbol,request_sent_us);self.pair_sequences[scope]=0;self.seen_scopes.add(scope)
    def unbind(self,scope):
        self.bindings.pop(scope,None);self.previous.pop(scope,None);self.pair_sequences.pop(scope,None)
    def observe(self,*,scope:Scope,symbol:str,source_second,clock:CallbackClock,callback_seq:int,
                bid,ask,bid_size,ask_size,market_data_live:bool,feed_conflict:bool=False,
                deadline_us=None,paired_seq=None,bid_past_low=False,ask_past_high=False,broker_error=False):
        if type(callback_seq) is not int or callback_seq<0:raise ValueError("explicit collector sequence required")
        raw=dict(scope=asdict(scope),symbol=symbol,source_second=source_second,
                 source_precision_us=M,clock=asdict(clock),callback_seq=callback_seq,
                 raw_bid=str(bid),raw_ask=str(ask),raw_bid_size=str(bid_size),raw_ask_size=str(ask_size),
                 execution_allowed=False,market_data_live=market_data_live,feed_conflict=feed_conflict,
                 bid_past_low=bid_past_low,ask_past_high=ask_past_high,broker_error=broker_error)
        binding=self.bindings.get(scope)
        if binding is None or binding[0]!=symbol:
            return dict(raw=raw,diagnostic=dict(atomic_source_supported=False,strict_witness=False,
                 reasons=["UNKNOWN_OR_MISMATCHED_SUBSCRIPTION"],warnings=[],latency_evidence="MISSING"))
        expected=self.pair_sequences[scope]+1
        if paired_seq is None:paired_seq=expected # assigned NOW, not reconstructed from archives
        if type(paired_seq) is not int or paired_seq<1:raise ValueError("invalid paired sequence")
        self.pair_sequences[scope]=paired_seq
        source=SourceInterval(source_second*M,M) if type(source_second) is int and source_second>=0 else None
        c=Capture(scope,clock.receipt_us,clock.monotonic_ns,callback_seq,paired_seq,source,binding[1],
                   str(bid),str(ask),exact_size(bid_size),exact_size(ask_size),
                   True,market_data_live is True,feed_conflict is not False or broker_error is not False)
        d=diagnose(c,self.previous.get(scope),deadline_us)
        if clock.sampling_span_ns>1_000_000 or paired_seq!=expected or bid_past_low is not False or ask_past_high is not False:
            d=dict(d);reason=list(d['reasons'])
            if bid_past_low is not False or ask_past_high is not False:reason.append("DISQUALIFIED_BOOK_ATTRIBUTE")
            if clock.sampling_span_ns>1_000_000:reason.append("LOCAL_CLOCK_SAMPLE_UNCERTAIN")
            if paired_seq!=expected and "PAIR_SEQUENCE_DISCONTINUITY" not in reason:reason.append("PAIR_SEQUENCE_DISCONTINUITY")
            d.update(reasons=tuple(reason),atomic_source_supported=False,strict_witness=False)
        self.previous[scope]=c
        return dict(raw=raw,capture=asdict(c),diagnostic=d)
