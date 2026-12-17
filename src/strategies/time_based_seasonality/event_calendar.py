"""Known-at event windows for US equity RTH research. Window membership supplies no direction."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


NY = ZoneInfo("America/New_York")
EVENT_VARIANTS = frozenset({"PRE_HOLIDAY", "POST_HOLIDAY", "MONTHLY_EXPIRY_SESSION",
                            "QUARTERLY_EXPIRY_SESSION", "PRE_FOMC_24H", "INDEX_REBALANCE_CLOSE",
                            "PRE_EARNINGS_24H", "PRE_CPI_24H", "POST_CPI_RTH_OPEN",
                            "PRE_PAYROLL_24H", "POST_PAYROLL_RTH_OPEN"})


@dataclass(frozen=True)
class MarketSession:
    day: date
    known_at: datetime
    opens: datetime | None
    closes: datetime | None


@dataclass(frozen=True)
class ScheduledEvent:
    event_id: str
    kind: str
    known_at: datetime
    effective_at: datetime
    source: str
    cancelled: bool = False
    affected_ids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Publication:
    event_id: str
    released_at: datetime
    known_at: datetime
    source: str


@dataclass(frozen=True)
class EventWindow:
    variant: str
    start: datetime
    end: datetime
    event_id: str


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _latest(rows, key, as_of):
    """Select the last publicly known version, rejecting conflicting same-clock records."""
    versions = {}
    for row in rows:
        if not _aware(row.known_at):
            raise ValueError("invalid publication time")
        if row.known_at > as_of:
            continue
        by_time = versions.setdefault(key(row), {})
        if row.known_at in by_time and row != by_time[row.known_at]:
            raise ValueError("conflicting calendar revisions")
        by_time[row.known_at] = row
    return {k: v[max(v)] for k, v in versions.items()}


def event_windows(events, sessions, *, as_of, con_id=None, releases=()):
    """Return active, clipped regular-session intervals (inclusive start, exclusive end).

    Input covers every calendar day between available boundaries, including closed
    days. Expiration dates and index effective times must come from the supplied
    relevant venue/index schedule. Quarterly designates a quarterly-expiration
    receipt and is allowed to coexist with a separate monthly expiration receipt.
    """
    if not _aware(as_of):
        raise ValueError("timezone-aware decision required")
    if con_id is not None and (type(con_id) is not int or con_id <= 0):
        raise ValueError("invalid decision contract ID")
    sessions = tuple(sessions)
    events = tuple(events)
    if not all(isinstance(s, MarketSession) and type(s.day) is date for s in sessions):
        raise ValueError("invalid exchange calendar")
    if not all(isinstance(e, ScheduledEvent) and isinstance(e.event_id, str)
               and e.event_id.strip() for e in events):
        raise ValueError("invalid event identity")
    calendar = _latest(sessions, lambda s: s.day, as_of)
    days = sorted(calendar)
    if days and (days[-1] - days[0]).days + 1 != len(days):
        raise ValueError("incomplete exchange calendar")
    open_days = []
    for day in days:
        s = calendar[day]
        if s.opens is None and s.closes is None:
            continue
        if not (_aware(s.opens) and _aware(s.closes) and s.opens < s.closes
                and s.opens.astimezone(NY).date() == s.closes.astimezone(NY).date() == day):
            raise ValueError("invalid regular session")
        open_days.append(day)
    today = as_of.astimezone(NY).date()
    active = calendar.get(today)
    if not active or not active.opens or not active.opens <= as_of < active.closes:
        return ()
    releases = tuple(releases)
    if not all(isinstance(r, Publication) and _aware(r.released_at) and _aware(r.known_at)
               and r.released_at <= r.known_at and isinstance(r.source, str) and r.source.strip()
               for r in releases):
        raise ValueError("invalid actual publication")
    published = _latest(releases, lambda r: r.event_id, as_of)
    # Validate visible scopes before revision equality can alias bools or floats to integers.
    for event in events:
        if not _aware(event.known_at) or event.known_at > as_of:
            continue
        scope = event.affected_ids
        if (not isinstance(scope, (frozenset, set, tuple, list))
                or any(type(member) is not int or member <= 0 for member in scope)):
            raise ValueError("invalid event contract scope")
    result = []
    for event_id, e in sorted(_latest(events, lambda e: e.event_id, as_of).items()):
        if type(e.cancelled) is not bool or not _aware(e.effective_at) or not isinstance(e.source, str) or not e.source.strip():
            raise ValueError("invalid event receipt")
        if e.cancelled:
            continue
        day = e.effective_at.astimezone(NY).date()
        if day not in calendar or (e.affected_ids and con_id not in e.affected_ids):
            continue
        start, end = active.opens, active.closes
        if e.kind == "EXCHANGE_HOLIDAY":
            if calendar[day].opens is not None:
                continue
            before = max((d for d in open_days if d < day), default=None)
            after = min((d for d in open_days if d > day), default=None)
            if today not in (before, after):
                continue
            variant = "PRE_HOLIDAY" if today == before else "POST_HOLIDAY"
        elif e.kind in ("MONTHLY_EXPIRY", "QUARTERLY_EXPIRY"):
            if today != day:
                continue
            variant = e.kind + "_SESSION"
        elif e.kind == "FOMC_ANNOUNCEMENT":
            start = max(start, e.effective_at.astimezone(timezone.utc) - timedelta(hours=24))
            end = min(end, e.effective_at)
            variant = "PRE_FOMC_24H"
        elif e.kind in ("ISSUER_EARNINGS", "CPI_RELEASE", "PAYROLL_RELEASE"):
            if e.known_at >= e.effective_at or (e.kind == "ISSUER_EARNINGS" and not e.affected_ids):
                continue
            label = {"ISSUER_EARNINGS":"EARNINGS", "CPI_RELEASE":"CPI", "PAYROLL_RELEASE":"PAYROLL"}[e.kind]
            publication = published.get(event_id)
            if as_of < e.effective_at and publication is None:
                start = max(start, e.effective_at.astimezone(timezone.utc) - timedelta(hours=24))
                end = min(end, e.effective_at)
                variant = f"PRE_{label}_24H"
            else:
                if label == "EARNINGS" or publication is None or publication.released_at < e.known_at:
                    continue
                release_day = publication.released_at.astimezone(NY).date()
                if release_day not in calendar:
                    continue
                next_session = next((calendar[d] for d in open_days
                                     if calendar[d].closes > publication.released_at), None)
                if next_session != active:
                    continue
                anchor = max(active.opens, publication.released_at)
                start = max(anchor, publication.known_at)
                end = min(active.closes, anchor + timedelta(minutes=30))
                variant = f"POST_{label}_RTH_OPEN"
        elif e.kind == "INDEX_REBALANCE":
            if not e.affected_ids or today != day or e.effective_at != active.closes:
                continue
            start = max(start, end - timedelta(minutes=30))
            variant = "INDEX_REBALANCE_CLOSE"
        else:
            continue
        start = max(start, e.known_at, active.known_at)
        if start <= as_of < end:
            result.append(EventWindow(variant, start, end, event_id))
    return tuple(result)
