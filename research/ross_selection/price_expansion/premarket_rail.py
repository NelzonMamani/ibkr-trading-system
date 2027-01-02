"""Receipt-clock premarket range tracker (standalone, research/observation).

Instantiate once per verified instrument/session. The caller supplies exact
session bounds and normalized receipt timestamps. No broker API or trade
admission. All times are integer UTC microseconds. A partial observed range
must never be called the full premarket high/low. Snapshot cutoff is exclusive.
"""
from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True)
class RailSnapshot:
    status: str
    expected_total: int
    expected_completed: int
    covered_completed: int
    missing_completed: int
    conflicting_completed: int
    traded_bars: int
    coverage_complete: bool
    observed_high: float | None
    observed_low: float | None
    knowledge_at_us: int | None

@dataclass(frozen=True)
class _Bar:
    receipt_us: int
    payload: tuple
    # First *observed* disagreement, not a backdated corrupt interval.
    conflict_at_us: int | None = None

class PremarketRail:
    """Explicit expected UTC session, exact 5s or 1m completed trade bars.
    A zero-volume bar confirms its time slot only; its prices are ignored.
    Missing bars remain missing; no inferred coverage from an idle quote.
    Nondecreasing receipt clock is required from the upstream collector.
    """
    def __init__(self,start_us:int,end_us:int,step_us:int):
        if any(type(x) is not int for x in (start_us,end_us,step_us)) or step_us not in (5_000_000,60_000_000):
            raise ValueError('expected UTC integer 5s/1m window')
        if start_us<0 or end_us<=start_us or start_us%step_us or (end_us-start_us)%step_us:
            raise ValueError('misaligned session')
        self.start_us=start_us;self.end_us=end_us;self.step_us=step_us
        self._bars:dict[int,_Bar]={}
        self._last_receipt_us=None

    def add(self,start_us:int,receipt_us:int,volume:float,*,opening=None,high=None,low=None,close=None)->str:
        if type(start_us) is not int or type(receipt_us) is not int or not self.start_us<=start_us<self.end_us or (start_us-self.start_us)%self.step_us:
            raise ValueError('out-of-session/misaligned completed slot')
        if receipt_us<start_us+self.step_us:
            raise ValueError('uncompleted bar')
        if self._last_receipt_us is not None and receipt_us<self._last_receipt_us:
            raise ValueError('out-of-order receipt')
        if type(volume) not in (int,float) or not isfinite(volume) or volume<0:
            raise ValueError('invalid volume')
        if volume:
            prices=(opening,high,low,close)
            if not all(type(x) in (int,float) and isfinite(x) for x in prices) or not 0<low<=min(opening,close)<=max(opening,close)<=high:
                raise ValueError('invalid traded OHLC')
            payload=(*prices,volume)
        else:
            # Zero-volume bars carry no observed traded price; arbitrary
            # stale carry-forward prices are neither levels nor conflicts.
            payload=(None,None,None,None,0)
        self._last_receipt_us=receipt_us
        old=self._bars.get(start_us)
        if old is None:
            self._bars[start_us]=_Bar(receipt_us,payload)
            return 'ACCEPTED'
        if old.conflict_at_us is not None:
            return 'CONFLICT'
        if old.payload==payload:
            return 'DUPLICATE'
        self._bars[start_us]=_Bar(old.receipt_us,old.payload,receipt_us)
        return 'CONFLICT'

    def snapshot(self,as_of_us:int)->RailSnapshot:
        if type(as_of_us) is not int or as_of_us<0:raise ValueError('invalid cutoff')
        total=(self.end_us-self.start_us)//self.step_us
        elapsed=max(0,min(total,(as_of_us-self.start_us)//self.step_us))
        last_end=self.start_us+elapsed*self.step_us
        accepted=[];conflicts=0;latest=None
        for start,b in self._bars.items():
            if start+self.step_us>last_end or b.receipt_us>=as_of_us:
                continue
            if b.conflict_at_us is not None and b.conflict_at_us<as_of_us:
                conflicts+=1
                latest=b.conflict_at_us if latest is None else max(latest,b.conflict_at_us)
                continue
            accepted.append(b.payload)
            latest=b.receipt_us if latest is None else max(latest,b.receipt_us)
        n=len(accepted);missing=elapsed-n-conflicts
        assert missing>=0
        traded=[p for p in accepted if p[4]>0]
        coverage=as_of_us>=self.end_us and n==total and conflicts==0
        high=max((p[1] for p in traded),default=None)
        low=min((p[2] for p in traded),default=None)
        status=('CONFLICT' if conflicts else ('COMPLETE' if traded else 'COMPLETE_NO_TRADES') if coverage else ('PROVISIONAL' if traded else 'NO_PRICE'))
        return RailSnapshot(status,total,elapsed,n,missing,conflicts,len(traded),coverage,high,low,latest)
