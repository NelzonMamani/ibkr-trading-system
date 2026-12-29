"""Use MDC's frozen source map and dated receipts, without estimating shares."""
from collections import defaultdict
from datetime import datetime,timezone,timedelta
from math import isfinite
from bisect import bisect_right,insort

SOURCES=('FINVIZ','STOCKANALYSIS')
def band(n):
    return 'STANDARD' if n<=20000000 else 'FLEXIBLE' if n<=50000000 else 'ABOVE_LIMIT'

def radius(display):
    text=str(display).replace(',','').upper()
    if not text or text[-1] not in 'KMB':return 0
    return {'K':1e3,'M':1e6,'B':1e9}[text[-1]]*0.5*10**(-len(text[:-1].partition('.')[2]))

def day(us):
    return datetime.fromtimestamp(us/1e6,timezone.utc).date()

class FloatReceipts:
    def __init__(self):
        self.by_source=defaultdict(list)
        self.actions=defaultdict(set)

    def action(self,symbol,contract,known_us,event_date=None):
        self.actions[symbol,contract].add((known_us,event_date))

    def prior(self,symbol,contract,name,frozen):
        for age in range(1,8):
            date=day(frozen)-timedelta(days=age)
            rows=self.by_source.get((symbol,contract,name,date))
            if not rows:continue
            t,v,width=rows[-1]
            if len(rows)>1 and rows[-2][0]==t and rows[-2][1]!=v:return None,'RECEIPT_CONFLICT'
            if any(known<=frozen and (event is None and known>=t or event is not None and event>=date)
                   for known,event in self.actions[symbol,contract]):
                return None,'ACTION_REVIEW'
            return (v,width),None
        return None,None

    def add(self,r):
        if not r.get('received_utc') or not r.get('shares') or r.get('issue'):return
        t=datetime.fromisoformat(r['received_utc'])
        if t.tzinfo is None:return
        v=float(r['shares'])
        if not isfinite(v) or v<=0:return
        us=round(t.timestamp()*1e6)
        insort(self.by_source[r['symbol'],int(r['con_id']),r['provider'],day(us)],
               (us,v,radius(r.get('display'))))

    def external(self,row):
        for r in row.get('observations',[]):
            if (r.get('provider')=='YAHOO' and r.get('status')=='OK'
                and r.get('scope')=='SYMBOL_ONLY' and r.get('symbol')==row.get('symbol')
                and r.get('con_id')==row.get('con_id')):
                self.add(r)

    def resolve(self,symbol,contract,frozen,cached=None,confirmed=None):
        b,reason=self._resolve(symbol,contract,frozen,cached,confirmed)
        return self.prefer_yahoo(symbol,contract,frozen,b,reason)[:2]

    def prefer_yahoo(self,symbol,contract,frozen,b,reason):
        rows=self.by_source.get((symbol,contract,'YAHOO',day(frozen)),())
        i=bisect_right(rows,(frozen,float('inf')))-1
        if i>=0:
            t,v,_=rows[i]
            if i and rows[i-1][0]==t and rows[i-1][1]!=v:return b,reason,None
            if any(t<=known<=frozen and (date is None or date>=day(t))
                   for known,date in self.actions[symbol,contract]):return b,reason,None
        elif b=='UNKNOWN' or reason in ('SINGLE','PRIOR_SINGLE','PRIOR_PAIR'):
            old,issue=self.prior(symbol,contract,'YAHOO',frozen)
            if not old:return b,reason,None
            v=old[0]
        else:return b,reason,None
        if reason in ('ACTION_REVIEW','INVALID'):return b,reason,None
        if b!=band(v):
            return band(v),'YAHOO_SINGLE' if reason=='NO_SOURCE' else 'YAHOO_CONFLICT',v
        return b,reason,v

    def _resolve(self,symbol,contract,frozen,cached=None,confirmed=None):
        values=[];missing=[];blocked=None;used=False
        for name in SOURCES:
            rows=self.by_source.get((symbol,contract,name,day(frozen)),())
            i=bisect_right(rows,(frozen,float('inf')))-1
            v=(cached or {}).get(name)
            width=0
            if i>=0:
                t,x,width=rows[i]
                if (i and rows[i-1][0]==t and rows[i-1][1]!=x) or (v is not None and v!=x):
                    return 'UNKNOWN','RECEIPT_CONFLICT'
                v=x
            if v is not None:
                if type(v) not in (int,float) or not isfinite(v) or v<=0:return 'UNKNOWN','INVALID'
                values.append((v,width))
            else:missing.append(name)
        if confirmed is not None and (not isfinite(confirmed) or confirmed<=0):return 'UNKNOWN','INVALID'
        if len(values)<2:
            if confirmed is not None:return band(confirmed),'RECORDED'
            for name in missing:
                old,issue=self.prior(symbol,contract,name,frozen)
                if old:
                    values.append(old)
                    used=True
                if issue:blocked=issue
            if blocked:return 'UNKNOWN',blocked
            if not values:return 'UNKNOWN','NO_SOURCE'
            if len(values)==1:
                v,width=values[0]
                if band(v-width)!=band(v+width):return 'UNKNOWN','ROUNDING'
                return band(v),'PRIOR_SINGLE' if used else 'SINGLE'
        lo,hi=sorted(v for v,w in values)
        if band(lo)!=band(hi) or (confirmed is not None and band(confirmed)!=band(lo)):
            return 'UNKNOWN','BAND_CONFLICT'
        if any(band(v-w)!=band(v+w) for v,w in values):return 'UNKNOWN','ROUNDING'
        if used:return band(lo),'PRIOR_PAIR'
        return band(lo),'WITHIN_10_PERCENT' if hi<=lo*1.1 else 'BAND_ONLY'

def apply_float(row):
    e=row['engine1_float']
    if (e['symbol'],e['con_id'])!=(row['symbol'],row.get('con_id')):raise ValueError('float identity')
    base,original=e['cache']._resolve(e['symbol'],e['con_id'],round(row['as_of']*1e6),
                             e.get('cached_float_by_source'),e.get('confirmed'))
    b,why,value=e['cache'].prefer_yahoo(e['symbol'],e['con_id'],round(row['as_of']*1e6),base,original)
    result=dict(row,float_band=b,float_reason=why,allow_one_soft=True,
                yahoo_float=value,float_before_yahoo=base,float_disagreement=why=='YAHOO_CONFLICT')
    if value is not None:result['float_shares']=value
    return result
