"""MDC adapter. Normalized 5s rows have C/H/L, not the actual open or WAP.

Price features use the first *observed traded close*, not a fabricated candle
open. Printed VWAP is a quote-stream RTVolume diagnostic, not exchange VWAP.
The source cumulative counter is a coherence check, never a substituted size.
"""
from bisect import bisect_left
from datetime import datetime,timezone
from math import isfinite
from collections import Counter
from .stage import Candle,SECOND,MINUTE,features
STEP=5*SECOND

def bar_row(raw,t):
    if len(raw)!=7:
        return None
    end,receipt,vol,_,close,high,low=raw
    if (not end<=receipt<t or receipt-end>2*SECOND or vol<0 or
            not all(isfinite(v) for v in (vol,close,high,low)) or not 0<low<=close<=high):
        return None
    # First-close proxy is explicitly not the true open. No WAP was retained.
    return Candle(end,receipt,STEP,close,high,low,close,vol,None)


def print_vwap(raw,tt,t,stream,window):
    rows=[]
    seen=set()
    for x in raw[bisect_left(tt,t-window-2*SECOND):bisect_left(tt,t)]:
        if len(x)!=8:continue
        rec,mkt,st,px,n,cum,single,ok=x
        if not (st==stream and single and ok and n>0 and px>0 and t-window<=mkt<=rec<t
                and 0<=rec-mkt<=2*SECOND):continue
        ident=(mkt,px,n,cum)
        if ident in seen:continue
        seen.add(ident);rows.append(x)
    if len(rows)<3:
        return None,None,len(rows)
    # Observed-subset VWAP. Require coherent cum counter for successive prints
    # and adequate span before interpreting it as a stage score.
    vols=sum(z[4] for z in rows)
    linked=sum(b[4] for a,b in zip(rows,rows[1:]) if b[1]>=a[1] and b[5]-a[5]==b[4])
    denom=vols-rows[0][4]
    coherent=linked/denom if denom>0 else 0
    coverage=(rows[-1][1]-rows[0][1])/window
    if coherent<.90 or coverage<.70:
        return None,coherent,len(rows)
    return sum(z[3]*z[4] for z in rows)/vols,coherent,len(rows)


def context(history,brt,prints,prt,t,bid,ask,stream,anchor,end,phase_start):
    j=bisect_left(brt,t)-1
    # No stale candle carries across unsubscribed periods or epoch changes.
    current=None
    for i in range(j,max(-1,j-6),-1):
        if bar_row(history[i],t) and t-history[i][1]<=7*SECOND:
            current=history[i][3];break
    earliest=max(anchor,t-20*MINUTE)
    i=bisect_left(brt,earliest)
    prior=[]
    if current is not None:
        for raw in history[i:j+1]:
            if raw[3]!=current:continue
            b=bar_row(raw,t)
            if b and b.start_us>=anchor:prior.append(b)
    f=features(prior,t,bid,ask,anchor,end,STEP,1)
    # This rolling history cannot certify HOD; inspect actual prefix per
    # symbol/epoch including prior observed sessions for the same date. Do
    # not imply complete session if any missing slots/restarts.
    high=None
    if current is not None:
        for raw in history[bisect_left(brt,anchor):j+1]:
            if raw[0]-STEP<anchor or raw[3]!=current or raw[2]<=0:continue
            b=bar_row(raw,t)
            if b is not None:high=b.h if high is None else max(high,b.h)
    f['dist_observed_session_high_bps']=None if high is None else 10000*(bid-high)/high
    f['minutes_from_phase']=(t-phase_start)/MINUTE
    # Observed prints only; count/coherence included to expose incompleteness.
    for h in (MINUTE,5*MINUTE):
        v,coherent,n=print_vwap(prints,prt,t,stream,h)
        name=str(h//MINUTE)+'m'
        f['observed_print_vwap_'+name+'_distance_bps']=None if v is None else 10000*(bid-v)/v
        f['observed_print_vwap_'+name+'_coherence']=coherent
        f['observed_print_vwap_'+name+'_count']=n
    return f
