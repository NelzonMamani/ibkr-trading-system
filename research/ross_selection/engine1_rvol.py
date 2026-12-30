"""Engine 1 only. ADV20 is the preceding twenty completed RTH sessions."""
from decimal import Decimal as D, InvalidOperation
from datetime import datetime
from bisect import bisect_left, bisect_right, insort

LIVE_SCALE = DAILY_SCALE = D(1)

def stamp(s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError("Missing timezone")
    return round(t.timestamp()*1_000_000)

def daily_basis(h, sessions):
    if (len(set(sessions)) != 20 or len(sessions)!=20 or h.get('state')!='COMPLETE'
        or h.get('what')!='TRADES' or h.get('use_rth')!=1 or h.get('bar_size')!='1 day'):
        return None
    dates={}
    ready=stamp(h['ended_utc'])
    for item in h['items']:
        date=item['date']
        if date not in sessions:continue
        if date in dates or item.get('volume') is None:return None
        v=D(str(item['volume']))
        if not v.is_finite() or v<0:return None
        ready=max(ready,stamp(item['received_utc']))
        dates[date]=v
    total=sum(dates.values())
    if len(dates)!=20 or total<=0:return None
    return ready,total*DAILY_SCALE/20

class CumulativeHistory:
    """Index clean live cumulative callbacks by instrument, epoch and stream."""
    def __init__(self):
        self.events={}
        self.confirmed={}
        self.rt={}
        self._peaks={}

    def _insert(self,table,key,row):
        rows=table.setdefault(key,[])
        if not rows or rows[-1]<=row:
            rows.append(row)
        else:
            insort(rows,row)
            self._peaks.pop((table is self.rt,key),None)

    def _latest(self,table,key,start,frozen):
        """Return the last observable callback and whether its cumulative count is coherent."""
        rows=table.get(key,())
        j=bisect_right(rows,(frozen,D('Infinity')))-1
        if j<0 or start is None or rows[j][0]<start:return None,False
        # Compare the entire timestamp group. A repeated higher value cannot erase a conflict.
        t,v=rows[j][:2]
        if rows[bisect_left(rows,(t,))][1]!=v:return rows[j],False
        # Keep a phase-local prefix maximum. Replaying an earlier decision must never
        # compare against later callbacks, even when the whole file has already loaded.
        index=(table is self.rt,key)
        state=self._peaks.get(index)
        if state is None or state[0]!=start:
            state=self._peaks[index]=(start,bisect_left(rows,(start,)),[])
        _,first,peaks=state
        while len(peaks)<=j-first:
            count=rows[first+len(peaks)][1]
            peaks.append(max(peaks[-1],count) if peaks else count)
        return rows[j],v==peaks[j-first]

    def add_rt(self,key,at,market_us,value):
        v=D(str(value))
        if v.is_finite() and v>0 and 0<=at-market_us<=1000000:
            self._insert(self.rt,key,(at,v,market_us))

    def agrees(self,key,start,frozen,receipt,volume):
        row,clean=self._latest(self.rt,key,start,frozen)
        if not clean:return False
        t,v,trade=row
        return trade>=start and v==volume and abs(t-receipt)<=1000000

    def consistent_snapshot(self,key,start,frozen,receipt,volume):
        row,clean=self._latest(self.events,key,start,frozen)
        if row is None:return True  # The subscription can predate the current journal.
        at,v=row
        return clean and volume>=v and (receipt>at or volume==v)

    def confirm(self,key,receipt,raw,frozen):
        # A previous clean selection observed this exact cumulative update.
        k=key,stamp(receipt),D(str(raw))
        self.confirmed[k]=min(frozen,self.confirmed.get(k,frozen))

    def add(self,key,at,value):
        v=D(str(value))
        if v.is_finite() and v>0 and len(key)==4 and all(key):
            self._insert(self.events,key,(at,v))

    def last(self,key,frozen,start):
        row,clean=self._latest(self.events,key,start,frozen)
        return row if clean else None

def evaluate(raw, receipt, frozen, basis, status, live_feed=True, history_status=None, *, history=None, identity=None, session_start=None, adv_cache=None, dates=None):
    """Return observed volume, diagnostic ratio, selectable ratio and reason."""
    if not frozen or not live_feed:return None,None,None,'NO_LIVE'
    missing=raw in (None,'') and not receipt
    if missing and history is not None and status in ('MISSING','NO_LIVE','STALE'):
        prior=history.last(identity,frozen,session_start)
        if prior:
            at,volume=prior
            receipt=datetime.fromtimestamp(at/1e6,__import__('datetime').timezone.utc).isoformat()
            raw=volume
    if raw in (None,'') or not receipt:return None,None,None,'NO_LIVE'
    try:
        volume=D(str(raw))
        at=stamp(receipt)
    except (InvalidOperation,ValueError,TypeError,OverflowError):
        return None,None,None,'INVALID'
    age=frozen-at
    if not volume.is_finite() or volume<0 or age<0 or (session_start is not None and at<session_start):
        return None,None,None,'INVALID'
    valid=status in ('UNCALIBRATED','VERIFIED','PASS') and age<=2_000_000
    if valid and history is not None and identity:
        valid=history.consistent_snapshot(identity,session_start,frozen,at,volume)
    cached=False
    if adv_cache is not None and identity and dates and (history_status in ('NO_HISTORY','INCOMPLETE_ADV20') or
        (history_status in (None,'VERIFIED','UNVERIFIED_UNITS','PASS') and (basis is None or basis[0]>frozen))):
        hit=adv_cache.lookup(*identity[:2],dates,frozen)
        if hit:
            basis=hit
            history_status='VERIFIED'
            cached=True
    if valid and history is not None and identity:
        history.confirm(identity,receipt,raw,frozen)
    try:
        mean=D(str(basis[1])) if basis and basis[0]<=frozen else D(0)
    except InvalidOperation:
        mean=D(0)
    ratio=volume/mean if mean.is_finite() and mean>0 else None
    carried=False
    proven=history is not None and history.confirmed.get((identity,stamp(receipt),volume),frozen)<frozen
    rt_ok=not valid and history is not None and history.agrees(identity,session_start,frozen,at,volume)
    if not valid and (age>2_000_000 or proven or rt_ok or missing) and history is not None and status in (
            'STALE_OR_INVALID','STALE','UNCALIBRATED','VERIFIED','PASS',*(['MISSING','NO_LIVE'] if missing else [])):
        prior=history.last(identity,frozen,session_start)
        # Recorder snapshots have millisecond precision. Never use a future event.
        carried=bool(prior and prior[1]==volume and abs(prior[0]-stamp(receipt))<=1100
                     and stamp(receipt)>=session_start)
    if not (valid or carried):
        reason=history_status if history_status in ('NO_HISTORY','INCOMPLETE_ADV20') else 'STALE_OR_INVALID'
        return None,ratio,None,reason
    if history_status not in (None,'UNVERIFIED_UNITS','VERIFIED','PASS'):
        return volume,ratio,None,history_status
    if ratio is None:return volume,None,None,'NO_ADV20'
    source='X1_PREVIOUSLY_CONFIRMED' if carried and age<=2_000_000 else 'X1_LAST_VALID' if carried else 'X1'
    if missing:source='X1_CALLBACK'
    elif carried and age<=2000000 and not proven:source='X1_RT_CONFIRMED'
    return volume,ratio,ratio,source+('_CACHE' if cached else '')

def apply_rvol(facts, result):
    volume,_,ratio,reason=result
    return dict(facts,volume=float(volume) if volume is not None else None,
                rvol=float(ratio) if ratio is not None else None,
                rvol_reason=reason,allow_one_soft=True)
