"""Intraday earnings price discovery. A quoted or scheduled resumption alone cannot authorize trading."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from .price_reactions import PriceReaction


METHODS = frozenset({"INTRADAY_RELEASE_BREAK", "HALT_REOPEN_BREAK"})
MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class TradeResumption:
    event_id: str
    symbol: str
    con_id: int
    source: str
    halted_at: datetime
    resumed_trading_at: datetime
    observed_at: datetime
    # Feed supplied an actual post-halt trade as distinct from the scheduled time.
    first_trade_price: float


def _aware(t):
    return isinstance(t, datetime) and t.utcoffset() is not None


def _positive(v):
    from math import isfinite
    return type(v) in (float,int) and isfinite(v) and v > 0


def _ceil_minute(t):
    floor=t.replace(second=0,microsecond=0)
    return floor if floor==t else floor+MINUTE


def reaction_bars(method, bars, *, event, resumption, as_of, session_open, session_close):
    """Select the full-minute range after the public event or verified trade resumption."""
    if (method not in METHODS or not all(_aware(t) for t in
            (as_of,session_open,session_close,event.released_at,event.observed_at))
            or not session_open < event.released_at <= event.observed_at <= as_of <= session_close):
        return ()
    start = _ceil_minute(event.observed_at)
    if method == 'HALT_REOPEN_BREAK':
        r=resumption
        if (not isinstance(r,TradeResumption) or not isinstance(r.source,str) or not r.source.strip()
                or (r.event_id,r.symbol,r.con_id)!=(event.event_id,event.symbol,event.con_id)
                or type(r.con_id) is not int or not _positive(r.first_trade_price)
                or not all(_aware(t) for t in (r.halted_at,r.resumed_trading_at,r.observed_at))
                or not session_open <= r.halted_at <= event.released_at <= r.resumed_trading_at <= r.observed_at <= as_of):
            return ()
        if any(b.volume > 0 and b.timestamp >= r.halted_at and b.timestamp + MINUTE <= r.resumed_trading_at for b in bars):
            return ()
        start = _ceil_minute(max(r.observed_at,event.observed_at))
    elif resumption is not None:
        return ()
    selected=tuple(b for b in bars if start <= b.timestamp < as_of)
    if (not 6 <= len(selected) <= 30 or as_of-selected[-1].timestamp >= 2*MINUTE
            or selected[-1].timestamp+MINUTE > as_of
            or any(b.timestamp != start+i*MINUTE or not _positive(b.volume)
                   or not all(_positive(v) for v in (b.open,b.high,b.low,b.close))
                   or b.low > min(b.open,b.close) or b.high < max(b.open,b.close)
                   for i,b in enumerate(selected))):
        return ()
    return selected


def detect(method,bars,*,event,resumption,as_of,previous_close):
    """Caller supplies only reaction_bars from contract-validated RTH trade history."""
    if method not in METHODS or len(bars)<6 or not _positive(previous_close):
        return None
    if method=='HALT_REOPEN_BREAK' and not isinstance(resumption,TradeResumption):
        return None
    initial=bars[:5]
    high=max(b.high for b in initial)
    low=min(b.low for b in initial)
    last=bars[-1]
    if last.volume < median(b.volume for b in initial):
        return None
    origin = resumption.first_trade_price if method=='HALT_REOPEN_BREAK' else bars[0].open
    if (all(b.close <= high for b in bars[5:-1]) and last.close > max(high,origin)
            and last.close > last.open):
        return PriceReaction('SF_RANGE_EXPANSION','XL_RANGE_BREAK',high,low,'LONG')
    if (all(b.close >= low for b in bars[5:-1]) and last.close < min(low,origin)
            and last.close < last.open):
        return PriceReaction('SF_RANGE_EXPANSION','XL_RANGE_BREAK',low,high,'SHORT')
    return None
