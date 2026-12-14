"""Near-ATM preannouncement straddle premium as an equity move reference.

The midpoint premium is a project proxy. It includes time value beyond the
release and is not a forecast of the exact size or direction of the move.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite


@dataclass(frozen=True)
class OptionMark:
    con_id: int
    underlying_id: int
    right: str
    strike: float
    expiry: datetime
    at: datetime
    bid: float
    ask: float
    bid_size: int
    ask_size: int
    currency: str = "USD"
    multiplier: int = 100


@dataclass(frozen=True)
class PreEarningsStraddle:
    event_id: str
    spot: float
    spot_at: datetime
    known_at: datetime
    source: str
    call: OptionMark
    put: OptionMark


def _aware(d):
    return isinstance(d,datetime) and d.utcoffset() is not None


def _price(p):
    return type(p) in (float,int) and isfinite(p) and p>0


def implied_bounds(receipt, event, as_of):
    if (not isinstance(receipt,PreEarningsStraddle) or not _aware(as_of)
            or not _aware(getattr(event,'released_at',None)) or not receipt.event_id
            or receipt.event_id != getattr(event,'event_id',None) or event.released_at > as_of
            or not isinstance(receipt.source,str) or not receipt.source.strip()
            or not _aware(receipt.known_at) or not _aware(receipt.spot_at)
            or not _price(receipt.spot) or not receipt.spot_at <= receipt.known_at < event.released_at
            or event.released_at-receipt.spot_at > timedelta(hours=24)):
        return None
    marks=(receipt.call,receipt.put)
    for m,right in zip(marks,('C','P')):
        if (not isinstance(m,OptionMark) or m.right!=right or m.underlying_id!=event.con_id
                or type(m.con_id) is not int or m.con_id<=0 or m.con_id==event.con_id
                or not _price(m.strike) or not _price(m.bid) or not _price(m.ask)
                or m.bid>m.ask or (m.ask-m.bid)/m.bid>.20 or m.currency!='USD' or m.multiplier!=100
                or type(m.bid_size) is not int or type(m.ask_size) is not int or min(m.bid_size,m.ask_size)<1
                or not _aware(m.at) or not _aware(m.expiry) or not m.at<=receipt.known_at
                or abs(m.at-receipt.spot_at)>timedelta(seconds=5)
                or not as_of < m.expiry <= event.released_at+timedelta(days=10)):
            return None
    c,p=marks
    if (c.expiry!=p.expiry or c.con_id==p.con_id or c.strike!=p.strike
            or abs(c.at-p.at)>timedelta(seconds=5) or abs(c.strike/receipt.spot-1)>.01):
        return None
    premium=(c.bid+c.ask+p.bid+p.ask)/2
    if not 0<premium<receipt.spot:
        return None
    return receipt.spot-premium,receipt.spot+premium
