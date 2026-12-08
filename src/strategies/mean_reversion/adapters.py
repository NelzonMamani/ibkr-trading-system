"""Adapters for wiring Mean Reversion policy into system contracts."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import math
import os
from typing import Iterable, Optional
from uuid import uuid4

from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent as ModelTradeIntent
from src.regime.contracts import RegimeSnapshot
from src.scanner.result_models import CandidateMetrics
from src.market_data.session_pct_change import normalize_session_label, resolve_market_session_context
from src.config.config_resolver import get_config
from src.domain.quote_freshness import evidence_rejection, quote_evidence
from src.strategies.mean_reversion.mean_reversion_strategy_policy import (
    MarketRegimeFacts,
    PolicyDecision,
    ScannerFacts,
    quote_spread_consistent,
)
from src.strategies.strategy_contracts import (
    Direction,
    StrategyDecision,
    TradeIntent as StrategyTradeIntent,
    DecisionType,
    TimeInForcePolicy,
)
from src.utils.time_utils import to_ny_time


def _safe_float(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _coalesce(*values: Optional[float]) -> Optional[float]:
    for value in values:
        if value is None:
            continue
        return value
    return None


def _parse_timestamp(timestamp_utc: datetime | str | None) -> Optional[datetime]:
    if not timestamp_utc:
        return None
    try:
        parsed = timestamp_utc if isinstance(timestamp_utc, datetime) else datetime.fromisoformat(timestamp_utc)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _minutes_since_open(timestamp_utc: str | None) -> Optional[int]:
    parsed = _parse_timestamp(timestamp_utc)
    if parsed is None:
        return None
    ny_time = to_ny_time(parsed)
    session_open = ny_time.replace(
        hour=9,
        minute=30,
        second=0,
        microsecond=0,
    )
    if ny_time < session_open:
        return None
    delta = ny_time - session_open
    return int(delta.total_seconds() // 60)


def _valid_quality_flags(flags: object) -> bool:
    return flags is None or (
        isinstance(flags, (list, tuple, set, frozenset))
        and all(isinstance(flag, str) for flag in flags)
    )


def _valid_quote_time(evidence: object, assessed: datetime | None) -> bool:
    return (
        assessed is not None
        and isinstance(evidence, Mapping)
        and _valid_quality_flags(evidence.get("rejection_flags"))
        and evidence_rejection(evidence, now=assessed) is None
    )


def _valid_snapshot_receipts(snapshot: MarketSnapshot, acquired_at: datetime, market_time: datetime) -> bool:
    started_at = _parse_timestamp(snapshot.request_started_at_utc)
    if snapshot.request_started_at_utc is not None and started_at is None:
        return False
    completed_at = (acquired_at if snapshot.request_completed_at_utc is None
                    else _parse_timestamp(snapshot.request_completed_at_utc))
    if (completed_at is None or not market_time <= completed_at <= acquired_at
            or (started_at is not None and started_at > completed_at)
            or not isinstance(snapshot.field_received_at_utc, Mapping)):
        return False
    receipts = [value for value in (snapshot.snapshot_completed_at_utc, snapshot.received_at_utc,
                                    snapshot.market_data_type_received_at_utc) if value is not None]
    receipts.extend(snapshot.field_received_at_utc.values())
    for value in receipts:
        stamp = _parse_timestamp(value)
        if stamp is None or stamp > completed_at or (started_at is not None and stamp < started_at):
            return False
    return True


def build_scanner_facts(
    candidate: CandidateMetrics,
    snapshot: MarketSnapshot | None,
    *,
    timestamp_utc: str | None = None,
    session_label: str | None = None,
) -> ScannerFacts:
    errors: list[str] = []
    quality_flags = getattr(candidate, "data_quality_flags", None)
    integrity_flags = getattr(candidate, "data_integrity_flags", None)
    if not _valid_quality_flags(quality_flags):
        errors.append("INVALID_CANDIDATE_QUALITY_FLAGS")
    if not _valid_quality_flags(integrity_flags):
        errors.append("INVALID_CANDIDATE_INTEGRITY_FLAGS")
    # A supplied snapshot owns its entire quote. Never hide a bad/missing field
    # by falling through to a different acquisition's candidate price.
    quote = snapshot if snapshot is not None else candidate
    last = _safe_float(getattr(quote, "last" if snapshot is not None else "last_price", None))
    bid = _safe_float(getattr(quote, "bid", None))
    ask = _safe_float(getattr(quote, "ask", None))
    spread = ask - bid if bid is not None and ask is not None else None
    retained_evidence = getattr(candidate, "quote_evidence", None)
    evidence = retained_evidence
    candidate_id = getattr(candidate, "con_id", None)
    if snapshot is None:
        if candidate_id is not None and (type(candidate_id) is not int or candidate_id <= 0):
            errors.append("UNVERIFIED_QUOTE_SECURITY")
    else:
        if snapshot.symbol != getattr(candidate, "symbol", None):
            errors.append("FOREIGN_QUOTE_SYMBOL")
        snapshot_id = snapshot.con_id
        if candidate_id is not None or snapshot_id is not None:
            if (type(candidate_id) is not int or candidate_id <= 0
                    or type(snapshot_id) is not int or snapshot_id <= 0):
                errors.append("UNVERIFIED_QUOTE_SECURITY")
            elif candidate_id != snapshot_id:
                errors.append("FOREIGN_QUOTE_SECURITY")
        if _valid_quality_flags(snapshot.data_quality_flags):
            evidence = quote_evidence(snapshot.market_timestamp_utc, snapshot.timestamp_source,
                                      snapshot.data_quality_flags)
        else:
            errors.append("INVALID_SNAPSHOT_QUALITY_FLAGS")
            evidence = None
    assessed = _parse_timestamp(timestamp_utc)
    quote_time_valid = _valid_quote_time(evidence, assessed)
    if snapshot is not None and quote_time_valid:
        acquired = snapshot.asof_utc
        market_time = _parse_timestamp(evidence["timestamp_utc"])
        quote_time_valid = (
            isinstance(acquired, datetime) and acquired.utcoffset() is not None
            and market_time is not None and assessed is not None
            and market_time <= acquired <= assessed
            and _valid_snapshot_receipts(snapshot, acquired, market_time)
        )
        if retained_evidence is not None:
            quote_time_valid = quote_time_valid and _valid_quote_time(retained_evidence, assessed)
    if snapshot is None:
        supplied_spread = getattr(candidate, "spread", None)
        if supplied_spread is not None:
            published_spread = _safe_float(supplied_spread)
            if published_spread is None or published_spread <= 0:
                errors.append("INVALID_OR_CONFLICTING_SPREAD")
            elif spread is not None and not (
                # Scanner rows publish ask minus bid rounded to four decimals.
                published_spread == round(spread, 4)
                or quote_spread_consistent(bid, ask, published_spread)
            ):
                errors.append("INVALID_OR_CONFLICTING_SPREAD")
    def status(name):
        value = getattr(candidate, name, None)
        if value is not None and type(value) is not bool:
            errors.append("INVALID_" + name.upper())
            return None
        return value

    for name in ("vwap", "ema9", "ema20", "atr", "hod", "lod", "vwap_slope"):
        value = getattr(candidate, name, None)
        if value is not None and _safe_float(value) is None:
            errors.append("INVALID_" + name.upper())
    vwap = _safe_float(getattr(candidate, "vwap", None))
    ema9 = _safe_float(getattr(candidate, "ema9", None))
    ema20 = _safe_float(getattr(candidate, "ema20", None))
    atr = _safe_float(getattr(candidate, "atr", None))
    hod = _safe_float(getattr(candidate, "hod", None))
    lod = _safe_float(getattr(candidate, "lod", None))
    rvol = _coalesce(
        _safe_float(getattr(candidate, "rvol", None)),
        _safe_float(getattr(candidate, "relative_volume", None)),
    )
    raw_session = session_label if session_label is not None else getattr(candidate, "session_label", None)
    raw_session = raw_session if isinstance(raw_session, str) else ""
    normalized_session = normalize_session_label(raw_session or "")
    # Label aliases constrain the actual time owner; they cannot enroll an
    # override, weekend, holiday or a different actual phase.
    override = bool(get_config("SESSION_PHASE_OVERRIDE")) or any(
        os.getenv(key, "").strip() for key in ("FORCE_SESSION", "SESSION_OVERRIDE", "MARKET_SESSION_OVERRIDE")
    )
    actual = resolve_market_session_context(assessed) if assessed is not None else None
    coarse_rth = str(raw_session or "").upper() in {"RTH", "REG", "REGULAR"}
    is_rth = bool(not override and actual is not None and actual.coarse == "RTH" and
                  (coarse_rth or normalized_session == actual.phase))
    minutes_since_open = _minutes_since_open(timestamp_utc) if is_rth else None
    last_value = last or 0.0
    dist_from_vwap = (last_value - vwap) if vwap is not None and last is not None else None
    dist_from_ema9 = (last_value - ema9) if ema9 is not None and last is not None else None
    dist_from_ema20 = (last_value - ema20) if ema20 is not None and last is not None else None
    return ScannerFacts(
        symbol=getattr(candidate, "symbol", "") or "",
        last=last_value,
        vwap=vwap,
        ema9=ema9,
        ema20=ema20,
        atr=atr,
        hod=hod,
        lod=lod,
        spread=spread,
        dist_from_vwap=dist_from_vwap,
        dist_from_ema9=dist_from_ema9,
        dist_from_ema20=dist_from_ema20,
        rvol=rvol,
        impulse_strength=_safe_float(getattr(candidate, "impulse_strength", None)),
        volume_deceleration_flag=status("volume_deceleration_flag") is True,
        failed_breakout_up_flag=status("failed_breakout_up_flag") is True,
        failed_breakout_down_flag=status("failed_breakout_down_flag") is True,
        rejection_wick_up_flag=status("rejection_wick_up_flag") is True,
        rejection_wick_down_flag=status("rejection_wick_down_flag") is True,
        has_fresh_news=status("catalyst_present"),
        halt_flag=status("halted"),
        ssr_flag=status("ssr"),
        bid=bid,
        ask=ask,
        data_quality_ok=(getattr(candidate, "data_quality_ok", None) is True and
                         not quality_flags and not integrity_flags and
                         not getattr(snapshot, "data_quality_flags", ())),
        quote_time_valid=quote_time_valid,
        source_fact_errors=tuple(errors),
        is_rth=is_rth,
        minutes_since_open=minutes_since_open,
        vwap_slope=_safe_float(getattr(candidate, "vwap_slope", None)),
    )


def build_market_regime_facts(
    regime_snapshot: RegimeSnapshot | None,
) -> MarketRegimeFacts:
    # A single aggregate regime label cannot prove four index directions or
    # absence of an event window. The active runner has no such fact producer.
    # Preserve unknown rather than minting safe-looking False values.
    return MarketRegimeFacts()


def _confidence_from_decision(decision: PolicyDecision) -> float:
    rr = decision.diagnostics.get("rr")
    if rr is None:
        return 0.5 if decision.allowed else 0.0
    try:
        score = float(rr) / 3.0
    except (TypeError, ValueError):
        score = 0.5
    return max(0.0, min(score, 1.0))


def policy_decision_to_model_intent(
    decision: PolicyDecision,
    *,
    facts: ScannerFacts,
    strategy_name: str,
    trader_type: str,
    data_quality_flags: Iterable[str] | None = None,
) -> ModelTradeIntent | None:
    if not decision.allowed or decision.intent is None:
        return None
    intent = decision.intent
    rationale = "; ".join(
        segment
        for segment in [decision.reason, intent.thesis, intent.notes]
        if segment
    )
    return ModelTradeIntent(
        symbol=intent.symbol,
        direction=intent.side.value,
        strategy_name=strategy_name,
        confidence=_confidence_from_decision(decision),
        rationale=rationale,
        trader_type=trader_type,
        stop_loss_price=intent.stop_price,
        take_profit_price=intent.target_price,
        pattern_name=decision.setup,
        invalidation_level=intent.stop_price,
        rvol=facts.rvol,
        data_quality_flags=list(data_quality_flags or []),
    )


def policy_decision_to_strategy_decision(
    decision: PolicyDecision,
    *,
    strategy_id: str,
) -> StrategyDecision:
    intents: list[StrategyTradeIntent] = []
    decision_type = DecisionType.NO_ACTION
    if decision.allowed and decision.intent is not None:
        intent = decision.intent
        direction = Direction.LONG if intent.side.value == "LONG" else Direction.SHORT
        tif = TimeInForcePolicy.DAY
        try:
            tif = TimeInForcePolicy[intent.tif.value]
        except KeyError:
            tif = TimeInForcePolicy.DAY
        intents.append(
            StrategyTradeIntent(
                intent_id=str(uuid4()),
                symbol=intent.symbol,
                direction=direction,
                entry_model=intent.entry_type.value,
                stop_model="MEAN_REVERSION_STOP",
                target_model="MEAN_REVERSION_TARGET",
                time_in_force_policy=tif,
                invalidations=[
                    f"stop_price={intent.stop_price:.4f}",
                    f"target_price={intent.target_price:.4f}",
                ],
                rationale_text=decision.reason or intent.thesis,
                risk_flags=[],
            )
        )
        decision_type = DecisionType.EMIT_INTENT
    return StrategyDecision(
        symbol=decision.symbol,
        strategy_id=strategy_id,
        decision_type=decision_type,
        confidence=_confidence_from_decision(decision),
        rationale_text=decision.reason,
        risk_flags=[],
        intents=intents,
    )
