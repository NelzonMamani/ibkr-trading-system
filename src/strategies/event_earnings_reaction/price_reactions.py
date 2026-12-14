"""One-minute structures after a known earnings release, in the first eligible session.

Caller verifies issuer, release availability, session open, complete bar history
and executable quotes. Gap methods require a session open, not an arbitrary slice.
The two directions share the same geometry in signed returns from the prior close.
VWAP uses bar typical price times share volume, a bar-level approximation.
"""
from dataclasses import dataclass
from math import fsum, isfinite
from statistics import median
from .straddle import implied_bounds


_RULES = {
    "BEYOND_IMPLIED_MOVE": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "FAILED_IMPLIED_MOVE": ("SF_EVENT_REVERSAL", "XL_MEASURED_MOVE"),
    "GAP_DRIVE": ("SF_EARNINGS_REACTION", "XL_MEASURED_MOVE"),
    "OPENING_RANGE": ("SF_OPENING_RANGE_BREAKOUT", "XL_ORB_BREAK"),
    "OPENING_RANGE_RETEST": ("SF_EVENT_CONTINUATION", "XL_RANGE_BREAK"),
    "FIRST_PULLBACK": ("SF_EVENT_CONTINUATION", "XL_MEASURED_MOVE"),
    "GAP_BASE": ("SF_EVENT_CONTINUATION", "XL_RANGE_BREAK"),
    "VWAP_RECLAIM": ("SF_EVENT_CONTINUATION", "XL_MEASURED_MOVE"),
    "VWAP_HOLD": ("SF_EVENT_CONTINUATION", "XL_MEASURED_MOVE"),
    "RANGE_EXPANSION": ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
    "FAILED_GAP": ("SF_EVENT_REVERSAL", "XL_MEASURED_MOVE"),
    "OPENING_TRAP": ("SF_EVENT_REVERSAL", "XL_RANGE_BREAK"),
}
# Separate polarity is necessary for a failed bullish opening gap.
METHODS = frozenset(f"{rule}_{side}" for rule in _RULES for side in ("LONG", "SHORT"))


@dataclass(frozen=True)
class PriceReaction:
    family: str
    trigger: str
    level: float
    stop: float
    direction: str


@dataclass(frozen=True)
class _Bar:
    o: float
    h: float
    l: float
    c: float
    v: float


def _vwap(bars):
    return fsum((b.h+b.l+b.c)/3*b.v for b in bars)/fsum(b.v for b in bars)


def _structure(rule, bars, bounds=None):
    current, previous = bars[-1], bars[-2]
    base = bars[:-1]
    if current.c <= current.o or current.v < median(b.v for b in base[-5:]):
        return None
    if rule in ("BEYOND_IMPLIED_MOVE","FAILED_IMPLIED_MOVE"):
        if not bounds:
            return None
        lower,upper=bounds
        if rule == "BEYOND_IMPLIED_MOVE" and previous.c <= upper < current.c and current.c > previous.h:
            return max(upper,previous.h), min(previous.l,current.l)
        if rule == "FAILED_IMPLIED_MOVE" and previous.c < lower < current.c and current.c > previous.h:
            return max(lower,previous.h), min(previous.l,current.l)
        return None
    gap = bars[0].o
    if rule == "FAILED_GAP":
        # Contrary to the initial gap, cross the prior close on fresh demand.
        if gap <= -.01999999 and previous.c <= 0 < current.c:
            return 0., min(previous.l,current.l)
        return None
    if rule == "OPENING_TRAP":
        if len(bars) < 7:
            return None
        support = min(b.l for b in bars[:5])
        if (previous.l < support and previous.c <= support
                and all(b.l >= support for b in bars[5:-2]) and current.c > support):
            return support, min(previous.l,current.l)
        return None
    if gap < .01999999 or min(b.l for b in bars) <= 0:
        return None
    if rule == "GAP_DRIVE":
        if len(bars) <= 5 and all(b.c > b.o for b in base) and current.c > max(b.h for b in base):
            return max(b.h for b in base), previous.l
    elif rule in ("OPENING_RANGE", "OPENING_RANGE_RETEST"):
        if len(bars) < 6:
            return None
        level = max(b.h for b in bars[:5])
        if rule == "OPENING_RANGE":
            if all(b.c <= level for b in bars[5:-1]) and current.c > level:
                return level,min(b.l for b in bars[:5])
        elif (len(bars)>=8 and any(b.c > level for b in bars[5:-2])
              and previous.l <= level <= previous.c and current.c > previous.h):
            return previous.h, previous.l
    elif rule == "FIRST_PULLBACK":
        # One or two countertrend bars following an unbroken rising impulse.
        j = len(base)-1
        while j > 0 and base[j].c < base[j-1].c:
            j -= 1
        if (j>=1 and 1 <= len(base)-j-1 <= 2 and base[0].c > base[0].o
                and all(b.c > a.c for a,b in zip(base[:j],base[1:j+1]))
                and current.c > previous.h):
            return previous.h, min(b.l for b in base[j+1:])
    elif rule == "GAP_BASE":
        if len(bars) >= 5:
            pause=base[-3:]
            level=max(b.h for b in pause)
            floor=min(b.l for b in pause)
            if level-floor <= .012 and current.c > level and min(b.l for b in pause) >= gap-.005:
                return level,floor
    elif rule in ("VWAP_RECLAIM","VWAP_HOLD"):
        if len(bars)>=4:
            old_vwap, vwap = _vwap(base[:-1]), _vwap(base)
            if rule=="VWAP_RECLAIM" and previous.c <= vwap and current.c > max(vwap,previous.h):
                return max(vwap,previous.h), min(previous.l,current.l)
            if (rule=="VWAP_HOLD" and base[-2].c > old_vwap and previous.l <= vwap <= previous.c
                    and current.c > max(vwap,previous.h)):
                return max(vwap,previous.h), previous.l
    elif rule=="RANGE_EXPANSION" and len(bars)>=5:
        level=max(b.h for b in base[-4:])
        if current.h-current.l >= 1.5*median(b.h-b.l for b in base[-4:]) and current.c > level:
            return level, current.l
    return None


def detect(method,bars,*,previous_close,straddle=None,event=None,as_of=None):
    if (method not in METHODS or type(previous_close) not in (int,float) or not isfinite(previous_close)
            or previous_close <= 0 or len(bars) < 2):
        return None
    rule,side=method.rsplit("_",1)
    sign=1 if side=="LONG" else -1
    normalized=[]
    for b in bars:
        prices=(b.open,b.high,b.low,b.close)
        if (any(type(x) not in (float,int) or not isfinite(x) or x<=0 for x in (*prices,b.volume))
                or b.low>min(b.open,b.close) or b.high<max(b.open,b.close)):
            return None
        o,h,l,c=(sign*(p/previous_close-1) for p in prices)
        normalized.append(_Bar(o,max(h,l),min(h,l),c,b.volume))
    bounds = None
    if rule in ("BEYOND_IMPLIED_MOVE","FAILED_IMPLIED_MOVE"):
        prices = implied_bounds(straddle,event,as_of)
        if prices is None:
            return None
        bounds = sorted(sign*(p/previous_close-1) for p in prices)
    match=_structure(rule,normalized,bounds)
    if match is None or match[1]>=normalized[-1].c:
        return None
    level,stop=(previous_close*(1+sign*x) for x in match)
    return PriceReaction(*_RULES[rule],level,stop,side)
