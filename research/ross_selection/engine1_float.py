"""Use MDC's frozen source map and dated receipts, without estimating shares."""
from collections import defaultdict
from datetime import datetime,timezone,timedelta
from math import isfinite
from .engine1_rvol import stamp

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
    def __init__(self, *, require_receipts=False):
        self.by_source = defaultdict(dict)
        self.actions = defaultdict(dict)
        self.require_receipts = require_receipts
        self.guarded = set()

    def action(self, symbol, contract, known_us, event_date=None, *, article=None):
        # A re-fetch of an identified article cannot invalidate a newer sample.
        records = self.actions[symbol, contract]
        key = (article, event_date) if article else (None, event_date, known_us)
        first = min(known_us, records.get(key, (known_us,))[0])
        records[key] = (first, event_date)

    def _visible(self, symbol, contract, name, date, frozen):
        """Use the newest provider observation actually available by the cutoff."""
        records = self.by_source.get((symbol, contract, name, date), {})
        visible = [(received, value, width)
                   for (received, value, width), ready in records.items() if ready <= frozen]
        if not visible:
            return None, None
        received, value, width = max(visible)
        if any(at == received and v != value for at, v, _ in visible):
            return None, 'RECEIPT_CONFLICT'
        # A later cache load must not revive evidence predating a known action.
        for known, event_date in self.actions.get((symbol, contract), {}).values():
            if known > frozen:
                continue
            if event_date is None:
                invalid = known >= received
            else:
                invalid = event_date >= date and (date < day(frozen) or known >= received)
            if invalid:
                return None, 'ACTION_REVIEW'
        return (value, width), None

    def prior(self, symbol, contract, name, frozen):
        for age in range(1, 8):
            date = day(frozen) - timedelta(days=age)
            value, issue = self._visible(symbol, contract, name, date, frozen)
            if value or issue:
                return value, issue
        return None, None

    def add(self, r, *, batch_ready=None):
        if not r.get('received_utc') or not r.get('shares') or r.get('issue'):
            return
        try:
            identity = r['symbol'], int(r['con_id']), r['provider']
            if r.get('cached') or 'available_utc' in r or 'batch_received' in r or batch_ready is not None:
                self.guarded.add(identity)
            received = stamp(r['received_utc'])
            available = stamp(r.get('available_utc', r['received_utc']))
            if available < received:
                return
            ready = max(available, batch_ready) if batch_ready is not None else available
            for key in ('batch_received', 'batch_available'):
                if key in r:
                    ready = max(ready, stamp(r[key]))
            shares = float(r['shares'])
            if not isfinite(shares) or shares <= 0:
                return
            row = received, shares, radius(r.get('display'))
        except (KeyError, ValueError, TypeError, OverflowError):
            return
        # Keep age and availability on different clocks. Identical evidence replayed in
        # several batches is knowable from the earliest usable batch, in any load order.
        records = self.by_source[(*identity, day(received))]
        records[row] = min(ready, records.get(row, ready))

    def external(self, row):
        try:
            ready = max((stamp(row[field]) for field in (
                'batch_received', 'batch_available', 'received_utc', 'available_utc'
            ) if field in row), default=None)
        except (ValueError, TypeError, OverflowError):
            return
        for r in row.get('observations', []):
            if (r.get('provider') == 'YAHOO' and r.get('status') == 'OK'
                    and r.get('scope') == 'SYMBOL_ONLY' and r.get('symbol') == row.get('symbol')
                    and r.get('con_id') == row.get('con_id')):
                self.add(r, batch_ready=ready)

    def resolve(self,symbol,contract,frozen,cached=None,confirmed=None):
        b,reason=self._resolve(symbol,contract,frozen,cached,confirmed)
        return self.prefer_yahoo(symbol,contract,frozen,b,reason)[:2]

    def prefer_yahoo(self,symbol,contract,frozen,b,reason):
        current, issue = self._visible(symbol, contract, 'YAHOO', day(frozen), frozen)
        if issue:
            return b, reason, None
        if current:
            v = current[0]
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
        # Old computed summaries are not independent proof of when an archived
        # provider observation became available. Preserve explicit synthetic inputs
        # only for sources without separate availability clocks outside the replay reader.
        if self.require_receipts:
            cached = None
        if self.require_receipts or any((symbol, contract, key) in self.guarded for key in SOURCES):
            confirmed = None
        for name in SOURCES:
            current, issue = self._visible(symbol, contract, name, day(frozen), frozen)
            if issue:
                return 'UNKNOWN', issue
            v = None if (symbol, contract, name) in self.guarded else (cached or {}).get(name)
            width = 0
            if current:
                if v is not None and v != current[0]:
                    return 'UNKNOWN', 'RECEIPT_CONFLICT'
                v, width = current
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
