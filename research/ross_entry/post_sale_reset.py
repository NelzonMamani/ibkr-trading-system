"""Pure evidence for research on continuation after a settled profitable sale.

This module does not approve an order or change an account's risk state. Caller
must provide receipt-ordered, contract-scoped market evidence and confirmed
primary-strategy P&L. Times are UTC microseconds. Market prices are cents and
risk quantities are integer hundredths of a cent (1/10000 USD). The wider
strategy, quote-depth/fill controls, loss halts and position limits remain
outside this module.
"""

from dataclasses import dataclass, field
import math
from typing import Optional, Sequence


@dataclass(frozen=True)
class Bar:
    end_us: int
    published_us: int
    subscription: int
    contract: int
    session: str
    close: float
    high: float
    low: float


@dataclass(frozen=True)
class Quote:
    received_us: int
    source_us: int
    subscription: int
    contract: int
    session: str
    bid: int
    ask: int


@dataclass(frozen=True)
class SettledPrimarySale:
    """Latest settled primary sale and its scoped realized high-water totals."""
    session: str
    contract: int
    received_us: int
    net: int
    realized: int
    highwater: int


@dataclass(frozen=True)
class ResetEvidence:
    reset_start_us: int
    peak_us: int
    trough_us: int
    peak: float
    trough: float
    recovery: float
    latest_bar_reclaimed: bool
    previous_peak_reclaimed: bool
    risk_room: int
    order_allowed: bool = field(default=False, init=False)


def _integer(x):
    return type(x) is int


def _price(x):
    if type(x) is int:
        return x > 0
    return type(x) is float and math.isfinite(x) and x > 0


def earned_risk_room(realized: int, highwater: int, *, protected_bps: int,
                     budget_bps: int, maximum: int) -> int:
    """Conservative additional risk capacity; never add speculative P&L.

    The fraction of realized gains and the prior high-water profit floor are
    both binding. Return zero if already at/below the floor. Basis points
    (0..10000) avoid rounding differences and protected capital rounds UP.
    No reservation or trading permission follows from a positive result.
    """
    if (not all(_integer(x) for x in (realized, highwater, protected_bps, budget_bps, maximum))
            or not 0 <= protected_bps <= 10000 or not 0 <= budget_bps <= 10000
            or highwater < max(0, realized) or maximum < 0):
        raise ValueError("invalid earned risk inputs")
    if realized <= 0:
        return 0
    floor = (highwater * protected_bps + 9999) // 10000
    return max(0, min(maximum, realized * budget_bps // 10000, realized - floor))


def assess_reset(bars: Sequence[Bar], quote: Quote, previous: SettledPrimarySale, *,
                 now_us: int, session: str, contract: int,
                 min_delay_us: int, max_spread: int,
                 min_recovery: float, protected_bps: int,
                 budget_bps: int, max_risk: int) -> Optional[ResetEvidence]:
    """Eight published 5-second bars with ordered peak, trough and reclaimed bid.

    Return evidence only if the entire reset window followed actual receipt
    of a profitable sale for this contract and trading session and current
    bid/ask remains fresh. Invalid/missing chronology never creates evidence.
    The fixed window is a research convention, not an asserted live edge.
    Caller must independently verify liquidity/depth, scanner state and all
    trading/risk permissions. A positive evidence result cannot allow an order.
    """
    step = 5_000_000
    if (not isinstance(quote, Quote) or not isinstance(previous, SettledPrimarySale)
            or not _integer(now_us) or now_us <= 0
            or not isinstance(session, str) or not session.strip()
            or not _integer(contract) or contract <= 0
            or not _integer(min_delay_us) or min_delay_us < 0
            or not _integer(max_spread) or max_spread <= 0
            or not _price(min_recovery)):
        return None
    if (previous.session != session or previous.contract != contract
            or not all(_integer(x) for x in (previous.contract, previous.received_us,
                                              previous.net, previous.realized, previous.highwater))
            or not 0 < previous.received_us < now_us
            or now_us - previous.received_us < min_delay_us or previous.net <= 0):
        return None
    if (not all(_integer(x) for x in (quote.received_us, quote.source_us,
                                      quote.subscription, quote.contract, quote.bid, quote.ask))
            or quote.subscription <= 0 or quote.contract != contract or quote.session != session
            or not 0 < quote.source_us <= quote.received_us <= now_us
            or now_us - quote.received_us > 500_000 or now_us - quote.source_us > 2_000_000
            or not 0 < quote.bid < quote.ask <= quote.bid + max_spread):
        return None
    if len(bars) != 8:
        return None
    for i, b in enumerate(bars):
        if (not isinstance(b, Bar) or not all(_integer(x) for x in
                (b.subscription, b.contract, b.end_us, b.published_us))
                or b.subscription <= 0 or b.contract != contract or b.session != session
                or not 0 < b.end_us <= b.published_us <= now_us
                or not all(_price(x) for x in (b.close, b.high, b.low))
                or not b.low <= b.close <= b.high):
            return None
        if i and (b.subscription != bars[i - 1].subscription
                  or b.end_us != bars[i - 1].end_us + step
                  or b.published_us <= bars[i - 1].published_us):
            return None
    if bars[0].end_us - step < previous.received_us or now_us - bars[-1].end_us > 7_000_000:
        return None
    peak_i = max(range(6), key=lambda i: (bars[i].high, -i))
    trough_i = min(range(peak_i + 1, 8), key=lambda i: (bars[i].low, i))
    peak = bars[peak_i].high
    trough = bars[trough_i].low
    decline = peak - trough
    if (decline < max(2, quote.ask - quote.bid + 1)
            or quote.bid <= trough or quote.bid < bars[-1].close):
        return None
    recovery = (quote.bid - trough) / decline
    if recovery < min_recovery:
        return None
    try:
        room = earned_risk_room(previous.realized, previous.highwater,
                                protected_bps=protected_bps, budget_bps=budget_bps,
                                maximum=max_risk)
    except ValueError:
        return None
    if room <= 0:
        return None
    return ResetEvidence(bars[0].end_us-step, bars[peak_i].end_us,
                         bars[trough_i].end_us, peak, trough, recovery,
                         quote.bid >= bars[-1].high, quote.bid >= peak, room)
