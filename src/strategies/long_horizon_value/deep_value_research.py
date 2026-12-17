"""Point-in-time research for the documented deep-value setup family."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
import re

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.intraday_replay import aware_time
from src.strategies.long_horizon_value.contracts.watchlist import normalize_watchlist_symbol
from src.strategies.long_horizon_value.valuation_engine import STRONG_BUY_MOS_THRESHOLD, _exact_number


@dataclass(frozen=True)
class DeepValueReplayCandidate:
    """An offline issuer packet with caller-supplied review conclusions."""

    identity: CandidateIdentity
    issuer_cik: int
    filing_symbol: str
    filing_accession: str
    filing_released_at: datetime
    review_completed_at: datetime
    price_con_id: int
    price_observed_at: datetime
    price: float
    bear_intrinsic_value: float
    base_intrinsic_value: float
    bull_intrinsic_value: float
    balance_sheet_resilient: bool
    catalyst_path_confirmed: bool

    @property
    def symbol(self) -> str:
        return normalize_watchlist_symbol(self.identity.symbol) if isinstance(self.identity, CandidateIdentity) else ""


def observe_deep_value(candidate: DeepValueReplayCandidate, *, assessed_at: datetime) -> dict:
    identity = candidate.identity
    report = {
        "symbol": candidate.symbol,
        "setup_family_id": "DEEP_VALUE_MARGIN_OF_SAFETY",
        "executable": False,
    }

    def rejected(reason):
        return dict(report, status="SIM_DEEP_VALUE_REJECTED", reason=reason)

    if (not isinstance(identity, CandidateIdentity) or not candidate.symbol
            or identity.symbol != candidate.symbol or candidate.filing_symbol != candidate.symbol
            or (identity.sec_type, identity.currency) != ("STK", "USD")
            or type(identity.con_id) is not int or identity.con_id <= 0
            or type(candidate.price_con_id) is not int or candidate.price_con_id != identity.con_id
            or type(candidate.issuer_cik) is not int or candidate.issuer_cik <= 0
            or not isinstance(candidate.filing_accession, str)
            or re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", candidate.filing_accession) is None):
        return rejected("UNVERIFIED_ISSUER_OR_SECURITY")

    released = aware_time(candidate.filing_released_at)
    reviewed = aware_time(candidate.review_completed_at)
    observed = aware_time(candidate.price_observed_at)
    if released is None or reviewed is None or observed is None:
        return rejected("EVIDENCE_UNAVAILABLE_AT_DECISION")
    # Comparing local times with the same tzinfo can ignore their UTC offsets
    # during the repeated hour when daylight saving time ends.
    try:
        release_utc, review_utc, price_utc, decision_utc = (
            stamp.astimezone(timezone.utc)
            for stamp in (released, reviewed, observed, assessed_at)
        )
    except (OverflowError, ValueError):
        return rejected("EVIDENCE_UNAVAILABLE_AT_DECISION")
    if not (release_utc <= review_utc <= decision_utc and release_utc <= price_utc <= decision_utc):
        return rejected("EVIDENCE_UNAVAILABLE_AT_DECISION")
    if candidate.balance_sheet_resilient is not True or candidate.catalyst_path_confirmed is not True:
        return rejected("BALANCE_SHEET_OR_CATALYST_UNVERIFIED")

    price, bear, base, bull = (_exact_number(value) for value in (
        candidate.price, candidate.bear_intrinsic_value, candidate.base_intrinsic_value, candidate.bull_intrinsic_value,
    ))
    if any(value is None for value in (price, bear, base, bull)) or not (price > 0 and 0 < bear <= base <= bull):
        return rejected("INVALID_VALUATION_SCENARIOS_OR_PRICE")

    # Market-price discount to conservative intrinsic value is a different
    # measurement from the legacy weighted preview's upside over price.
    discount = (bear - price) / bear
    try:
        reported_discount = float(discount)
    except OverflowError:
        return rejected("INVALID_VALUATION_SCENARIOS_OR_PRICE")
    return dict(
        report,
        status="SIM_DEEP_VALUE_OBSERVED",
        con_id=identity.con_id,
        issuer_cik=candidate.issuer_cik,
        filing_accession=candidate.filing_accession,
        filing_released_at=released.isoformat(),
        review_completed_at=reviewed.isoformat(),
        price_observed_at=observed.isoformat(),
        assessed_at=assessed_at.isoformat(),
        conservative_intrinsic_value=float(bear),
        price=float(price),
        margin_of_safety=reported_discount,
        meets_discount_threshold=discount >= Fraction(str(STRONG_BUY_MOS_THRESHOLD)),
    )


def observe_deep_value_cohort(
        candidates: list[DeepValueReplayCandidate], *, assessed_at: datetime,
) -> list[dict]:
    """Report one coherent observation per security in the current research cycle."""
    reports = []
    known_packets = {}
    known_contracts = {}
    known_symbols = {}
    conflicts = set()
    for candidate in candidates:
        report = observe_deep_value(candidate, assessed_at=assessed_at)
        if report["status"] != "SIM_DEEP_VALUE_OBSERVED":
            reports.append((None, report))
            continue

        symbol, con_id = report["symbol"], report["con_id"]
        identity = (symbol, con_id)
        if identity in known_packets:
            if known_packets[identity] != candidate:
                conflicts.add(identity)
            continue
        known_packets[identity] = candidate
        reports.append((identity, report))

        for lookup, key in ((known_contracts, con_id), (known_symbols, symbol)):
            previous = lookup.setdefault(key, identity)
            if previous != identity:
                conflicts.update((previous, identity))

    return [
        {"symbol": report["symbol"], "con_id": report["con_id"], "setup_family_id": report["setup_family_id"],
         "status": "SIM_DEEP_VALUE_REJECTED", "reason": "CONFLICTING_ISSUER_RESEARCH", "executable": False}
        if identity in conflicts else report
        for identity, report in reports
    ]
