"""Ross catalyst policy status semantics."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any
from collections.abc import Mapping
import re
import time
import json
import hashlib
from datetime import datetime, timezone

from src.strategies.ross_momentum.strategy_policy import StockSelectionSpec

from .runtime_safety import normalize_run_mode, validation_override_allowed


ISSUER_EVENT_MAX_AGE_SECONDS = 6 * 60 * 60
ROSS_ISSUER_EVENT_PROFILE = "ross_issuer_event_v10_listing_compliance"
NEXT_SESSION_CONTRACT = "ross_next_session_opening_v1"
PROTECTED_WITNESS_SLOTS = 3  # Independent positive, veto and original-base anchor.


def protected_ross_request(request):
    return bool(request and request.strategy_id == "ross_momentum" and request.query_start_utc is None
                and request.metadata.get("qualification_profile") == ROSS_ISSUER_EVENT_PROFILE
                and request.metadata.get("protected_retention_contract") == NEXT_SESSION_CONTRACT)


def next_session_request_metadata():
    from src.config.config_resolver import get_config
    from src.market_data.session_pct_change import covered_opening_window
    if not (get_config("ROSS_NEXT_SESSION_CATALYST_ENABLED") and get_config("ROSS_ISSUER_QUERY_ENABLED")):
        return {}
    window = covered_opening_window(datetime.fromtimestamp(time.time(), timezone.utc))
    return {"next_session_contract": NEXT_SESSION_CONTRACT, "protected_retention_contract": NEXT_SESSION_CONTRACT,
            "next_session_calendar": window.snapshot() if window else None,
            "publication_lower_bound_resolver": next_session_publication_lower_bound}


def next_session_window(request, now_ts=None):
    from src.config.config_resolver import get_config
    from src.market_data.session_pct_change import covered_opening_window
    if not (protected_ross_request(request) and request.metadata.get("next_session_contract") == NEXT_SESSION_CONTRACT
            and get_config("ROSS_NEXT_SESSION_CATALYST_ENABLED") and get_config("ROSS_ISSUER_QUERY_ENABLED")):
        return None
    window = covered_opening_window(datetime.fromtimestamp(time.time() if now_ts is None else now_ts, timezone.utc))
    if window is None:
        return None
    try:
        if json.dumps(opening_calendar_binding(window.snapshot()), sort_keys=True) != json.dumps(opening_calendar_binding(request.metadata.get("next_session_calendar")), sort_keys=True):
            return None
    except (TypeError, ValueError):
        return None
    return window


def opening_calendar_binding(snapshot):
    """Immutable covered window; current actual phase is revalidated separately."""
    if not isinstance(snapshot, Mapping) or snapshot.get("phase") not in {"PRE", "RTH_OPEN"}:
        raise ValueError("unknown/ineligible observed phase")
    return {key: value for key, value in snapshot.items() if key != "phase"}


def temporal_binding_matches(stored, current):
    try:
        if not isinstance(stored, Mapping) or not isinstance(current, Mapping):
            return False
        left, right = dict(stored), dict(current)
        left['calendar'] = opening_calendar_binding(left['calendar'])
        right['calendar'] = opening_calendar_binding(right['calendar'])
        return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)
    except (TypeError, ValueError, KeyError):
        return False


def next_session_publication_lower_bound(request, *, now_ts):
    window = next_session_window(request, now_ts)
    return window.previous_close.timestamp() if window else None


def fact_binding(item):
    from src.news.evidence_store import fact_version_key
    return hashlib.sha256(json.dumps(fact_version_key(item)).encode()).hexdigest()


def original_publication_verified(item, stamp):
    from email.utils import parsedate_to_datetime
    raw = dict(getattr(item, "raw", {}) or {})
    facts = getattr(item, "timestamp_provenance", None) or raw.get("timestamp_provenance", {})
    try:
        if facts.get("selected_time_basis") != "published":
            return False
        original = str(facts["published_original"])
        try:
            original = parsedate_to_datetime(original)
        except (ValueError, TypeError):
            original = datetime.fromisoformat(original.replace("Z", "+00:00"))
        decoded = datetime.fromisoformat(str(facts["published_utc"]).replace("Z", "+00:00"))
        first_seen = getattr(item, "first_seen_at", None)
        return bool(original.tzinfo and decoded.tzinfo and original.timestamp() == decoded.timestamp() == stamp
                    and (first_seen is None or first_seen.tzinfo is not None and first_seen.timestamp() >= stamp))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def temporal_authority(item, request=None, *, now_ts=None):
    from src.news.evidence_store import publication_stamp, auxiliary_veto_version, original_publication_binding
    stamp = publication_stamp(item)
    now_ts = time.time() if now_ts is None else now_ts
    if (stamp is None or not 0 <= now_ts - stamp or auxiliary_veto_version(item)
            or original_publication_binding(item).get("original_conflict")):
        return None
    if now_ts - stamp <= ISSUER_EVENT_MAX_AGE_SECONDS:
        return {"route": "ordinary_six_hour", "valid_until": stamp + ISSUER_EVENT_MAX_AGE_SECONDS}
    window = next_session_window(request, now_ts)
    if window and window.previous_close.timestamp() <= stamp < window.current_open.timestamp() and original_publication_verified(item, stamp):
        return {"route": "next_session_opening", "contract": NEXT_SESSION_CONTRACT,
                "fact_binding": fact_binding(item), "original_publication": stamp,
                "calendar": window.snapshot(), "valid_until": min(window.opening_end, window.current_close).timestamp()}
    return None


def retained_veto(item):
    return bool(detect_dilution(str(getattr(item, "headline", getattr(item, "title", "")) or ""))
                or getattr(item, "dilution_or_offering", False)
                or str(dict(getattr(item, "raw", {}) or {}).get("catalyst_tag") or "").strip().lower() == "offering")

# Deliberate 27October policy addition, not historical Ross vocabulary. A single
# verified, directly attributed completed event can qualify; syndication counts
# never establish independent confirmation or bypass any event gate.
LISTING_COMPLIANCE_EVENT = "LISTING_COMPLIANCE_REGAINED"
_EXCHANGE = r"(?:the\s+)?(?:Nasdaq(?:\s+Stock\s+Market)?|NYSE(?:\s+American|\s+Arca)?|New\s+York\s+Stock\s+Exchange|American\s+Stock\s+Exchange)"
_LISTING_REQUIREMENT = (rf"{_EXCHANGE}(?:['’]s)?\s+(?:(?:continued\s+)?listing\s+(?:rules?|requirements?|standards?)"
                        r"|(?:minimum\s+)?(?:bid\s+price|stockholders?['’]?\s+equity|shareholders?['’]?\s+equity)\s+(?:listing\s+)?(?:rules?|requirements?|standards?))"
                        r"(?:\s+\d[\w().-]*)?")
_LISTING_COMPLETED = (r"\b(?:(?:has\s+)?(?:regained|restored)|regains|restores)\s+(?:full\s+)?compliance\s+with\s+(?:the\s+)?"
                      + _LISTING_REQUIREMENT)
_LISTING_ASSERTION = re.compile(r"^[\s,.:’'()-]*(?:(?:announces|confirms)\s+(?:that\s+)?(?:it\s+)?)?"
                               + _LISTING_COMPLETED + r"[\s.!]*$", re.I)
_LISTING_UNCERTAIN = re.compile(
    r"\b(?:not|never|no|without|fails?|failed|denies|denied|expects?|expected|may|might|could|would|will|plans?|seeks?|aims?|hopes?|intends?|if|unless|pending|conditional|appeals?|extensions?|deficien\w*|delist\w*|rumou?r|previously|formerly|republish\w*|repost\w*|recap)\b|n['’]t\b|\?", re.I)


def _verified_original_publisher(item):
    """Fail closed: no original-publisher verification authority is wired here.

    Explicit coordination policy: Google transport, publisher names, fixed-feed
    membership/availability and replicated copies are NOT verification. Neither
    cached verified_source flags nor arbitrary raw metadata can mint authority.
    A future verifier requires a separate explicit implementation/review decision.
    Offline positive controls inject a synthetic verifier at this boundary only.
    """
    return False


def _listing_provenance_verified(item, timestamp):
    """Keep original publication intact even with a verified publisher."""
    from email.utils import parsedate_to_datetime
    raw = dict(getattr(item, 'raw', {}) or {})
    times = getattr(item, 'timestamp_provenance', None) or raw.get('timestamp_provenance', {})
    if (not isinstance(times, Mapping) or _verified_original_publisher(item) is not True
            or getattr(item, 'verified_source', None) is False):
        return False
    if times.get('selected_time_basis') != 'published' or not times.get('published_original'):
        return False
    try:
        original = str(times['published_original'])
        try:
            publication = parsedate_to_datetime(original)
        except (TypeError, ValueError):
            publication = datetime.fromisoformat(original.replace('Z', '+00:00'))
        utc = datetime.fromisoformat(str(times['published_utc']).replace('Z', '+00:00'))
        if publication.tzinfo is None or utc.tzinfo is None or publication.timestamp() != timestamp or utc.timestamp() != timestamp:
            return False
        first_seen = getattr(item, 'first_seen_at', None)
        if first_seen is not None and (first_seen.tzinfo is None or first_seen.timestamp() < timestamp):
            return False  # A new wrapper date cannot renew an already-seen event.
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return True


class CatalystStatus(str, Enum):
    CONFIRMED = "CONFIRMED"
    ABSENT = "ABSENT"
    UNKNOWN = "UNKNOWN"
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
    DISABLED_FOR_VALIDATION = "DISABLED_FOR_VALIDATION"


@dataclass(frozen=True)
class CatalystDecision:
    status: CatalystStatus
    satisfied: bool
    reason: str


@dataclass(frozen=True)
class CatalystPolicy:
    require_catalyst: bool
    statuses: tuple[CatalystStatus, ...] = tuple(CatalystStatus)

    @classmethod
    def from_stock_selection(cls, stock_selection: StockSelectionSpec) -> "CatalystPolicy":
        return cls(require_catalyst=bool(stock_selection.require_catalyst))


def assess_catalyst(
    *,
    mode: Any,
    news_enabled: bool,
    news_available: bool,
    confirmed: bool | None,
    validation_bypass_requested: bool = False,
) -> CatalystDecision:
    if confirmed is True:
        return CatalystDecision(CatalystStatus.CONFIRMED, True, "confirmed")
    if confirmed is False and news_available:
        return CatalystDecision(CatalystStatus.ABSENT, False, "absent")
    if validation_override_allowed(mode, validation_bypass_requested):
        return CatalystDecision(
            CatalystStatus.DISABLED_FOR_VALIDATION,
            True,
            "explicit_validation_bypass",
        )
    if not news_enabled:
        return CatalystDecision(CatalystStatus.DATA_UNAVAILABLE, False, "news_disabled")
    if not news_available:
        return CatalystDecision(CatalystStatus.DATA_UNAVAILABLE, False, "news_unavailable")
    return CatalystDecision(CatalystStatus.UNKNOWN, False, "news_unknown")


def log_catalyst_unavailable(symbol: Any, reason: str = "news_unavailable") -> None:
    print(
        "[ROSS][CATALYST][UNKNOWN] "
        f"symbol={str(symbol or 'UNKNOWN').upper()} reason={reason}"
    )


def log_catalyst_validation_bypass(mode: Any, reason: str) -> None:
    print(
        "[ROSS][CATALYST][VALIDATION_BYPASS] "
        f"mode={normalize_run_mode(mode)} reason={reason}"
    )


def log_catalyst_live_not_satisfied(symbol: Any, reason: str) -> None:
    print(
        "[ROSS][CATALYST][LIVE_NOT_SATISFIED] "
        f"symbol={str(symbol or 'UNKNOWN').upper()} reason={reason}"
    )


CATALYST_KEYWORDS = {
    "earnings": "EARNINGS",
    "guidance": "EARNINGS",
    "fda": "FDA",
    "approval": "FDA",
    "contract": "CONTRACT",
    "partnership": "CONTRACT",
    "upgrade": "ANALYST_ACTION",
    "downgrade": "ANALYST_ACTION",
    "initiates": "ANALYST_ACTION",
    "press release": "PRESS_RELEASE",
    "ai": "TECH_CATALYST",
    "artificial intelligence": "TECH_CATALYST",
    "crypto": "CRYPTO_CATALYST",
    "bitcoin": "CRYPTO_CATALYST",
    "ev": "EV_CATALYST",
    "electric vehicle": "EV_CATALYST",
    "battery": "EV_CATALYST",
    "defense": "DEFENSE_CATALYST",
    "military": "DEFENSE_CATALYST",
    "quantum": "TECH_CATALYST",
    "semiconductor": "TECH_CATALYST",
    "gpu": "TECH_CATALYST",
}
# Preserve ordinary forms recognized by the established event vocabulary
# without treating short abbreviations as arbitrary substrings of prose.
CATALYST_KEYWORD_FORMS = {
    "approval": ("approval", "approvals"),
    "contract": ("contract", "contracts", "contracted", "contracting"),
    "partnership": ("partnership", "partnerships"),
    "upgrade": ("upgrade", "upgrades", "upgraded"),
    "downgrade": ("downgrade", "downgrades", "downgraded"),
    "press release": ("press release", "press releases"),
    "crypto": ("crypto", "cryptos", "cryptocurrency", "cryptocurrencies"),
    "bitcoin": ("bitcoin", "bitcoins"),
    "ev": ("ev", "evs"),
    "electric vehicle": ("electric vehicle", "electric vehicles"),
    "semiconductor": ("semiconductor", "semiconductors"),
    "gpu": ("gpu", "gpus"),
}
DILUTION_KEYWORDS = {
    "offering",
    "dilution",
    "s-1",
    "s1",
    "atm",
    "registered direct",
}


def classify_headline(title: str) -> str | None:
    for keyword, label in CATALYST_KEYWORDS.items():
        forms = "|".join(re.escape(value) for value in CATALYST_KEYWORD_FORMS.get(keyword, (keyword,)))
        if re.search(rf"(?<![a-z0-9])(?:{forms})(?![a-z0-9])", title.lower()):
            return label
    if re.search(_LISTING_COMPLETED, title, re.I):
        return LISTING_COMPLIANCE_EVENT
    return None


def _listing_subject_assertion(symbol, title, metadata):
    if not symbol or not re.search(_LISTING_COMPLETED, title, re.I):
        return False
    from src.news.news_fetcher import company_aliases_for_symbol, _compile_symbol_patterns
    text = title.strip()
    match = _compile_symbol_patterns((symbol,))[symbol].match(text)
    ends = [match.end()] if match else []
    aliases = (*company_aliases_for_symbol(symbol, metadata), metadata.get("company_name"))
    for alias in filter(None, aliases):
        words = re.findall(r"[A-Z0-9]+", alias.upper())
        match = re.match(r"[^A-Z0-9]*" + r"[^A-Z0-9]+".join(map(re.escape, words)) + r"(?![A-Z0-9])", text.upper())
        if match:
            ends.append(match.end())
    return bool(ends and _LISTING_ASSERTION.fullmatch(text[max(ends):]))


def detect_dilution(title: str) -> bool:
    text = title.lower()
    # Short financing abbreviations must not match ordinary words (treatment,
    # aftermath, etc.). Keep established longer offering/dilution forms intact.
    return any((re.search(r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])", text)
                if keyword in {"atm", "s1", "s-1"} else keyword in text)
               for keyword in DILUTION_KEYWORDS)


def issuer_event_time_state(item, *, now_ts, request=None):
    """Qualification-time cache boundary, never a replacement publication time."""
    published = getattr(item, 'published_at', None)
    timestamp = (published.timestamp() if published is not None and published.tzinfo is not None
                 else getattr(item, 'published_ts', None))
    if timestamp is None:
        return 'unknown'
    age = now_ts - timestamp
    if protected_ross_request(request):
        authority = temporal_authority(item, request, now_ts=now_ts)
        return json.dumps(authority, sort_keys=True) if authority else 'ineligible'
    return 'future' if age < 0 else 'stale' if age > ISSUER_EVENT_MAX_AGE_SECONDS else 'current'


def _label_venue_consistent(venue, candidate, metadata):
    """Compare a headline venue with supplied listings and optional SMART routing."""
    def normalize(value):
        if not isinstance(value, str):
            return None
        name = " ".join(value.upper().split())
        return "AMEX" if name == "NYSE AMERICAN" else name

    expected = normalize(venue)
    for route in (candidate.exchange if candidate else None, metadata.get("exchange")):
        if route is not None and normalize(route) not in {"SMART", expected}:
            return False
    for primary in (metadata.get("primary_exchange"), metadata.get("primaryExchange")):
        if primary is not None and normalize(primary) != expected:
            return False
    return True


def assess_issuer_event(symbol, item, candidates=(), *, request=None, _retention_attribution=False):
    """Conservative title-clause attribution, not semantic event inference.

    A supplied research/legacy classification is never qualification authority.
    Existing event vocabulary is unchanged. Unknown syntax fails closed.
    """
    from src.news.news_fetcher import company_aliases_for_symbol, symbol_relevance_match, _compile_symbol_patterns, _LEGAL_SUFFIXES
    title = str(getattr(item, 'headline', getattr(item, 'title', '')) or '')
    candidate = next((c for c in candidates if c.normalized_symbol == symbol), None)
    metadata = dict(candidate.metadata) if candidate else {}
    # At selection and restart the requested candidate owns the issuer identity.
    # A cached article cannot introduce a peer as its own qualifying alias.
    # Candidate-free retention still uses the original article's matching facts.
    if candidate is not None:
        metadata['company_name'] = candidate.company_name or metadata.get('company_name')
        metadata['aliases'] = (candidate.aliases, metadata.get('aliases', ()))
    else:
        metadata['company_name'] = getattr(item, 'company_name', None)
        metadata['aliases'] = getattr(item, 'aliases', ())
    published = getattr(item, 'published_at', None)
    timestamp = published.timestamp() if published is not None and published.tzinfo is not None else getattr(item, 'published_ts', None)
    age = time.time() - timestamp if timestamp is not None else None
    kind = classify_headline(title)
    if _listing_subject_assertion(symbol, title, metadata):
        kind = LISTING_COMPLIANCE_EVENT
    result = {'evidence_id': getattr(item, 'evidence_id', None), 'qualified': False,
              'catalyst_type': kind, 'reason': 'issuer_event_attribution_uncertain', 'age_seconds': age}
    if getattr(item, 'source_tier', None) == 'research':
        result['reason'] = 'research_only_evidence'
        return result
    # Feed parsing emits published or updated. A direct claim must not
    # conceal a contradictory raw receipt. Legacy items may omit the field.
    raw = getattr(item, 'raw', {})
    raw_facts = raw.get('timestamp_provenance', {}) if isinstance(raw, Mapping) else None
    for facts in (getattr(item, 'timestamp_provenance', {}), raw_facts):
        if isinstance(facts, Mapping):
            if 'selected_time_basis' not in facts:
                continue
            basis = facts['selected_time_basis']
            if type(basis) is str and basis == 'published':
                continue
            if type(basis) is str and basis == 'updated':
                result['reason'] = 'publication_time_unverified_update_only'
                return result
        result['reason'] = ('listing_compliance_provenance_unverified' if kind == LISTING_COMPLIANCE_EVENT
                            else 'publication_provenance_unverified')
        return result
    authority = temporal_authority(item, request)
    if _retention_attribution:
        from src.news.evidence_store import original_publication_binding
        if (timestamp is None or age is None or age < 0 or not original_publication_verified(item, timestamp)
                or retained_veto(item) or original_publication_binding(item).get("original_conflict")):
            result['reason'] = 'retention_original_fact_unverified_or_veto'
            return result
    elif authority is None:
        result['reason'] = 'missing_future_or_stale_publication_time'
        return result
    if protected_ross_request(request) and not _retention_attribution:
        result['temporal_authority'] = authority
    if symbol_relevance_match(symbol, title=title, summary=str(getattr(item, 'summary', '') or ''), metadata=metadata) is None:
        result['reason'] = 'issuer_match_unverified'
        return result
    if detect_dilution(title):
        result['reason'] = 'dilution_or_offering'
        return result
    # A filing label identifies a document, not its underlying event. An issuer
    # name can itself contain a keyword (e.g. AI), so also check the final denial.
    form_8k = re.search(r'\bform\s+8[-‐‑–]?k\b', title, re.I)
    if kind is None:
        result['reason'] = 'form_8k_without_attributed_event' if form_8k else 'no_catalyst_classification'
        return result
    if re.search(r'\b(prediction|preview|could|might|may|rumou?r|watchlist|speculat\w*)\b|\?', title, re.I):
        result['reason'] = 'event_assertion_uncertain'
        return result
    aliases = company_aliases_for_symbol(symbol, metadata, include_legal_name=True)
    if kind == LISTING_COMPLIANCE_EVENT:
        # Consume the complete supplied legal identity (including suffixes), not
        # an inferred one-word brand or a peer named later in the headline.
        aliases = (*aliases, *filter(None, (metadata.get('company_name'),)))
    ticker = _compile_symbol_patterns((symbol,))[symbol]
    def identity_end(text):
        match = ticker.match(text)
        end = match.end() if match else None
        for alias in aliases:
            words = re.findall(r'[A-Z0-9]+|&', alias.upper())
            if not words:
                continue
            phrase = re.escape(words[0])
            for previous, word in zip(words, words[1:]):
                separator = r'[^A-Z0-9&]*' if '&' in (previous, word) else r'[^A-Z0-9&]+'
                phrase += separator + re.escape(word)
            match = re.match(r'[^A-Z0-9&]*' + phrase + r'\.?(?![A-Z0-9])', text.upper())
            if match:
                end = max(end or 0, match.end())
        return end
    def subject_end(text):
        end = identity_end(text)
        # A display-name abbreviation is not an alias. Require the immediately
        # attached, exact security token AND a specific prefix of the supplied
        # candidate legal name, omitting only corporate/display-class suffixes.
        labelled = re.match(
            r'([A-Za-z0-9][A-Za-z0-9 .,&-]*?)\s+\('
            r'(?:(NASDAQ|NYSE(?:\s+AMERICAN)?|AMEX)\s*:\s*|\$?)'
            + re.escape(symbol) + r'\)', text, re.I | re.ASCII)
        if labelled:
            # Exchange notation is part of the subject only when the supplied
            # venue facts agree and the existing legal-name checks also pass.
            if labelled.group(2) and not _label_venue_consistent(labelled.group(2), candidate, metadata):
                return end
            displayed = re.findall(r'[A-Z0-9]+|&', labelled.group(1).upper())
            authority = candidate.company_name if candidate else metadata.get('company_name')
            supplied = re.findall(r'[A-Z0-9]+|&', str(authority or '').upper())
            omitted = supplied[len(displayed):]
            corporate_tail = omitted[:-1] if omitted and re.fullmatch(r'I{1,3}|IV|V', omitted[-1]) else omitted
            specific = [word for word in displayed if word not in _LEGAL_SUFFIXES | {'THE', 'A', 'AN', '&'}]
            exact = displayed == supplied and len(specific) >= 2
            bounded = (len(displayed) >= 3 and len(specific) >= 2
                       and supplied[:len(displayed)] == displayed
                       and bool(corporate_tail) and all(word in _LEGAL_SUFFIXES for word in corporate_tail))
            if exact or bounded:
                end = max(end or 0, labelled.end())
        return end
    if kind == LISTING_COMPLIANCE_EVENT:
        if not _listing_provenance_verified(item, timestamp):
            result['reason'] = 'listing_compliance_provenance_unverified'
            return result
        if (getattr(item, 'dilution_or_offering', False)
                or _LISTING_UNCERTAIN.search(title)
                or re.search(r'\b(?:financing|private\s+placement|capital\s+raise)\b', title, re.I)):
            result['reason'] = 'listing_compliance_assertion_uncertain_or_excluded'
            return result
        end = identity_end(title.strip())
        if end is None or not _LISTING_ASSERTION.fullmatch(title.strip()[end:]):
            result['reason'] = 'listing_compliance_not_attributed_to_requested_issuer'
            return result
        result.update(qualified=not _retention_attribution, reason='listing_compliance_issuer_event_attributed',
                      confirmation_basis='single_verified_source_assertion_not_independent_confirmation',
                      independent_confirmation_verified=False)
        if _retention_attribution:
            result.update(retention_candidate=True, reason='attributable_original_candidate_not_eligibility')
        return result
    ownership_rejected = False
    earnings_notice = False
    # Clause boundaries prevent a later co-mention from inheriting an event.
    # A leading verified issuer may itself be AS (or contain a boundary word).
    # Protect only that identity span; later clauses still cannot inherit it.
    title = title.strip()
    protected_end = subject_end(title) or 0
    boundaries = [m for m in re.finditer(r';|\s+[—–]\s+|\b(?:while|whereas|versus|alongside|after|but|as)\b', title, re.I)
                  if m.start() >= protected_end]
    clauses = []
    start = 0
    for boundary in boundaries:
        clauses.append(title[start:boundary.start()])
        start = boundary.end()
    clauses.append(title[start:])
    for clause in clauses:
        clause = clause.strip()
        subject_span_end = subject_end(clause)
        if subject_span_end is None:
            continue
        remainder = clause[subject_span_end:]
        # Identity words (e.g. AI Group) cannot supply the asserted event.
        # Classify only the text outside the verified issuer identity span.
        clause_kind = classify_headline(remainder)
        if clause_kind is None:
            continue
        # Multiple coordinated subjects are ambiguous without event binding.
        event = next((m for m in re.finditer(r'\b(?:' + '|'.join(re.escape(form) for keyword in CATALYST_KEYWORDS for form in CATALYST_KEYWORD_FORMS.get(keyword, (keyword,))) + r')\b', remainder, re.I)), None)
        prefix = remainder[:event.start()] if event else remainder
        # Only direct assertions bind the event to this grammatical subject.
        # Unknown syntax (e.g. issuer tracks another company's earnings) fails closed.
        direct = re.match(r"^[\s:,'’()-]*(?:(?:reports?|announces?|raises?|cuts?|receives?|wins?|secures?|launches?|expands?|signs?|posts?|releases?|gets?|obtains?|granted)\b|(?:Q[1-4]\s+)?(?:earnings|guidance|FDA|approval|contract|partnership|AI|GPU|EV|semiconductor)\b)", remainder, re.I)
        asserted = re.match(r"^[\s:,'’()-]*(?:reports?|announces?|raises?|cuts?|receives?|wins?|secures?|launches?|expands?|signs?|posts?|releases?|gets?|obtains?|granted)\b", remainder, re.I)
        nominal_earnings_assertion = re.match(r"^[\s:,'’()-]*(?:Q[1-4]\s+)?(?:earnings|guidance)\s+(?:beats?|miss(?:es)?|rises?|falls?|surges?|tops?|raised|cut)\b", remainder, re.I)
        if not (asserted or nominal_earnings_assertion):
            continue
        if not direct or re.search(r"\b(?:on|about|from|following|amid|rivals?|competitors?)\b|['’]s\s+", prefix, re.I):
            continue
        allowed_prefix = {"report", "reports", "announce", "announces", "raises", "cuts", "receives", "wins", "secures",
                          "launches", "expands", "signs", "posts", "releases", "gets", "obtains", "granted",
                          "its", "a", "an", "the", "new", "major", "record", "quarterly", "annual", "fiscal",
                          "first", "second", "third", "fourth", "quarter", "half", "year", "positive", "strong",
                          "q1", "q2", "q3", "q4", "multi", "million", "billion", "dollar", "supply", "distribution", "manufacturing", "commercial", "government", "definitive", "licensing", "strategic", "collaboration", "purchase", "sales", "service", "services", "long", "term"}
        direct_technology_launch = (clause_kind in {"TECH_CATALYST", "EV_CATALYST", "CRYPTO_CATALYST", "DEFENSE_CATALYST"}
                                    and re.match(r"^[\s:,'’()-]*(?:launches?|expands?)\b", remainder, re.I))
        # A launch of research coverage or a review describes commentary.
        # Its subject's product keywords do not establish an issuer launch.
        if direct_technology_launch and re.search(
            r"\b(?:review|coverage|analysis|investigation)\s+(?:of|into)\b", prefix, re.I
        ):
            continue
        if not direct_technology_launch and any(token not in allowed_prefix and not token.isdigit() for token in re.findall(r"[a-z0-9]+", prefix.lower())):
            continue
        if re.search(r'\b(?:and|with|vs)\b|&', prefix, re.I):
            continue
        # Subject assertions cannot borrow an event explicitly owned by somebody
        # else. Unknown ownership fails closed; reuse the SAME issuer identity
        # matcher rather than inferring company names or trusting stored tags.
        owner_uncertain = False
        tail = remainder[event.end():] if event else ""
        connectors = r"of|by|belonging\s+to|for|at|from|(?:granted|awarded|issued|assigned|licensed|given)(?:\s+(?:exclusively|solely|jointly))?\s+to"
        consumed_owner_end = -1
        for complement in re.finditer(r"\b(?:" + connectors + r")\s+", tail, re.I):
            if complement.start() < consumed_owner_end:
                continue
            owner = tail[complement.end():].strip()
            end = identity_end(owner)
            connector = complement.group(0).strip().lower()
            period_text = r"(?:the\s+)?(?:fiscal\s+)?(?:Q[1-4]|(?:first|second|third|fourth)\s+quarter)(?:\s+(?:of\s+)?20\d{2})?"
            period = clause_kind == "EARNINGS" and re.fullmatch(period_text + r"[\s.!]*", owner, re.I)
            # A complete dated reporting period is not an issuer owner. Validate
            # the entire tail and calendar date; never swallow a trailing rival.
            dated_period = r"(?:(?:fiscal|first|second|third|fourth)\s+)?quarter"
            if connector == "for":
                dated_period += r"|(?:first|second|third|fourth)\s+quarter\s+and\s+six\s+months"
            ended = re.fullmatch(
                r"(?:the\s+)?(?:" + dated_period + r")\s+ended\s+([A-Za-z]+\s+\d{1,2},\s+20\d{2})[.!]?",
                owner, re.I)
            if clause_kind == "EARNINGS" and ended:
                try:
                    datetime.strptime(ended.group(1), "%B %d, %Y")
                    period = True
                except ValueError:
                    pass
            # Explicit product/purpose/value/location syntax is not corporate
            # ownership. Keep this grammar bounded and anchored; unknown names,
            # possessive rivals and appended owners still fail closed.
            ordinary_pattern = (
                r"(?:(?:its\s+)?(?:lead\s+|new\s+)?(?:drug|therapy|treatment|candidate)(?:\s+[A-Z]{1,8}-\d{1,6})?"
                r"|(?:cloud|software|manufacturing|supply|healthcare)\s+services"
                r"|hospitals|clinics|patients|(?:its\s+)?(?:US|U\.S\.|European)\s+(?:plant|facility)"
                r"|\$\d+(?:\.\d+)?\s+(?:million|billion))[.!]?")
            ordinary = connector in {"for", "at", "from"} and re.fullmatch(ordinary_pattern, owner, re.I)

            if end is not None:
                consumed_owner_end = complement.end() + end
                # A recognised company followed by 'its rival', a possessive,
                # or another unknown complement is not proof of event ownership.
                suffix = owner[end:]
                same_owner_tail = re.fullmatch(r"[\s,.!]*", suffix)
                same_owner_period = clause_kind == "EARNINGS" and re.fullmatch(
                    r"[\s,]*(?:for|in)\s+" + period_text + r"[\s.!]*", suffix, re.I)
                same_owner_ordinary = re.fullmatch(
                    r"[\s,]*(?:for|at|from)\s+" + ordinary_pattern, suffix, re.I)
                if not same_owner_tail and not same_owner_period and not same_owner_ordinary:
                    owner_uncertain = True
                    break
            elif period or ordinary:
                consumed_owner_end = len(tail)
            else:
                owner_uncertain = True
                break
        if owner_uncertain:
            ownership_rejected = True
            continue
        # A call, transcript or release schedule is not reported performance.
        # Keep scanning for a separate, directly attributed results clause.
        if event and event.group().lower() == "earnings" and re.match(
                r"[\s-]+(?:(?:conference[\s-]+)?(?:call|webcast|transcript|replay)|calendar|"
                r"(?:(?:release|presentation|announcement)[\s-]+)?(?:date|schedule|timing))\b", tail, re.I):
            earnings_notice = True
            continue
        result.update(qualified=not _retention_attribution, catalyst_type=clause_kind, reason='issuer_subject_event_attributed')
        if _retention_attribution:
            result.update(retention_candidate=True, reason='attributable_original_candidate_not_eligibility')
        return result
    if ownership_rejected:
        result['reason'] = 'event_ownership_uncertain_or_other_issuer'
    elif earnings_notice:
        result['reason'] = 'earnings_schedule_or_call_without_results'
    elif form_8k:
        result['reason'] = 'form_8k_without_attributed_event'
    else:
        result['reason'] = 'event_not_attributed_to_requested_issuer'
    return result


def select_qualification_evidence(items, request):
    """Default: latest plus one veto-first witness; opt-in: N+3 protected facts.

    Re-evaluated from text/time/provenance on every store/read/merge. Neither
    stored flags nor a larger arbitrary article cap confer qualification.
    Closed-period candidates are data only and never report qualified=True.
    """
    display_limit = int(request.metadata['presentation_limit'])
    if protected_ross_request(request):
        from src.news.evidence_store import (coalesce_original_publications, publication_facts,
                                            publication_stamp, fact_version_key, original_publication_binding)
        versions = coalesce_original_publications(items, veto_predicate=retained_veto, contract=NEXT_SESSION_CONTRACT)
        def order(item):
            stamp = publication_stamp(item)
            return (stamp if stamp is not None else float('-inf'), fact_version_key(item))
        bases = sorted(publication_facts(versions), key=order, reverse=True)
        selected = bases[:display_limit]
        positives = [item for item in bases if not retained_veto(item)
                     and assess_issuer_event(getattr(item, 'symbol', ''), item, request=request)['qualified']]
        if not positives:
            positives = [item for item in bases if assess_issuer_event(getattr(item, 'symbol', ''), item,
                request=request, _retention_attribution=True).get('retention_candidate')]
        vetoes = [item for item in versions if retained_veto(item)]
        positive = max(positives, key=order) if positives else None
        veto = min(vetoes, key=order) if vetoes else None
        anchor = next((base for base in bases if veto is not None and
                       original_publication_binding(base).get('anchor') == original_publication_binding(veto).get('anchor')), None)
        for item in (positive, veto, anchor):
            if item is not None and fact_version_key(item) not in {fact_version_key(row) for row in selected}:
                selected.append(item)
        return selected
    latest = []
    witness = None
    witness_rank = (-1, -1.0)
    def stamp(item):
        pub = getattr(item, 'published_at', None)
        return pub.timestamp() if pub is not None else float(getattr(item, 'published_ts', 0))
    def key(item):
        return getattr(item, 'evidence_id', None) or (getattr(item, 'title', ''), getattr(item, 'source', ''), getattr(item, 'url', ''))
    for item in items:
        if key(item) not in {key(x) for x in latest}:
            latest.append(item)
            latest.sort(key=stamp, reverse=True)
            del latest[display_limit:]
        symbol = getattr(item, 'symbol', '')
        decision = assess_issuer_event(symbol, item)
        age = time.time() - stamp(item)
        veto = (getattr(item, 'source_tier', None) != 'research' and 0 <= age <= ISSUER_EVENT_MAX_AGE_SECONDS and detect_dilution(str(getattr(item, 'headline', getattr(item, 'title', '')))))
        rank = (2 if veto else 1 if decision['qualified'] else 0, stamp(item))
        if rank[0] and rank > witness_rank:
            witness, witness_rank = item, rank
    if witness is not None and key(witness) not in {key(x) for x in latest}:
        latest.append(witness)
    return latest


def unresolved_issuer_news(headlines_by_symbol, request):
    """Fallback only for bounded cohorts not already resolved by Ross policy.

    The adapter calls this after complete primary exploration. Source coverage
    stays separate from acquisition and this never turns generic news positive.
    """
    unresolved = []
    for symbol, items in headlines_by_symbol.items():
        positive = any(assess_issuer_event(symbol, item, request=request)['qualified'] for item in items)
        veto = any(0 <= time.time() - item.published_ts <= request.freshness_seconds
                   and detect_dilution(item.title) for item in items)
        if not positive and not veto:
            unresolved.append(symbol)
    return unresolved
