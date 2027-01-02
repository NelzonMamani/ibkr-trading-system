"""Research only: a recognized pattern starts a bounded watch, never an order.
A subsequent same-scope bid release with observed dwell is the new decision.
No quote gap is interpolated, and the original receipt is never backdated.
"""
from dataclasses import dataclass

@dataclass(frozen=True)
class ReleaseRule:
    hold_us: int
    max_chase_cents: int
    depth_ratio: float=1.0

def releases(quotes, start, until, rail, entry_ask, scope, rule):
    # start is the last actual quote known at original decision.
    since=None; last=None
    for i in range(start+1,len(quotes)):
        q=quotes[i]; u,m,s,sub,b,a,bs,az,ok,_=q
        if u+1>=until:break
        if (s,sub)!=tuple(scope):break
        if not (ok and 0<b<a and 0<=u-m<=2_000_000 and min(bs,az)>=20
                and (i==0 or quotes[i-1][0]!=u)
                and (i+1==len(quotes) or quotes[i+1][0]!=u)):
            since=last=None;continue
        if last is not None and (u-last[0]>1_000_000 or not 0<=m-last[1]<=2_000_000):
            since=None
        last=q
        if b<=rail or a>entry_ask+rule.max_chase_cents or a-b!=1:
            since=None;continue
        if since is None:since=u
        if u-since>=rule.hold_us and bs>=rule.depth_ratio*az:
            yield i
