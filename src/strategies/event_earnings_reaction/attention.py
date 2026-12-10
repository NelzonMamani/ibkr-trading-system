"""Limited-attention PEAD hypotheses on first completed reaction session, for offline replay."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
METHODS = frozenset({"FRIDAY_RELEASE_UNDERREACTION", "CROWDED_RELEASE_UNDERREACTION",
                     "MARKET_MOVING_DAY_UNDERREACTION"})


@dataclass(frozen=True)
class OtherRelease:
    issuer_id: str
    event_id: str
    released_at: datetime
    known_at: datetime


@dataclass(frozen=True)
class AttentionEvidence:
    con_id: int
    issuer_id: str
    event_id: str
    released_at: datetime
    benchmark_con_id: int
    start: datetime
    end: datetime
    known_at: datetime
    stock_start: float
    stock_end: float
    benchmark_start: float
    benchmark_end: float
    source: str
    other_releases: tuple = ()
    benchmark_symbol: str = ""


def _aware(t):
    return isinstance(t,datetime) and t.utcoffset() is not None


def attention_signal(method,evidence,*,con_id,event_id,released_at,as_of):
    e = evidence
    if (method not in METHODS or not isinstance(e,AttentionEvidence)
            or not all(_aware(t) for t in (released_at,as_of,e.released_at,e.start,e.end,e.known_at))
            or e.con_id != con_id or e.event_id != event_id or e.released_at != released_at
            or not isinstance(e.source,str) or not e.source.strip()
            or not isinstance(e.issuer_id,str) or not e.issuer_id.strip()
            or type(e.benchmark_con_id) is not int or e.benchmark_con_id <= 0 or e.benchmark_con_id==con_id
            or not e.start < released_at < e.end <= e.known_at < as_of
            or released_at-e.start > timedelta(days=5) or e.end-released_at > timedelta(days=5)
            or as_of-e.end > timedelta(days=30)
            or any(type(v) not in (int,float) or not isfinite(v) or v<.000001 or v>1e10
                   for v in (e.stock_start,e.stock_end,e.benchmark_start,e.benchmark_end))):
        return None
    local_start=e.start.astimezone(NY)
    local_end=e.end.astimezone(NY)
    if any(t.hour not in (13,16) or t.minute or t.second or t.microsecond or t.weekday()>4
           for t in (local_start,local_end)):
        return None
    release_date=released_at.astimezone(NY).date()
    if method=="FRIDAY_RELEASE_UNDERREACTION":
        if release_date.weekday()!=4:
            return None
    elif method=="MARKET_MOVING_DAY_UNDERREACTION":
        # Research proxy: a prespecified absolute SPY close-to-close move of 2%.
        # Only the release date itself qualifies, and only after its close.
        if (e.benchmark_symbol != "SPY" or e.benchmark_con_id != 756733
                or release_date != local_end.date()
                or abs(e.benchmark_end - e.benchmark_start) < .02 * e.benchmark_start):
            return None
    else:
        issuers=set()
        event_ids={}
        if not isinstance(e.other_releases,tuple):
            return None
        for other in e.other_releases:
            if (not isinstance(other,OtherRelease) or not _aware(other.released_at)
                    or not _aware(other.known_at) or other.known_at<other.released_at):
                return None
            if (other.known_at>e.known_at or other.released_at.astimezone(NY).date()!=release_date
                    or other.issuer_id==e.issuer_id):
                continue
            if (not isinstance(other.issuer_id,str) or not other.issuer_id.strip()
                    or not isinstance(other.event_id,str) or not other.event_id.strip()
                    or event_ids.setdefault(other.event_id, other.issuer_id)!=other.issuer_id or other.event_id==event_id):
                return None
            issuers.add(other.issuer_id)
        # Prespecified project threshold, excluding the subject and repeat releases.
        if len(issuers)<10:
            return None
    abnormal=e.stock_end/e.stock_start-e.benchmark_end/e.benchmark_start
    # The caller additionally requires matching signed fundamental surprise.
    if method=="MARKET_MOVING_DAY_UNDERREACTION" and abnormal >= 0:
        return None
    if .0001 <= abs(abnormal) <= .02:
        return "LONG" if abnormal>0 else "BEARISH"
    return None
