"""Receipt-causal RTVolume microstructure evidence (offline engineering research).

An observed size/cumulative equality is an internal consistency test, not
proof of individual trade counts, true market volume completeness, or
aggressor side.  Quote comparisons use strictly earlier receipt to the
reported trade clock; they do not assign an execution side.  Integer-cent
normalized last prices are coarse and can miss subpenny movements.
"""
from bisect import bisect_left,bisect_right
from collections import defaultdict
from dataclasses import dataclass
M=1_000_000


def book_valid(q,i):
    if i<0 or i>=len(q):return False
    u,m,_,_,b,a,bs,az,valid,_=q[i]
    return bool(valid and 0<=u-m<=2*M and 0<b<a and min(bs,az)>0
                and (not i or q[i-1][0]!=u) and (i+1==len(q) or q[i+1][0]!=u))


def book_continuous(q,i):
    return (i>0 and book_valid(q,i-1) and book_valid(q,i)
            and 0<q[i][0]-q[i-1][0]<=M and 0<=q[i][1]-q[i-1][1]<=2*M
            and q[i][2:4]==q[i-1][2:4])


def valid_print(x):
    return bool(x[7] and 0<=x[0]-x[1]<=M and x[3]>0 and x[4]>0 and x[5]>=x[4])


def coherent(a,b):
    return (valid_print(a) and valid_print(b) and a[2]==b[2]
            and 0<b[0]-a[0]<=M and 0<=b[1]-a[1]<=M and b[5]-a[5]==b[4])

@dataclass(frozen=True)
class Match:
    index:int
    scope:tuple
    side:str


def compare_book(q,qt,x):
    """Quote precedes exact reported trade market time, not signing."""
    i=bisect_left(qt,x[1])-1
    if not book_valid(q,i):return None
    z=q[i]
    if not (0<x[1]-z[0]<=500_000 and z[1]<=x[1] and z[2]==x[2]):return None
    # Only exact observed touch counts, not prices outside the NBBO.
    side='ask_touch' if x[3]==z[5] else 'bid_touch' if x[3]==z[4] else 'other'
    return Match(i,tuple(z[2:4]),side)

class TapeWindow:
    def __init__(self,q,trades):
        self.q=q;self.trades=trades;self.qt=[x[0] for x in q];self.tt=[x[0] for x in trades]
        self.match=[compare_book(q,self.qt,x) if valid_print(x) else None for x in trades]
        self.chain=[];self.qchain=[]
        first=0
        for i,x in enumerate(trades):
            if i==0 or not coherent(trades[i-1],x):first=i
            self.chain.append(first)
        first=0
        for i,x in enumerate(q):
            if not book_continuous(q,i):first=i
            self.qchain.append(first)

    def pulse(self,k,window):
        """Consistent reported sequence, actual source windows and strict as-of book.

        Returns None where evidence is missing or cannot show a price lift.
        Start row is only a baseline (no prior size equality for it).
        The latest group minimum vs initial group maximum avoids inventing
        ordering for events with equal market timestamp.
        """
        tr=self.trades; q=self.q;x=tr[k]; t=x[0]+1
        if not valid_print(x) or x[0]-x[1]>500_000:return None
        # Multiple records delivered with one local receipt are ambiguous.
        if (k and tr[k-1][0]==x[0]) or (k+1<len(tr) and tr[k+1][0]==x[0]):return None
        j=bisect_left(self.qt,t)-1
        if not book_valid(q,j):return None
        z=q[j]
        if not (0<t-z[0]<=500_000 and 0<=t-z[1]<=2*M and z[2]==x[2]
                and 100<=z[4]<z[5]<=2000 and z[5]-z[4]==1 and min(z[6:8])>=20):return None
        # Do not count the baseline trade's size; require actual same-stream
        # prior reported cumulative volume equality for every counted size.
        a=max(self.chain[k]+1,bisect_left(self.tt,t-window,0,k+1))
        while a<k and tr[a][1]<t-window:a+=1
        if a>=k:return None
        first=tr[a][1];last=x[1]
        if first>=last or last-first<50_000:return None
        lo_init=max(y[3] for y in tr[a:k+1] if y[1]==first)
        hi_last=min(y[3] for y in tr[a:k+1] if y[1]==last)
        if hi_last-lo_init<1 or hi_last<z[4] or hi_last>z[5]+1:return None
        scope=tuple(z[2:4]); matched=[(tr[i],self.match[i]) for i in range(a,k+1) if self.match[i] and self.match[i].scope==scope]
        ask=[y for y,s in matched if s.side=='ask_touch'];bid=[y for y,s in matched if s.side=='bid_touch']
        av,bv=sum(y[4] for y in ask),sum(y[4] for y in bid)
        touch=len({y[1] for y in ask})>=2 and av>=2*bv and av>0
        i=bisect_left(self.qt,first)-1
        # All evidence from the original prior quote and newly observed
        # quote suffix; require continuity and no bid erosion past baseline.
        lift=False
        if i>=0 and self.qchain[j]<=i and q[i][2:4]==z[2:4] and first-q[i][0]<=500_000:
            low=min(y[4] for y in q[i:j+1]);lift=(z[4]>=q[i][4]+1 and z[5]>=q[i][5] and low>=q[i][4])
        return dict(decision=t,j=j,first_receipt=tr[a][0],last_receipt=x[0],first_market=first,last_market=last,
                    first_price=lo_init,last_price=hi_last,net_lift=hi_last-lo_init,updates=k-a+1,
                    source_span=last-first,volume_delta=x[5]-tr[a-1][5],ask_touch_size=av,bid_touch_size=bv,
                    ask_touch_updates=len(ask),touch=touch,quote_lift=lift,quote_scope=list(scope),
                    quote_anchor_receipt=q[i][0] if i>=0 and self.qchain[j]<=i else None)

    def prior_room(self,pulse):
        """Upper prior quote and tape price known in the OLDER disjoint window.

        Old high must be witnessed in both tape and book under the same
        stream/subscription. No inferred prices or forecast guarantee.
        """
        t=pulse['decision'];j=pulse['j'];scope=self.q[j][2:4]
        ql=bisect_left(self.qt,t-30*M);qh=bisect_left(self.qt,t-2*M,0,j+1)
        # At least 3 source seconds and 5 known distinct valid book receipts.
        ids=[k for k in range(ql,qh) if self.q[k][2:4]==scope and book_valid(self.q,k)]
        if len(ids)<5 or len({self.q[k][1] for k in ids})<3:return None
        lo=bisect_left(self.tt,t-30*M);hi=bisect_left(self.tt,t-2*M)
        prints=[x for x in self.trades[lo:hi] if x[2]==scope[0] and valid_print(x) and t-30*M<=x[1]<t-2*M]
        if len({x[1] for x in prints})<3:return None
        return min(max(self.q[k][4] for k in ids),max(x[3] for x in prints))
