from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, time, timezone, timedelta
from math import isfinite
from pathlib import Path
from typing import Any, Iterable, Optional

from src.utils.time_utils import to_ny_time
from src.ibkr.market_data_client import HistoricalDataResult
from src.ibkr.historical_tick_receipt import HaltResumeEvidenceReceipt
from src.market_data.candidate_identity import CandidateIdentity
from src.market_data.reference_resolver import PersistentReferenceCache
from src.adapters.data import historical_data_provider
from src.market_data.float_provider import FloatProvider
from src.domain.market_snapshot import MarketSnapshot
from src.domain.quote_freshness import (
    evidence_rejection,
    quote_row_contract_ids,
    snapshot_quote_evidence,
    snapshot_quote_security_rejection,
)
from src.domain.volume_evidence import READ_ONLY_VOLUME_DIAGNOSTIC, verified_volume_shares
from src.market_data.session_pct_change import compute_session_relative_volume_with_provenance, normalize_session_label
from src.scanner.result_models import CandidateMetrics
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.patterns.pattern_orb import completed_opening_range_candles
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    IndicatorSet,
    LevelSet,
    LiquidityContext,
    PatternInputs,
    build_authoritative_pattern_inputs,
    normalize_timestamp_utc,
)
from src.strategies.ross_momentum.patterns.pattern_types import PatternResult

_PRE_VOLUME_MIN = 10_000.0
_RTH_VOLUME_MIN = 50_000.0
_PRE_RVOL_MIN = 0.8
_RTH_RVOL_MIN = 1.5


def get_intraday_bars(**request):
    return historical_data_provider.get_intraday_bars(**request)


def _safe_float(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _serialize(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "value"):
        return getattr(value, "value")
    if isinstance(value, dict):
        return {str(k): _serialize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_serialize(v) for v in value]
    return value


def _coalesce(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _ema(values: list[float], period: int) -> float | None:
    if not values:
        return None
    multiplier = 2.0 / (period + 1)
    ema_value = float(values[0])
    for price in values[1:]:
        ema_value = (float(price) * multiplier) + (ema_value * (1.0 - multiplier))
    return round(ema_value, 6)


def _vwap(candles: list[Candle]) -> float | None:
    total_pv = 0.0
    total_volume = 0.0
    for candle in candles:
        volume = _safe_float(candle.volume) or 0.0
        typical_price = ((_safe_float(candle.high) or 0.0) + (_safe_float(candle.low) or 0.0) + (_safe_float(candle.close) or 0.0)) / 3.0
        total_pv += typical_price * volume
        total_volume += volume
    if total_volume <= 0:
        return None
    return round(total_pv / total_volume, 6)


def _timestamp_as_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return normalize_timestamp_utc(value)
    except ValueError as exc:
        print(
            "[ROSS][RUNTIME_FIX][PATTERN_INPUT_UNAVAILABLE] "
            f"symbol=UNKNOWN timeframe=UNKNOWN status=STALE reason={exc}"
        )
        return None


def _is_premarket_candle(candle: Candle) -> bool:
    timestamp = _timestamp_as_utc(getattr(candle, "timestamp", None))
    if timestamp is None:
        return False
    return to_ny_time(timestamp).time() < time(9, 30)


def _established_rth_hod(candles: list[Candle], observed_at_utc: datetime) -> float | None:
    """Measure an established HOD only with complete same-day RTH coverage.

    A rolling late-session window is not proof of the day's high. Neither PRE
    highs nor the developing source/execution breakout may replace this level.
    Legacy HOD/key-level consumers keep their original semantics; only native
    HOD consumes the separately exposed established_rth_hod measurement.
    """
    local = to_ny_time(observed_at_utc)
    if not time(9, 30) <= local.time() < time(16):
        return None
    start = local.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
    end = observed_at_utc.replace(second=0, microsecond=0)
    stamped = [(c, _timestamp_as_utc(c.timestamp)) for c in candles]
    completed = [(c, stamp) for c, stamp in stamped if stamp is not None
                 and start <= stamp and stamp + timedelta(minutes=1) <= end]
    expected = int((end - start).total_seconds() // 60)
    if expected <= 0 or len(completed) != expected:
        return None
    if any(stamp != start + timedelta(minutes=i) for i, (_, stamp) in enumerate(completed)):
        return None
    # Reference-only bars lie outside the legacy rolling source. They must
    # satisfy the same existing candle truth checks before establishing a level.
    from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
    if abcd_candle_rejection([c for c, _ in completed],
            observed_at_utc=observed_at_utc, require_clock=True):
        return None
    highs = [_safe_float(c.high) for c, _ in completed]
    if any(h is None or not isfinite(h) or h <= 0 for h in highs):
        return None
    return max(highs)


def _infer_reference_price(*, row: Any, candles: list[Candle], session: str, prior_close: float | None) -> float | None:
    if session == "PRE":
        return _coalesce(
            prior_close,
            _safe_float(_get_value(row, "reference_price")),
            _safe_float(_get_value(row, "prev_close")),
            _safe_float(_get_value(row, "close")),
        )
    first_regular_candle = next((c for c in candles if not _is_premarket_candle(c)), None)
    return _coalesce(
        _safe_float(_get_value(row, "session_open")),
        _safe_float(_get_value(row, "open")),
        _safe_float(getattr(first_regular_candle, "open", None)),
        prior_close,
        _safe_float(_get_value(row, "reference_price")),
        _safe_float(_get_value(row, "prev_close")),
    )


def _rolling_rvol(*, total_volume: float | None, candles: list[Candle]) -> float | None:
    if total_volume is None or total_volume <= 0 or not candles:
        return None
    recent = candles[-20:]
    avg_volume_window = sum(max(_safe_float(c.volume) or 0.0, 0.0) for c in recent) / max(len(recent), 1)
    if avg_volume_window <= 0:
        return None
    return round(total_volume / avg_volume_window, 6)


def _session_thresholds(session: str) -> tuple[float, float]:
    if session == "PRE":
        return _PRE_VOLUME_MIN, _PRE_RVOL_MIN
    return _RTH_VOLUME_MIN, _RTH_RVOL_MIN


def _is_rth_session(session: str) -> bool:
    # Core can supply its strategy phases instead of scanner session labels.
    return normalize_session_label(session) in {"RTH_OPEN", "RTH_MID", "RTH_LATE", "OPENING_0_30", "MORNING"}


def _resolve_float_millions(symbol: str, row: Any, quality_flags: list[str]) -> float | None:
    existing_float = _coalesce(
        _safe_float(_get_value(row, "float_millions")),
        (_safe_float(_get_value(row, "float_shares")) or 0.0) / 1_000_000.0 if _get_value(row, "float_shares") is not None else None,
        (_safe_float(_get_value(row, "float_shares_raw")) or 0.0) / 1_000_000.0 if _get_value(row, "float_shares_raw") is not None else None,
    )
    if existing_float is not None:
        return round(existing_float, 6)
    try:
        float_shares, _source = FloatProvider().get_float(symbol)
    except Exception:
        float_shares = None
    if float_shares is None:
        quality_flags.append("float_missing")
        return None
    return round(float(float_shares) / 1_000_000.0, 6)


@dataclass
class PatternInputSnapshotSummary:
    candle_count: int
    last_price: float | None
    bid: float | None
    ask: float | None
    spread: float | None
    spread_pct: float | None
    volume: float | None
    pct_change: float | None
    gap_pct: float | None
    rvol: float | None
    float_millions: float | None
    has_levels: bool
    levels_present: list[str] = field(default_factory=list)
    has_indicators: bool = False
    indicators_present: list[str] = field(default_factory=list)
    session_context: str | None = None
    timeframe: str | None = None
    quality_flags: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RossPatternTrace:
    symbol: str
    cycle_id: str | None
    strategy_key: str
    session_label: str | None
    session_phase: str | None
    runtime_mode: str | None
    symbol_source: str | None
    pattern_id: str
    pattern_name: str
    setup_family: str | None = None
    setup_family_id: str | None = None  # legacy constructor compatibility only
    requested_setup_ids: list[str] = field(default_factory=list)
    invoked: bool = False
    skipped: bool = False
    skip_reason: str | None = None
    detected: bool = False
    rejection_reason: str | None = None
    input_summary: dict[str, Any] = field(default_factory=dict)
    input_quality_flags: list[str] = field(default_factory=list)
    post_detect_disposition: str | None = None
    final_outcome: str | None = None
    exception: str | None = None

    def __post_init__(self) -> None:
        # Map legacy input → canonical field
        if self.setup_family is None and self.setup_family_id is not None:
            self.setup_family = self.setup_family_id

        # Ensure alias always mirrors canonical field
        self.setup_family_id = self.setup_family

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RossSymbolTrace:
    symbol: str
    cycle_id: str | None
    strategy_key: str
    session_label: str | None
    session_phase: str | None
    runtime_mode: str | None
    symbol_source: str | None
    manual_focus: bool = False
    bypassed_watchlist: bool = False
    registry_path: str = "RossPatternRegistry"
    registry_matches_audit: bool = True
    input_summary: dict[str, Any] = field(default_factory=dict)
    context_stage: dict[str, Any] = field(default_factory=dict)
    structure_stage: dict[str, Any] = field(default_factory=dict)
    setup_stage: dict[str, Any] = field(default_factory=dict)
    confirmation_stage: dict[str, Any] = field(default_factory=dict)
    trigger_stage: dict[str, Any] = field(default_factory=dict)
    pre_registry_failure_reason: str | None = None
    pattern_traces: list[RossPatternTrace] = field(default_factory=list)
    detected_pattern_ids: list[str] = field(default_factory=list)
    dropped_detected_pattern_ids: list[str] = field(default_factory=list)
    final_outcome: str | None = None
    final_reason_code: str | None = None
    synthetic_forced_intent: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RossCycleTrace:
    cycle_id: str | None
    strategy_key: str
    session_label: str | None
    session_phase: str | None
    runtime_mode: str | None
    evaluated_count: int
    real_setup_trigger_count: int
    synthetic_forced_intents: int
    pattern_invocations_total: int
    patterns_detected_total: int
    dominant_skip_reasons: dict[str, int]
    dominant_inactive_placeholder_reasons: dict[str, int]
    dominant_real_pattern_rejections: dict[str, int]
    dominant_rejection_reasons: dict[str, int]
    symbols_with_missing_inputs: list[str]
    symbols_with_detected_but_discarded: list[str]
    symbols_with_zero_pattern_invocations: list[str]
    symbols_failing_before_registry: list[str]
    symbols_failing_after_registry: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RossPatternFailureTraceCollector:
    def __init__(self, evidence_root: Path | None = None, max_cycles: int = 5) -> None:
        self.evidence_root = evidence_root or Path("AUDIT_EVIDENCE") / "p01_live_pattern_failure_trace"
        self.max_cycles = max_cycles
        self._cycles: list[RossCycleTrace] = []
        self._symbols: list[RossSymbolTrace] = []
        self._patterns: list[RossPatternTrace] = []

    def record_symbol(self, trace: RossSymbolTrace) -> None:
        self._symbols.append(trace)
        self._patterns.extend(trace.pattern_traces)

    def build_cycle_summary(
        self,
        *,
        cycle_id: str | None,
        strategy_key: str,
        session_label: str | None,
        session_phase: str | None,
        runtime_mode: str | None,
        symbol_traces: Iterable[RossSymbolTrace],
        real_setup_trigger_count: int,
        synthetic_forced_intents: int,
    ) -> RossCycleTrace:
        traces = list(symbol_traces)
        skip_counter = Counter()
        inactive_placeholder_counter = Counter()
        real_rejection_counter = Counter()
        rejection_counter = Counter()
        missing_inputs = []
        detected_but_discarded = []
        zero_invocations = []
        before_registry = []
        after_registry = []
        invocations = 0
        detected_total = 0
        for trace in traces:
            if trace.pre_registry_failure_reason:
                before_registry.append(trace.symbol)
                missing_inputs.append(trace.symbol)
            if not trace.pattern_traces:
                zero_invocations.append(trace.symbol)
            if trace.detected_pattern_ids and trace.dropped_detected_pattern_ids:
                detected_but_discarded.append(trace.symbol)
            if trace.final_outcome and trace.final_outcome.startswith("NO_SETUP"):
                after_registry.append(trace.symbol)
            for pattern_trace in trace.pattern_traces:
                invocations += int(pattern_trace.invoked)
                detected_total += int(pattern_trace.detected)
                if pattern_trace.skip_reason:
                    skip_counter[pattern_trace.skip_reason] += 1
                    if pattern_trace.skip_reason == "inactive_placeholder":
                        inactive_placeholder_counter[pattern_trace.skip_reason] += 1
                if pattern_trace.rejection_reason:
                    rejection_counter[pattern_trace.rejection_reason] += 1
                    if not pattern_trace.skip_reason:
                        real_rejection_counter[pattern_trace.rejection_reason] += 1
        cycle = RossCycleTrace(
            cycle_id=cycle_id,
            strategy_key=strategy_key,
            session_label=session_label,
            session_phase=session_phase,
            runtime_mode=runtime_mode,
            evaluated_count=len(traces),
            real_setup_trigger_count=real_setup_trigger_count,
            synthetic_forced_intents=synthetic_forced_intents,
            pattern_invocations_total=invocations,
            patterns_detected_total=detected_total,
            dominant_skip_reasons=dict(skip_counter.most_common(10)),
            dominant_inactive_placeholder_reasons=dict(inactive_placeholder_counter.most_common(10)),
            dominant_real_pattern_rejections=dict(real_rejection_counter.most_common(10)),
            dominant_rejection_reasons=dict(rejection_counter.most_common(10)),
            symbols_with_missing_inputs=sorted(set(missing_inputs)),
            symbols_with_detected_but_discarded=sorted(set(detected_but_discarded)),
            symbols_with_zero_pattern_invocations=sorted(set(zero_invocations)),
            symbols_failing_before_registry=sorted(set(before_registry)),
            symbols_failing_after_registry=sorted(set(after_registry)),
        )
        self._cycles.append(cycle)
        self._cycles = self._cycles[-self.max_cycles :]
        return cycle

    def persist_latest(self, *, run_mode: str | None, session_label: str | None, session_phase: str | None) -> Path:
        self.evidence_root.mkdir(parents=True, exist_ok=True)
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "run_mode": run_mode,
            "session_label": session_label,
            "session_phase": session_phase,
            "cycle_summaries": [cycle.to_dict() for cycle in self._cycles[-self.max_cycles :]],
            "symbol_evaluations": [trace.to_dict() for trace in self._symbols[-200 :]],
            "pattern_traces": [trace.to_dict() for trace in self._patterns[-1000 :]],
            "aggregated_failure_reasons": self._cycles[-1].to_dict() if self._cycles else {},
        }
        latest_path = self.evidence_root / "latest_pattern_failure_trace.json"
        latest_path.write_text(json.dumps(_serialize(payload), indent=2), encoding="utf-8")
        return latest_path


def _get_value(row: Any, name: str) -> Any:
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def infer_symbol_source(row: Any) -> str:
    promotion_reason = str(_get_value(row, "promotion_reason") or "").lower()
    watchlist_source = str(_get_value(row, "watchlist_source") or "").lower()
    if promotion_reason == "manual_focus":
        return "manual_focus"
    if "manual" in watchlist_source:
        return "manual_focus"
    if promotion_reason:
        return promotion_reason
    if watchlist_source:
        return watchlist_source
    return "watchlist"


def _manual_hod_snapshot_matches(
    row: Any, snapshot: MarketSnapshot | None, history_identity: CandidateIdentity, observed_at_utc: datetime,
) -> bool:
    manual = (str(_get_value(row, "watchlist_source")).upper() == "MANUAL_FOCUS"
              or str(_get_value(row, "promotion_reason")).lower() == "manual_focus")
    return (
        manual
        and quote_row_contract_ids(row) == (None, None)
        and isinstance(snapshot, MarketSnapshot)
        and snapshot.source == "IBKR"
        and snapshot.symbol == history_identity.symbol
        and snapshot.con_id == history_identity.con_id
        and snapshot_quote_security_rejection(row, snapshot) is None
        and evidence_rejection(snapshot_quote_evidence(snapshot), now=observed_at_utc) is None
    )


def _selected_market_volume(row: Any, snapshot: MarketSnapshot | None, mode=None) -> tuple[float | None, bool]:
    selection = _get_value(row, "volume_evidence")
    snapshot_evidence = getattr(snapshot, "volume_evidence", None)
    if selection is not None or snapshot_evidence is not None:
        # Keep the policy volume on the selected request. A later snapshot,
        # including an unverified one, cannot replace its denominator basis.
        evidence = selection if selection is not None else snapshot_evidence
        shares = verified_volume_shares(evidence)
        if shares is None and isinstance(evidence, dict) and str(getattr(mode, "value", mode)).upper() == "READ_ONLY":
            raw = _safe_float(evidence.get("raw_value"))
            return (raw if raw is not None and isfinite(raw) and raw >= 0 else None), True
        return _safe_float(shares), True
    return _safe_float(_coalesce(
        getattr(snapshot, "volume", None), _get_value(row, "current_intraday_volume"),
        _get_value(row, "volume"),
    )), False


def _ross_runtime_rvol(row: Any, fallback: float | None) -> float | None:
    """Carry strict Focus RVOL into Ross setup and trigger evaluation."""
    strict = _safe_float(_get_value(row, "rvol_20d"))
    if strict is not None:
        return strict
    # An explicit failed strict assessment cannot be rescued by phase or
    # discovery RVOL. Rows without a strict assessment include manual Focus
    # and legacy diagnostic fixtures, which retain their existing fallback.
    if _get_value(row, "rvol_20d_reason") is not None:
        return None
    return fallback


def build_input_snapshot_summary(*, row: Any, snapshot: MarketSnapshot | None, inputs: PatternInputs | None, session_label: str | None, quality_flags: list[str] | None = None, mode=None) -> PatternInputSnapshotSummary:
    input_flags = list(getattr(inputs, "data_quality_flags", []) if inputs else [])
    bid = _safe_float(getattr(snapshot, "bid", None))
    ask = _safe_float(getattr(snapshot, "ask", None))
    last = _safe_float(getattr(snapshot, "last", None))
    row_last = _safe_float(_get_value(row, "last_price") or _get_value(row, "price"))
    volume, _ = _selected_market_volume(row, snapshot, mode)
    spread = _safe_float(_get_value(row, "spread"))
    if spread is None and bid is not None and ask is not None:
        spread = round(ask - bid, 4)
    levels_present = []
    indicators_present = []
    if inputs:
        levels_present = [name for name in ("premarket_high", "premarket_low", "hod", "lod", "prior_close") if getattr(inputs.levels, name, None) is not None]
        indicators_present = [name.upper() for name in ("ema9", "ema20", "vwap") if getattr(inputs.indicators, name, None) is not None]
    summary_rvol = _ross_runtime_rvol(
        row,
        _safe_float(_get_value(row, "rvol") or _get_value(row, "relative_volume")),
    )
    missing_fields = []
    for name, value in {
        "last_price": last if last is not None else row_last,
        "bid": bid,
        "ask": ask,
        "volume": volume,
        "rvol": _coalesce(getattr(inputs.liquidity_context, "rvol", None) if inputs else None, summary_rvol),
        "float_millions": _coalesce(getattr(inputs.liquidity_context, "float_millions", None) if inputs else None, _get_value(row, "float_millions")),
    }.items():
        if value is None:
            missing_fields.append(name)
    candles = list(inputs.candles) if inputs else []
    return PatternInputSnapshotSummary(
        candle_count=len(candles),
        last_price=last if last is not None else row_last,
        bid=bid,
        ask=ask,
        spread=spread,
        spread_pct=(
            round((float(spread) / float(last if last is not None else row_last)) * 100.0, 6)
            if spread is not None and (last if last is not None else row_last) not in (None, 0)
            else _safe_float(_get_value(row, "spread_pct"))
        ),
        volume=volume,
        pct_change=_coalesce(_safe_float((inputs.news_context or {}).get("pct_change")) if inputs and inputs.news_context else None, _safe_float(_get_value(row, "pct_change") or _get_value(row, "pct_change_resolved"))),
        gap_pct=_coalesce(
            _safe_float((inputs.news_context or {}).get("gap_pct")) if inputs and inputs.news_context else None,
            _safe_float(_get_value(row, "gap_pct")),
            _safe_float(_get_value(row, "gap_percent")),
        ),
        rvol=_coalesce(_safe_float(getattr(inputs.liquidity_context, "rvol", None) if inputs else None), summary_rvol),
        float_millions=_coalesce(_safe_float(getattr(inputs.liquidity_context, "float_millions", None) if inputs else None), _safe_float(_get_value(row, "float_millions"))),
        has_levels=bool(levels_present),
        levels_present=levels_present,
        has_indicators=bool(indicators_present),
        indicators_present=indicators_present,
        session_context=getattr(inputs.session_context, "value", None) if inputs else session_label,
        timeframe=inputs.timeframe if inputs else None,
        quality_flags=sorted(set(list(quality_flags or []) + input_flags)),
        missing_fields=sorted(set(missing_fields)),
    )


def build_runtime_pattern_inputs(
    *,
    symbol: str,
    row: Any,
    snapshot: MarketSnapshot | None,
    session_label: str | None,
    session_phase: str | None,
    mode=None,
    halt_resume_receipt: HaltResumeEvidenceReceipt | None = None,
    halt_resume_candidate_identity: CandidateIdentity | None = None,
) -> tuple[PatternInputs | None, list[str]]:
    """Build runtime inputs with an optional already-acquired HALT receipt.

    This seam transports typed evidence only. It never acquires market data,
    infers identity from the receipt, or grants HALT_RESUME trading authority.
    """
    if (halt_resume_receipt is None) != (halt_resume_candidate_identity is None):
        raise ValueError(
            "halt/resume runtime evidence requires receipt and selected identity"
        )
    if (halt_resume_receipt is not None
            and type(halt_resume_receipt) is not HaltResumeEvidenceReceipt):
        raise ValueError("invalid halt/resume evidence receipt")
    if (halt_resume_candidate_identity is not None
            and type(halt_resume_candidate_identity) is not CandidateIdentity):
        raise ValueError("invalid halt/resume candidate identity")
    if (halt_resume_receipt is not None
            and halt_resume_candidate_identity != halt_resume_receipt.contract_identity):
        raise ValueError("halt/resume receipt identity is not qualified")
    if (halt_resume_candidate_identity is not None
            and str(symbol).strip().upper()
            not in halt_resume_candidate_identity.aliases):
        raise ValueError("candidate identity conflicts with pattern symbol")

    quality_flags: list[str] = list(_get_value(row, "data_quality_flags") or [])
    last = _safe_float(getattr(snapshot, "last", None))
    bid = _safe_float(getattr(snapshot, "bid", None))
    ask = _safe_float(getattr(snapshot, "ask", None))
    volume, has_native_volume_evidence = _selected_market_volume(row, snapshot, mode)
    evidence = _get_value(row, "volume_evidence") or getattr(snapshot, "volume_evidence", None)
    if has_native_volume_evidence and volume is not None and verified_volume_shares(evidence) is None:
        quality_flags.append(READ_ONLY_VOLUME_DIAGNOSTIC)
    row_last = _safe_float(_get_value(row, "last_price") or _get_value(row, "price"))
    last_price = last if last is not None else row_last
    if last_price is None:
        quality_flags.append("missing_last_price")
    if volume is None:
        quality_flags.append("missing_volume")
    observed_at_utc = datetime.now(timezone.utc)
    runtime_session = session_label or session_phase or _get_value(row, "session_label")
    identity = CandidateIdentity(symbol=symbol.upper(), con_id=_get_value(row, "con_id"))
    reference_cache = PersistentReferenceCache()
    retained_pre = reference_cache.premarket_record(identity, observed_at=observed_at_utc)
    if type(identity.con_id) is int and identity.con_id>0 and not retained_pre:
        local = to_ny_time(observed_at_utc)
        start = local.replace(hour=4,minute=0,second=0,microsecond=0)
        if local.weekday()<5 and time(4) <= local.time() < time(16):
            limit = max(2,min(722,int((local-start).total_seconds()//60)+2))
            try:
                bootstrap = get_intraday_bars(symbol=symbol,timeframe="1m",limit=limit)
            except Exception:
                bootstrap = HistoricalDataResult("UNVERIFIED")
            reference_cache.retain_premarket(identity,bootstrap,observed_at=observed_at_utc)
    timeframe_bars = _fetch_runtime_timeframe_bars(symbol, observed_at_utc=observed_at_utc,
        session_label=runtime_session)
    pre_reference = reference_cache.retain_premarket(identity, timeframe_bars.get("1m", HistoricalDataResult("UNVERIFIED")),
        observed_at=observed_at_utc)
    # Retained evidence is detached; bar payloads stay in the reference owner,
    # never copied into every detector/intent or represented as a fresh quote.
    pre_receipt = {k: v for k,v in pre_reference.items() if k != "bars"}
    print(f"[ROSS][PRE_REFERENCE] symbol={symbol} status={pre_reference.get('status')} reason={pre_reference.get('reason')}")
    intraday_bars = timeframe_bars.get("1m")

    if intraday_bars is None or len(intraday_bars) == 0:
        print(f"[PATTERN_INPUT][BLOCK] symbol={symbol} reason=insufficient_intraday_data")
        quality_flags.append("insufficient_intraday_data")
        return None, sorted(set(quality_flags))
    if len(intraday_bars) < 20:
        quality_flags.append("insufficient_candles")

    print(
        f"[INTRADAY_FETCH] symbol={symbol} candles={len(intraday_bars)} source=IBKR_INTRADAY"
    )

    def _normalize_bar(bar: Candle) -> Candle:
        # Preserve corrupt evidence for the existing malformed-candle veto.
        # Coercing True to one share can manufacture a volume expansion.
        raw_volume = getattr(bar, "volume", None)
        if raw_volume is None:
            raw_volume = getattr(bar, "totalVolume", None)
        try:
            bar_volume = float(raw_volume) if not isinstance(raw_volume, bool) else float("nan")
        except (TypeError, ValueError, OverflowError):
            bar_volume = float("nan")
        raw_timestamp = getattr(bar, "timestamp", None)
        try:
            normalized_timestamp = (
                normalize_timestamp_utc(raw_timestamp, symbol=symbol, timeframe="runtime")
                if raw_timestamp is not None
                else None
            )
        except ValueError as exc:
            print(
                "[ROSS][RUNTIME_FIX][PATTERN_INPUT_UNAVAILABLE] "
                f"symbol={symbol} timeframe=runtime status=STALE reason={exc}"
            )
            normalized_timestamp = None
        return Candle(
            open=float(bar.open),
            high=float(bar.high),
            low=float(bar.low),
            close=float(bar.close),
            volume=float(bar_volume),
            timestamp=normalized_timestamp,
        )

    timeframe_candles = {
        timeframe: [_normalize_bar(bar) for bar in bars]
        for timeframe, bars in timeframe_bars.items()
    }
    # Expanded history belongs only to the complete-day reference. Existing
    # rolling indicators, Key/legacy HOD and native source windows stay bounded.
    rth_reference_candles = timeframe_candles.get("1m", [])
    if "1m" in timeframe_candles:
        timeframe_candles["1m"] = rth_reference_candles[-50:]
    candles = timeframe_candles.get("1m", [])
    raw_session = session_label or session_phase or _get_value(row, "session_label")
    if not str(raw_session or "").strip():
        quality_flags.append("missing_canonical_session")
    session = normalize_session_label(str(raw_session or ""))
    volume_min, _rvol_min = _session_thresholds(session)
    premarket_candles = [candle for candle in candles if _is_premarket_candle(candle)]
    if not premarket_candles and session == "PRE":
        premarket_candles = candles
    if not premarket_candles:
        premarket_candles = candles
    hod = max((_safe_float(candle.high) for candle in candles), default=None)
    lod = min((_safe_float(candle.low) for candle in candles), default=None)
    premarket_high = max((_safe_float(candle.high) for candle in premarket_candles), default=None)
    premarket_low = min((_safe_float(candle.low) for candle in premarket_candles), default=None)
    prior_close = _safe_float(
        _get_value(row, "prior_close")
        or _get_value(row, "previous_close")
        or _get_value(row, "last_rth_close")
        or _get_value(row, "reference_price")
        or _get_value(row, "prev_close")
        or _get_value(row, "close")
    )
    closes = [float(candle.close) for candle in candles]
    ema9 = _coalesce(_safe_float(_get_value(row, "ema9")), _ema(closes, 9))
    ema20 = _coalesce(_safe_float(_get_value(row, "ema20")), _ema(closes, 20))
    vwap = _coalesce(_safe_float(_get_value(row, "vwap")), _safe_float(_get_value(row, "vwap_price")), _vwap(candles))
    pct_change = _coalesce(
        _safe_float(_get_value(row, "pct_change")),
        _safe_float(_get_value(row, "pct_change_resolved")),
    )
    inferred_intraday_volume = round(
        sum(max(_safe_float(candle.volume) or 0.0, 0.0) for candle in candles),
        2,
    )
    market_volume = volume if has_native_volume_evidence else _coalesce(volume, inferred_intraday_volume)
    if (not has_native_volume_evidence and volume is not None
            and volume <= 100.0 and inferred_intraday_volume > volume):
        market_volume = inferred_intraday_volume
    if market_volume is not None and market_volume <= 100.0:
        quality_flags.append("INVALID_VOLUME")
        print(f"[DATA][REJECT] symbol={symbol} reason=INVALID_VOLUME value={market_volume}")
    elif market_volume is not None and market_volume < volume_min:
        quality_flags.append("LOW_VOLUME")
        print(
            f"[DATA][REJECT] symbol={symbol} reason=LOW_VOLUME value={market_volume} "
            f"min_required={volume_min} session={session}"
        )
    reference_price = _infer_reference_price(row=row, candles=candles, session=session, prior_close=prior_close)
    if pct_change is None and last_price is not None and reference_price not in (None, 0):
        pct_change = round(((last_price - float(reference_price)) / float(reference_price)) * 100.0, 6)
    avg_volume_20d = _coalesce(
        _safe_float(_get_value(row, "avg_volume_20d")),
        _safe_float(_get_value(row, "average_daily_volume_20d")),
    )
    rvol_payload = compute_session_relative_volume_with_provenance(
        session_label=session,
        session_volume=market_volume,
        avg_volume_20d=avg_volume_20d,
        persisted_rvol=_safe_float(_get_value(row, "persisted_rvol")),
        symbol=symbol,
    )
    rvol = _ross_runtime_rvol(
        row,
        _coalesce(
            _safe_float(_get_value(row, "rvol")),
            _safe_float(_get_value(row, "relative_volume")),
            _safe_float(_get_value(row, "rvol_discovery")),
            rvol_payload.value,
            _rolling_rvol(total_volume=market_volume, candles=candles),
        ),
    )
    if rvol is not None:
        rvol_class = "WEAK" if rvol < 0.5 else "VALID"
        print(f"[DATA][RVOL] symbol={symbol} rvol={round(rvol, 4)} classification={rvol_class}")
        if rvol < 0.5:
            quality_flags.append("RVOL_WEAK")
    float_millions = _resolve_float_millions(symbol, row, quality_flags)
    normalized_premarket_high = _coalesce(
        _safe_float(_get_value(row, "premarket_high")),
        _safe_float(_get_value(row, "PREMARKET_HIGH")),
        _safe_float(_get_value(row, "pm_high")),
        premarket_high,
    )
    normalized_premarket_low = _coalesce(
        _safe_float(_get_value(row, "premarket_low")),
        _safe_float(_get_value(row, "PREMARKET_LOW")),
        _safe_float(_get_value(row, "pm_low")),
        premarket_low,
    )
    established_hod = None
    opening_range = None
    opening_range_con_id = None
    # Both RTH measurements use end-confirmed, candidate-bound 1m history.
    # HOD can also bind manual-only rows through their qualified broker quote.
    if _is_rth_session(session) and isinstance(intraday_bars, HistoricalDataResult):
        opening_range = ()
        history_identity = intraday_bars.contract_identity
        if (intraday_bars.completed and isinstance(history_identity, CandidateIdentity)
                and history_identity.symbol == identity.symbol
                and type(history_identity.con_id) is int and history_identity.con_id > 0
                and history_identity.sec_type == "STK"):
            row_matches = type(identity.con_id) is int and identity.con_id == history_identity.con_id
            if row_matches or _manual_hod_snapshot_matches(row, snapshot, history_identity, observed_at_utc):
                established_hod = _established_rth_hod(rth_reference_candles, observed_at_utc)
            if row_matches:
                opening_range = tuple(completed_opening_range_candles(rth_reference_candles, observed_at_utc))
                if opening_range:
                    opening_range_con_id = identity.con_id
    # Reuse the SAME already-validated completed RTH reference. No new fetch,
    # repeated validation or legacy HOD/Key-level reinterpretation.
    rth_open_price = rth_open_timestamp = None
    if established_hod is not None:
        local = to_ny_time(observed_at_utc)
        start = local.replace(hour=9,minute=30,second=0,microsecond=0).astimezone(timezone.utc)
        opening = next((c for c in rth_reference_candles if _timestamp_as_utc(c.timestamp)==start),None)
        if opening is not None:
            rth_open_price, rth_open_timestamp = float(opening.open), start
    normalized_hod = _coalesce(_safe_float(_get_value(row, "hod")), _safe_float(_get_value(row, "HOD")), hod)
    normalized_lod = _coalesce(_safe_float(_get_value(row, "lod")), _safe_float(_get_value(row, "LOD")), lod)
    normalized_key_levels = {
        "PREMARKET_HIGH": normalized_premarket_high,
        "PREMARKET_LOW": normalized_premarket_low,
        "HOD": normalized_hod,
        "LOD": normalized_lod,
        "PRIOR_CLOSE": prior_close,
        "PREVIOUS_CLOSE": prior_close,
        "LAST_RTH_CLOSE": prior_close,
    }
    levels = LevelSet(
        premarket_high=normalized_premarket_high,
        premarket_low=normalized_premarket_low,
        premarket_reference=pre_receipt,
        hod=normalized_hod,
        established_rth_hod=established_hod,
        rth_open_price=rth_open_price,
        rth_open_timestamp=rth_open_timestamp,
        opening_range_candles=opening_range,
        opening_range_con_id=opening_range_con_id,
        lod=normalized_lod,
        prior_close=prior_close,
        key_levels={key: float(value) for key, value in normalized_key_levels.items() if value is not None},
    )
    indicators = IndicatorSet(
        ema9=ema9,
        ema20=ema20,
        ema50=_safe_float(_get_value(row, "ema50")),
        ema200=_safe_float(_get_value(row, "ema200")),
        vwap=vwap,
    )
    spread = _safe_float(_get_value(row, "spread"))
    if spread is None and bid is not None and ask is not None:
        spread = round(ask - bid, 4)
    if spread is None and (bid is None or ask is None):
        quality_flags.append("SPREAD_UNKNOWN")
    liquidity = LiquidityContext(
        spread=spread,
        float_millions=float_millions,
        rvol=rvol,
        volume=market_volume,
    )
    if indicators.ema9 is None or indicators.ema20 is None or indicators.vwap is None:
        quality_flags.append("indicators_incomplete")
    if levels.premarket_high is None or levels.premarket_low is None or levels.hod is None or levels.lod is None:
        quality_flags.append("levels_incomplete")
    if pct_change is None:
        quality_flags.append("pct_change_missing")
    if rvol is None:
        quality_flags.append("rvol_missing")
    inputs = build_authoritative_pattern_inputs(
        symbol=symbol,
        session_label=session,
        session_phase=normalize_session_label(str(session_phase or session)),
        timeframe_candles=timeframe_candles,
        levels=levels,
        indicators=indicators,
        liquidity_context=liquidity,
        news_context={
            "session_label": session,
            "session_phase": normalize_session_label(str(session_phase or session)),
            "candle_count": str(len(candles)),
            "pct_change": "" if pct_change is None else str(pct_change),
            "reference_price": "" if reference_price is None else str(reference_price),
            "bid": "" if bid is None else str(bid),
            "ask": "" if ask is None else str(ask),
            "volume": "" if market_volume is None else str(market_volume),
            "rvol_baseline": rvol_payload.baseline,
            "rvol_method": rvol_payload.method,
        },
        now=observed_at_utc,
        halt_resume_receipt=halt_resume_receipt,
        candidate_identity=halt_resume_candidate_identity,
    )
    combined_flags = sorted(set(inputs.data_quality_flags) | set(quality_flags))
    inputs = replace(inputs, data_quality_flags=combined_flags)
    return inputs, sorted(set(quality_flags))


def _fetch_runtime_timeframe_bars(symbol: str, *, observed_at_utc: datetime | None = None,
        session_label: str | None = None) -> dict[str, list[Candle]]:
    minute_limit = 50
    if observed_at_utc is not None and _is_rth_session(str(session_label or "")):
        local = to_ny_time(observed_at_utc)
        if time(9, 30) <= local.time() < time(16):
            start = local.replace(hour=9, minute=30, second=0, microsecond=0)
            elapsed = int((local - start).total_seconds() // 60)
            # Include the forming minute and one boundary bar, not an arbitrary
            # rolling cap. The measurement still rejects every incomplete day.
            minute_limit = max(50, min(392, elapsed + 2))
    fetched: dict[str, list[Candle]] = {}
    for timeframe, limit in (("10s", 120), ("1m", minute_limit), ("5m", 50)):
        try:
            bars = get_intraday_bars(
                symbol=symbol,
                timeframe=timeframe,
                limit=limit,
            )
        except ValueError as exc:
            print(
                "[ROSS][RUNTIME_FIX][PATTERN_INPUT_UNAVAILABLE] "
                f"symbol={symbol} timeframe={timeframe} status=UNAVAILABLE reason={exc}"
            )
            continue
        except Exception as exc:
            if timeframe == "1m":
                raise
            print(
                "[ROSS][RUNTIME_FIX][PATTERN_INPUT_UNAVAILABLE] "
                f"symbol={symbol} timeframe={timeframe} status=UNAVAILABLE reason={type(exc).__name__}"
            )
            continue
        if bars:
            fetched[timeframe] = bars if isinstance(bars, HistoricalDataResult) else list(bars)
    return fetched
