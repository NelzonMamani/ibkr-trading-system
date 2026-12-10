"""Point-in-time consolidated annual USD statements supplied by the research feed.

Foreign private issuer filings require the same normalized accounting concepts,
USD currency and issuer-level consolidation as domestic filings. Classification,
translation, filing authenticity and ADR share ratios are feed responsibilities.
"""
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
import re
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Statement:
    issuer_cik: int
    accession: str
    period_start: date
    period_end: date
    known_at: datetime
    facts: tuple[tuple[str, float], ...]
    currency: str = 'USD'
    form: str = '10-K'
    consolidated: bool = True


def validated_years(statements, *, issuer_cik, as_of):
    """Choose the latest known version per fiscal period and reject fiscal gaps."""
    if (type(issuer_cik) is not int or issuer_cik <= 0 or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or not isinstance(statements, (list, tuple))):
        return ()
    local_date = as_of.astimezone(ZoneInfo('America/New_York')).date()
    latest = {}
    seen = set()
    time_keys = set()
    for row in statements:
        if (not isinstance(row, Statement) or not isinstance(row.known_at, datetime)
                or row.known_at.utcoffset() is None):
            return ()
        if row.known_at > as_of:
            continue
        if (type(row.issuer_cik) is not int or row.issuer_cik != issuer_cik
                or row.currency != 'USD' or row.form not in ('10-K', '10-K/A', '20-F', '20-F/A', '40-F', '40-F/A')
                or row.consolidated is not True
                or type(row.accession) is not str or not re.fullmatch(r'\d{10}-\d{2}-\d{6}', row.accession)
                or row.accession in seen or type(row.period_start) is not date or type(row.period_end) is not date
                or not 335 <= (row.period_end-row.period_start).days + 1 <= 395
                or row.known_at.astimezone(ZoneInfo('America/New_York')).date() <= row.period_end
                or (row.period_end,row.known_at) in time_keys
                or type(row.facts) is not tuple or not row.facts):
            return ()
        seen.add(row.accession)
        time_keys.add((row.period_end,row.known_at))
        facts = {}
        for pair in row.facts:
            if type(pair) is not tuple or len(pair) != 2:
                return ()
            key, value = pair
            if (type(key) is not str or not key or key in facts or type(value) not in (int,float)
                    or abs(value) > 1e30 or not isfinite(value)):
                return ()
            facts[key] = value
        prior = latest.get(row.period_end)
        if prior and row.period_start != prior[0].period_start:
            return ()
        if prior is None or row.known_at > prior[0].known_at:
            latest[row.period_end] = row, facts
    if not latest or (local_date-max(latest)).days > 550:
        return ()
    ordered = [latest[d] for d in sorted(latest)]
    if any((nxt[0].period_start-prev[0].period_end).days != 1
           for prev,nxt in zip(ordered, ordered[1:])):
        return ()
    return tuple(facts for _,facts in ordered)
