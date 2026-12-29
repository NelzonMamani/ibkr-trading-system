"""Diagnostic 10-second expansion detector with an exact five-bar lookback."""
import csv, io, json, statistics, math
from collections import Counter, defaultdict, deque
from .engine1_rvol import stamp


def load_half(event):
    o,h,l,c = map(float,event["ohlc"])
    v = float(event["volume"])
    end = int(event["start"])+5
    at = stamp(event["received_utc"])
    if (not all(math.isfinite(x) for x in (o,h,l,c,v)) or not 0<l<=min(o,c)<=max(o,c)<=h
        or v<0 or end%5 or not 0<=at-end*1000000<=2000000):
        return None
    return end, at, o,h,l,c,v


def review(epoch, raw, pattern_lines):
    """Late or broken 5-second inputs reset only their own series. No imputed prices."""
    old = {}
    for line in pattern_lines:
        c,s,req,step,end,t,state,*_ = json.loads(line)
        if step==10:
            old[(c,s,req,end,stamp(t))]=state
    counts=Counter()
    series=defaultdict(lambda:deque(maxlen=10))
    seen={}
    out=io.StringIO(newline='')
    writer=csv.writer(out)
    writer.writerow("con_id symbol request_id close_epoch decision_us prior_state trigger stop current_volume prior_median execution_allowed".split())
    for line in raw:
        x=json.loads(line)
        if (x.get("kind")!="TRADES_5S" or x.get("connection_epoch")!=epoch
            or x.get("execution_allowed") is not False or x["symbol"] in ("SPY","QQQ")):
            continue
        key=x["con_id"],x["symbol"],x["request_id"]
        buf=series[key]
        try: half=load_half(x)
        except (ValueError,TypeError,KeyError,OverflowError):half=None
        if not half:
            buf.clear()
            counts['invalid_or_late_halves']+=1
            continue
        end,at=half[:2]
        if end<=seen.get(key,0):
            counts['duplicate_or_reversed']+=1
            buf.clear()
            continue
        seen[key]=end
        if buf and (end!=buf[-1][0]+5 or at<buf[-1][1]):
            counts['discontinuity']+=1
            buf.clear()
        buf.append(half)
        if end%10 or len(buf)<10:continue
        bars=[]
        for i in range(0,10,2):
            a,b=buf[i],buf[i+1]
            bars.append((a[2],max(a[3],b[3]),min(a[4],b[4]),b[5],a[6]+b[6]))
        if any(b[4]<=0 for b in bars):continue
        before=old.get((*key,end,at),'NO_REFERENCE')
        counts['five_positive_bars']+=1
        if before=='ZERO_VOLUME':counts['previously_blocked_windows']+=1
        o,h,l,c,v=bars[-1]
        level=max(b[1] for b in bars[:-1])
        typical=statistics.median(b[4] for b in bars[:-1])
        stop=min(b[2] for b in bars[-3:])
        if not (stop<level<c and c>o and h>l and c>=l+.75*(h-l) and v>=1.5*typical):continue
        counts['expansion_observations']+=1
        if before=='ZERO_VOLUME':counts['previously_blocked_expansions']+=1
        writer.writerow((*key,end,at,before,level,stop,v,typical,False))
    return {'expansion79.csv':out.getvalue(),'expansion79_health.json':json.dumps(
        dict(counts=dict(counts),execution_allowed=False,lookback_seconds=50,max_receipt_lag_ms=2000,
             scope='within this segment only',research_only=True),sort_keys=True)}
