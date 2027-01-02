"""Research-only causal multi-timeframe forecast features.

Inputs use integer microseconds and a single instrument/session/observed event
stream. Candle timestamps describe the *interval end* and available_us is the
receipt/evidence clock, NOT a shifted opening timestamp. Inputs should be
validated before constructing Observations. No trading side effects.
"""
from dataclasses import dataclass
from math import isfinite
from statistics import median

SECOND = 1_000_000
MINUTE = 60 * SECOND


@dataclass(frozen=True)
class Candle:
    end_us: int
    available_us: int
    interval_us: int
    o: float
    h: float
    l: float
    c: float
    # Optional observed EXECUTED volume, never cumulative quote volume
    trades_volume: float | None = None
    trades_notional: float | None = None

    @property
    def start_us(self):
        return self.end_us - self.interval_us

    def valid(self):
        return (self.interval_us > 0 and self.available_us >= self.end_us
                and all(isfinite(v) and v > 0 for v in (self.o, self.h, self.l, self.c))
                and self.l <= min(self.o, self.c) <= max(self.o, self.c) <= self.h)

    def trade_evidence(self):
        return (self.trades_volume is not None and self.trades_notional is not None
                and isfinite(self.trades_volume) and self.trades_volume >= 0
                and isfinite(self.trades_notional) and self.trades_notional >= 0
                and ((self.trades_volume > 0 and self.trades_notional > 0)
                     or (self.trades_volume == 0 and self.trades_notional == 0)))


def complete_rollup(bars, width_us, decision_us, anchor_us=0):
    """Roll a base-period sequence into interval-complete candles only.

    Missing base bars do not become fabricated flat bars. Late delivery is
    not shifted back into the decision timeline. A per-key revision may be
    used at future decisions but never before its availability.
    """
    latest = {}
    for b in bars:
        if (not b.valid() or b.end_us > decision_us
                or b.available_us > decision_us or b.start_us < anchor_us):
            continue
        if width_us % b.interval_us:
            continue
        end = anchor_us + ((b.end_us - anchor_us + width_us - 1) // width_us) * width_us
        if end > decision_us:
            continue
        key = (end, b.end_us, b.interval_us)
        if key not in latest or latest[key].available_us < b.available_us:
            latest[key] = b
    grouped = {}
    for (end, _, step), bar in latest.items():
        grouped.setdefault((end, step), []).append(bar)
    completed = {}
    for (end, step), members in grouped.items():
        members.sort(key=lambda x: x.end_us)
        expected = list(range(end - width_us + step, end + 1, step))
        if [b.end_us for b in members] != expected:
            continue
        priced_members = [b for b in members if b.trades_volume != 0]
        if not priced_members:
            continue
        reliable_volume = all(b.trade_evidence() for b in members)
        candidate = Candle(
            end, max(b.available_us for b in members), width_us,
            priced_members[0].o, max(b.h for b in priced_members), min(b.l for b in priced_members),
            priced_members[-1].c,
            sum(b.trades_volume for b in members) if reliable_volume else None,
            sum(b.trades_notional for b in members) if reliable_volume else None,
        )
        # One source-period series per output; choose finer input if both exist.
        if end not in completed or step < completed[end][0]:
            completed[end] = (step, candidate)
    return [completed[k][1] for k in sorted(completed)]


def contiguous_tail(bars, asof, width, max_age=None):
    """Most recent consecutive completed tail; no forward fills across a gap."""
    if not bars:
        return []
    max_age = width if max_age is None else max_age
    if asof - bars[-1].end_us >= max_age:
        return []
    i = len(bars)-1
    while i and bars[i].end_us-bars[i-1].end_us == width:
        i -= 1
    return bars[i:]


def causal_anchored_vwap(bars, decision_us, session_start_us, base_width):
    """VWAP from true observed trade notional/volume only.

    Reject unavailable bars, gaps and unknown volume. If this tape starts
    mid-session the resulting metric is not falsely called session VWAP.
    """
    latest={}
    for b in bars:
        if (not b.valid() or b.available_us > decision_us or b.end_us > decision_us
                or b.start_us < session_start_us or b.interval_us != base_width):
            continue
        if b.end_us not in latest or latest[b.end_us].available_us < b.available_us:
            latest[b.end_us] = b
    end = session_start_us + ((decision_us-session_start_us)//base_width)*base_width
    expected=range(session_start_us+base_width,end+1,base_width)
    if end <= session_start_us or any(e not in latest or not latest[e].trade_evidence() for e in expected):
        return None
    bv=sum(latest[e].trades_volume for e in expected)
    bn=sum(latest[e].trades_notional for e in expected)
    return bn/bv if bv > 0 else None


def _trend(bars, n):
    tail=bars[-n:]
    if len(tail)<n:
        return None
    normalized=(tail[-1].c-tail[0].o)/tail[0].o
    hi=sum(x.h>y.h for y,x in zip(tail,tail[1:]))/(n-1)
    lo=sum(x.l>y.l for y,x in zip(tail,tail[1:]))/(n-1)
    return normalized,hi,lo


def features(bars, decision_us, bid, ask, session_start_us, session_end_us,
             base_width, tick):
    """Stage coordinates and evidence flags; missing information stays missing."""
    if (not isfinite(bid) or not isfinite(ask) or not 0<bid<ask
            or tick <= 0 or not session_start_us <= decision_us < session_end_us):
        raise ValueError("not an eligible decision")
    candidates=[b for b in bars if b.valid() and b.interval_us == base_width
                and b.available_us <= decision_us and b.end_us <= decision_us
                and b.start_us >= session_start_us]
    latest={}
    for b in candidates:
        if b.end_us not in latest or latest[b.end_us].available_us < b.available_us:
            latest[b.end_us]=b
    closed=[latest[t] for t in sorted(latest)]
    tail=contiguous_tail(closed,decision_us,base_width)
    one=contiguous_tail(complete_rollup(closed,MINUTE,decision_us,session_start_us),decision_us,MINUTE)
    five=contiguous_tail(complete_rollup(closed,5*MINUTE,decision_us,session_start_us),decision_us,5*MINUTE)
    out={
        "minutes_from_anchor":(decision_us-session_start_us)/MINUTE,
        "spread_bps":10_000*(ask-bid)/bid,
        "one_minute_count":len(one),
        "five_minute_count":len(five),
        "base_tail_count":len(tail),
        "trend_1m_3":None,
        "higher_high_1m_3":None,
        "higher_low_1m_3":None,
        "trend_5m_2":None,
        "higher_high_5m_2":None,
        "higher_low_5m_2":None,
        "retention_1m":None,
        "dist_prior_1m_high_bps":None,
        "dist_prior_5m_high_bps":None,
        "dist_observed_session_high_bps":None,
        "observed_session_high_complete":False,
        "vwap_distance_bps":None,
        "atr1m_bps":None,
        "extension_1m_atr":None,
        "window_compression":None,
        "stage": "UNKNOWN",
    }
    for b,n,prefix in [(one,3,"1m_3"),(five,2,"5m_2")]:
        f=_trend(b,n)
        if f is not None:
            for key,value in zip(("trend","higher_high","higher_low"),f):
                out[key+"_"+prefix]=value
    if closed:
        high=max((b.h for b in closed if b.trades_volume != 0),default=None)
        out["dist_observed_session_high_bps"]=10_000*(bid-high)/high if high else None
        out["observed_session_high_complete"]=(closed[0].start_us==session_start_us
                and len(tail)==len(closed))
    vwap=causal_anchored_vwap(closed,decision_us,session_start_us,base_width)
    if vwap is not None:
        out["vwap_distance_bps"]=10_000*(bid-vwap)/vwap
    if one:
        last=one[-1]
        high=last.h
        low=last.l
        out["retention_1m"]=(bid-low)/max(high-low,tick)
        out["dist_prior_1m_high_bps"]=10_000*(bid-high)/high
    if five:
        out["dist_prior_5m_high_bps"]=10_000*(bid-five[-1].h)/five[-1].h
    if len(one)>=3:
        atr=median(max(b.h-b.l,abs(b.h-a.c),abs(b.l-a.c),tick)
                   for a,b in zip(one[-3:],one[-2:]))
        out["atr1m_bps"]=10_000*atr/bid
        out["extension_1m_atr"]=(bid-one[-3].o)/atr
        a,b,c=one[-3:]
        out["window_compression"]=(c.h-c.l)/max(a.h-a.l,b.h-b.l,tick)
        trend=out["trend_1m_3"]
        if trend>0 and out["higher_low_1m_3"]>=0.5:
            if out["extension_1m_atr"]>3 and out["retention_1m"]<0.5:
                out["stage"]="EXHAUSTION_RETEST"
            elif bid>=c.h:
                out["stage"]="BREAKOUT"
            elif out["retention_1m"]>=0.5:
                out["stage"]="SHALLOW_PULLBACK"
            else:
                out["stage"]="DEEP_PULLBACK"
        elif trend<=0 and out["higher_low_1m_3"]==0:
            out["stage"]="WEAK_STRUCTURE"
        else:
            out["stage"]="TRANSITION"
    return out
