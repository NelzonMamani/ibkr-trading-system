"""Exploratory 10s definitions, distinct from the production detector registry."""
from bisect import bisect_left
from math import ceil
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from tools.ross.opportunity_quality import context
from tools.ross.sniper_forecast import features

NY=ZoneInfo('America/New_York')


def candidates(chart,t):
    (o,h,l,c),v,seen=chart[t]
    if not (c>o and v>0 and t+10<=seen<t+12):
        return
    history=[]
    for n in range(1,13):
        item=chart.get(t-10*n)
        if not item or item[2]>seen or item[1]<=0:
            break
        history.append(item[0])
    if not history:
        return
    prev=history[0][3]
    if len(history)>=6:
        high=max(x[1] for x in history[:6])
        low=min(x[2] for x in history[:6])
        if c>high and high-low<=.02*high:
            yield 'RANGE_BREAK_6',high,l
    if len(history)>=10:
        prices=[x[3] for x in reversed(history)]
        ema=sum(prices[:9])/9
        for price in prices[9:]:
            ema+=.2*(price-ema)
        if prev<=ema<c:
            yield 'EMA9_RECLAIM',ema,l
    if len(history)>=4 and all(x[3]<x[0] for x in history[:3]) and history[3][3]>history[3][0] and c>history[0][1]:
        yield 'THREE_BAR_RECOVERY',history[0][1],min(l,*[x[2] for x in history[:3]])
    tm=datetime.fromtimestamp(t,timezone.utc).astimezone(NY)
    opening=int(tm.replace(hour=9,minute=30,second=0,microsecond=0).timestamp())
    if opening+60<=t<opening+1800:
        bars=[chart.get(j) for j in range(opening,t,10)]
        if all(x and x[2]<=seen and x[1]>0 for x in bars):
            line=max(x[0][1] for x in bars[:6])
            if c>line and all(x[0][3]<=line for x in bars[6:]):
                yield 'ORB_FIRST_MINUTE',line,l


def scan(chart,t,books):
    for name,line,low in candidates(chart,t):
        seen=chart[t][2]
        i=bisect_left(books,(seen,))
        if i>=len(books):continue
        now,b,a=books[i][:3]
        stop=ceil(low)-1
        if now>=min(seen+1,t+12) or stop<=0 or b<=stop or b<line:continue
        yield dict(family=name,decision=now,edge=t+10,stop=stop,target=a+2*(a-stop),
                   trigger=line,execution_allowed=False,prefix=features(chart,t,books,i,stop,line),
                   quality_context=context(chart,t,books,i,stop),
                   path8=books[i:bisect_left(books,(now+33,))])
