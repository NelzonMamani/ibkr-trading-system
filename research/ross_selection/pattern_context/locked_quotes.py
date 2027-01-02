"""Offline bounded locked-quote quarantine. Never creates executable quotes.

The caller supplies a same-session predicate, quote validity and the observed
recovery. It owns any outstanding protective stop and order clocks. This
helper never determines fills or authorizes execution.
"""
from typing import NamedTuple

class QuoteDecision(NamedTuple):
    action: str
    lock_start_us: int | None
    recovered_duration_us: int

def _valid(q):
    return (q.valid and 0 <= q.receipt-q.market <= 2_000_000
            and 0 < q.bid < q.ask and min(q.bid_size,q.ask_size) > 0)

def classify_locked_quote(prev, current, stop, limit_us, lock_start_us,
                          *, same_session, previous_valid, current_valid):
    """Return PASS, WAIT, RESUME or REJECT given only observed quote evidence.

    Both quote objects must expose receipt, market, stream, subscription, bid,
    ask, bid_size, ask_size, valid and legacy. WAIT/REJECT are non-executable;
    RESUME is only on an actually observed valid, fresh recovery after a lock.
    No lock may begin or persist at/below the original protective stop. PASS
    means the normal quote validator still decides; it is not a fill signal.
    """
    if not 0 <= limit_us <= 10000:
        raise ValueError("quarantine bound must be between 0 and 10000us")
    if limit_us == 0:
        if lock_start_us is not None:
            raise ValueError("disabled quarantine cannot have a pending lock")
        return QuoteDecision("PASS",None,0)
    lock = (not current.valid and current.legacy
            and current.bid == current.ask and current.bid > stop
            and 0 <= current.receipt-current.market <= 2_000_000
            and min(current.bid_size,current.ask_size) > 0)
    intact = (0 < current.receipt-prev.receipt <= 2_000_000
              and current.market >= prev.market
              and (current.stream,current.subscription)==(prev.stream,prev.subscription)
              and same_session)
    if lock_start_us is not None:
        duration=current.receipt-lock_start_us
        if not intact or duration <= 0 or duration > limit_us:
            return QuoteDecision("REJECT",lock_start_us,0)
        if lock:
            return QuoteDecision("WAIT",lock_start_us,0)
        if not current_valid or not _valid(current):
            return QuoteDecision("REJECT",lock_start_us,0)
        return QuoteDecision("RESUME",None,duration)
    if lock and intact and previous_valid and _valid(prev):
        return QuoteDecision("WAIT",current.receipt,0)
    return QuoteDecision("PASS",None,0)
