"""Receipt-clocked setup context for offline trading research.

No order API or future labels. OHLCV is aggregated trade evidence: signed
activity and typical-price VWAP here are explicitly proxies, not aggressor-side
or exact session VWAP measurements. Prices must come from the same subscription.
"""
from dataclasses import dataclass
from math import isfinite
from statistics import mean, median
from collections import deque

SECOND=1_000_000


@dataclass(frozen=True)
class TradeHalf:
    start:int
    received:int
    opening:float
    high:float
    low:float
    close:float
    volume:float
    phase:str

    @property
    def end(self): return (self.start+5)*SECOND

    def validate(self):
        values=(self.opening,self.high,self.low,self.close,self.volume)
        return (type(self.start) is int and self.start>0 and self.start%5==0
                and type(self.received) is int and self.end<=self.received<self.end+10*SECOND
                and self.phase in ('PRE','RTH','AH')
                and all(type(v) in (int,float) and isfinite(v) for v in values)
                and 0<self.low<=min(self.opening,self.close)<=max(self.opening,self.close)<=self.high
                and 0<=self.volume<1e15 and self.volume==int(self.volume))


def bps(a,b):
    return (a/b-1)*10_000 if b>0 else None


def _ratio(a,b): return a/b if b>0 else None


class CausalTradeContext:
    """Single bound receipt stream; reject revisions, reset on real gaps."""
    execution_allowed=False

    def __init__(self):
        self.rows=deque(maxlen=120)
        self.last=None
        self.conflict=False

    def push(self,row):
        if self.conflict or not isinstance(row,TradeHalf) or not row.validate():
            return False
        if self.last and (row.start<=self.last.start or row.received<self.last.received):
            if row==self.last:
                return False
            self.conflict=True
            self.rows.clear()
            return False
        if self.last and (row.phase!=self.last.phase or row.start!=self.last.start+5):
            self.rows.clear()
        self.rows.append(row)
        self.last=row
        return True

    def features(self,decision,bar_end):
        """Return actual as-of evidence; no earlier signal invented for old bars."""
        if (self.conflict or not self.rows or type(decision) is not int or type(bar_end) is not int
                or self.last.received>decision or self.last.end!=bar_end
                or not bar_end<=decision<bar_end+10*SECOND):
            return None
        rows=tuple(self.rows)
        out={'covered_slots':len(rows),'lag_ms':(decision-bar_end)/1000,
             'last_slot_idle':self.last.volume==0,'phase':self.last.phase}
        for seconds in (10,30,60,120):
            n=seconds//5
            if len(rows)<n:
                for name in ('return_bps','range_bps','volume','green_volume_fraction','close_location','efficiency','vwap_proxy_bps'):
                    out[f'{name}_{seconds}']=None
                continue
            slots=rows[-n:]
            active=[x for x in slots if x.volume]
            volume=sum(x.volume for x in slots)
            out[f'volume_{seconds}']=volume
            if not active:
                for name in ('return_bps','range_bps','green_volume_fraction','close_location','efficiency','vwap_proxy_bps'):
                    out[f'{name}_{seconds}']=None
                continue
            start,close=active[0].opening,active[-1].close
            high=max(x.high for x in active);low=min(x.low for x in active)
            travel=abs(active[0].close-start)+sum(abs(b.close-a.close) for a,b in zip(active,active[1:]))
            typical=sum((x.high+x.low+x.close)/3*x.volume for x in active)/volume
            out.update({f'return_bps_{seconds}':bps(close,start),f'range_bps_{seconds}':bps(high,low),
                        f'green_volume_fraction_{seconds}':sum(x.volume for x in active if x.close>x.opening)/volume,
                        f'close_location_{seconds}':(close-low)/(high-low) if high>low else .5,
                        f'efficiency_{seconds}':(close-start)/travel if travel else 0.,
                        f'vwap_proxy_bps_{seconds}':bps(close,typical)})
        if len(rows)>=12:
            previous=sum(x.volume for x in rows[-12:-2])
            out['volume_ratio_10_to_50']=_ratio(5*sum(x.volume for x in rows[-2:]),previous)
            out['volume_ratio_30_to_30']=_ratio(sum(x.volume for x in rows[-6:]),sum(x.volume for x in rows[-12:-6]))
            current=[x for x in rows[-2:] if x.volume]
            prior=[x for x in rows[-12:-2] if x.volume]
            if current and prior:
                price=current[-1].close
                high=max(x.high for x in prior);low=min(x.low for x in prior)
                out['prior_high_distance_bps']=bps(price,high)
                out['prior_low_distance_bps']=bps(price,low)
                out['prior_range_bps']=bps(high,low)
                out['current_vs_prior_range']=_ratio(max(x.high for x in current)-min(x.low for x in current),
                    median(x.high-x.low for x in prior))
        if (out['return_bps_10'] is not None and len(rows)>=4):
            old=[x for x in rows[-4:-2] if x.volume]
            if old:
                out['acceleration_bps']=out['return_bps_10']-bps(old[-1].close,old[0].opening)
        return out
