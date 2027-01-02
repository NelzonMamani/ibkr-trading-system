"""Receipt-known multi-minute impulse + constructive retracement research.

Uses completed normalized five-second trade bars; idle bars provide time
coverage but no price extrema. No assumption about high/low order within a bar,
and no late or cross-subscription splice. Not an order-admission function.
"""
from dataclasses import dataclass
from math import isfinite
from collections import deque

STEP=5_000_000

@dataclass(frozen=True)
class Shape:
    base_cents:float
    peak_cents:float
    trough_cents:float
    current_close:float
    impulse_bps:float
    retrace:float
    contraction:float
    recent_volume_ratio:float
    peak_end:int
    trough_end:int

class Window:
    def __init__(self,slots=36):
        self.slots=deque(maxlen=slots)
    def push(self,b):
        """b=(end, receipt, shares, request_id, close, high, low); cents."""
        end,received,vol,rid,c,h,l=b
        if (type(end) is not int or type(received) is not int or not 0<=received-end<=10_000_000
            or not all(isinstance(x,(int,float)) and isfinite(x) for x in (vol,c,h,l))
            or not 0<l<=c<=h or not 0<=vol):
            self.slots.clear();return False
        if self.slots:
            p=self.slots[-1]
            if end!=p[0]+STEP or rid!=p[3] or received<=p[1]:
                self.slots.clear()
        self.slots.append(tuple(b))
        return True

    def shape(self,impulse_slots,pullback_slots):
        n=impulse_slots+pullback_slots
        if len(self.slots)<n or pullback_slots<3:return None
        bars=list(self.slots)[-n:]
        impulse=bars[:impulse_slots];pull=bars[impulse_slots:]
        a=[x for x in impulse if x[2]>0];b=[x for x in pull if x[2]>0]
        if len(a)<4 or len(b)<3 or bars[-1][2]<=0 or bars[-2][2]<=0:return None
        # Peak fixed in older window, base strictly earlier than its bar.
        peak=max(a,key=lambda x:x[5]);before=[v for v in a if v[0]<peak[0]]
        if not before:return None
        base=min(v[6] for v in before)
        move=peak[5]-base
        if move<=0:return None
        trough=min(b,key=lambda x:x[6])
        if trough[0]>=bars[-1][0] or max(v[5] for v in b)>peak[5]:return None
        if trough[6]<=base or not trough[6]<bars[-1][4]<peak[5]:return None
        if bars[-1][4]<=bars[-2][4]:return None
        retrace=(peak[5]-trough[6])/move
        older_rate=sum(x[2] for x in impulse)/impulse_slots
        early_pull_rate=sum(x[2] for x in pull[:-2])/(pullback_slots-2)
        recent_rate=sum(x[2] for x in pull[-2:])/2
        return Shape(base,peak[5],trough[6],bars[-1][4],10000*move/base,retrace,
                     early_pull_rate/older_rate, recent_rate/older_rate,peak[0],trough[0])
