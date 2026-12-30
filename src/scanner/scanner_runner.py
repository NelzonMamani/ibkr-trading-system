from __future__ import annotations

from src.domain.quote_freshness import quote_time_rejection, quote_evidence
from src.domain.volume_evidence import (
    READ_ONLY_VOLUME_DIAGNOSTIC, _valid_raw_volume, native_stock_volume_rejection, ross_selected_adv20_rejection, verified_volume_shares,
)

from src.core.acquisition import history_enrichment, acquisition_cycle, checkpoint, acquisition_deadline, cycle_cache

import argparse
from copy import deepcopy
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, time as dtime, timedelta, timezone
import hashlib
import json
import logging
import os
import re
from pathlib import Path
import sys
import time
from fractions import Fraction
from math import isfinite
from zoneinfo import ZoneInfo
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

if __package__ in {None, ""}:
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

from src.config.config_resolver import get_config, get_config_record
from src.config.runtime_config import (
    RunMode,
    get_ibkr_market_data_type,
    get_run_mode,
    get_scanner_mode,
    get_watchlist_print_every_n_cycles,
)
from src.core.event_collector import EventCollector
from src.market_data.float_discovery_worker import get_float_discovery_worker
from src.market_data.float_provider import (
    read_float_cache_text, resolve_float_cache_path, float_cache_mtime_ns,
)
from src.news.batch_rss_adapter import BatchRssNewsIntelligenceProvider, OPERATIONAL_SCHEDULING_CONTRACT
from src.news.news_fetcher import Headline, RssFailureSummary, fetch_fast_headlines_for_symbols, fetch_headlines_for_symbols, symbol_relevance_match
from src.news.news_intelligence_contract import (
    NewsBatchResult,
    NewsCandidate,
    NewsEvidence,
    NewsEvidenceSummary,
    NewsRequest,
    RetrievalPolicy,
)
from src.news.news_intelligence_service import CanonicalNewsIntelligenceService
from src.news.issuer_relevance import evidence_issuer_relevance_verified as _evidence_issuer_relevance_verified
from src.news.news_heat import compute_news_heat_score
from src.news.news_normalizer import normalize_headlines
from src.news.rss_batch_runtime import (
    dedupe_bounded_headlines as _rss_dedupe_bounded_headlines,
    extended_tier_reserve_fraction as _rss_extended_tier_reserve_fraction,
    fast_tier_budget_seconds as _rss_fast_tier_budget_seconds,
    merge_rss_failure_summaries as _rss_merge_rss_failure_summaries,
    news_provider_status as _rss_news_provider_status,
    stage_elapsed_seconds as _rss_stage_elapsed_seconds,
    stage_remaining_seconds as _rss_stage_remaining_seconds,
)
from src.news.rss_registry import RSS_FAST_TRADING, RSS_PREP_EXTENDED
from src.preparation.context_builder import SymbolContext, build_symbol_context
from src.preparation.event_driven_refresh import RuntimeContextRegistry

from src.scanner.contracts import (
    SCANNER_GIT_SHA,
    SCANNER_VERSION,
    StockSelectionPolicy,
    policy_from_config,
)
from src.scanner.scanner_contract import (
    ScannerRequest,
    scanner_request_from_policy,
    validate_scanner_request,
)
from src.prep.premarket_prep_artifact import load_canonical_premarket_prep_artifact
from src.strategies.ross_momentum.strategy_policy import UniverseSource
from src.scanner.phase24_views import (
    DeepViewRow,
    FastViewRow,
    format_fast_view_lines,
    print_deep_view,
    print_fast_view,
)
from src.scanner.print_contract import print_scanner_contract, summarize_drop_reasons
from src.scanner.providers.base import ProviderConnectionError, ScannerDataProvider
from src.models.data_models import ScannerCandidate
from src.scanner.providers.factory import build_provider
from src.scanner.providers.mock_provider import MockScannerProvider
from src.scanner.ranking_registry import resolve_watchlist_selector
from src.scanner.result_models import CandidateMetrics, ScannerResult
from src.scanner import ross_readonly_rvol
from src.market_data.reference_resolver import CanonicalReferenceResolver, resolve_reference_bundle
from src.market_data.market_snapshot_enricher import MarketSnapshotEnricher
from src.market_data.candidate_identity import CandidateIdentity

from src.market_data.market_metrics_context import (
    build_market_metrics_context,
    log_market_metrics_context,
)
from src.market_data.session_pct_change import (
    canonical_session_label,
    normalize_session_label,
    resolve_market_session_context,
    resolve_market_session_label,
    resolve_session_diagnostics,
)
from src.core.time.calendar_session import resolve_calendar_session
from src.scanner.session_contract import attach_session_contract, build_canonical_session_contract
from src.strategies.strategy_registry import build_default_registry
from src.strategies.ross_momentum.policy import (
    CatalystStatus,
    FloatPolicy,
    FloatQuality,
    PricePolicy,
    PriceQuality,
    RossPolicy,
    assess_catalyst,
    log_catalyst_live_not_satisfied,
    log_catalyst_unavailable,
    log_catalyst_validation_bypass,
    log_validation_override_active,
    log_validation_override_blocked,
    normalize_run_mode,
    validation_override_allowed,
)


_FLOAT_CACHE_STATE: Dict[str, Any] = {
    "mtime_ns": None,
    "data": {},
}
_FLOAT_SOURCE_BY_SYMBOL: Dict[str, str] = {}
_FLOAT_CACHE_HIT_SYMBOLS: set[str] = set()
_REFERENCE_RESOLVER = CanonicalReferenceResolver()
_NEWS_CACHE: Dict[str, Dict[str, Any]] = {}
_PREV_WATCHLIST: set[str] = set()
_WATCHLIST_HASH: Optional[str] = None
_LAST_SESSION_LABEL: Optional[str] = None
_SCAN_CYCLE_COUNT = 0
_LAST_PRINT_CYCLE = 0
_LAST_BROKER_SCAN_TS: float | None = None
_LAST_SCANNER_PAYLOAD: Dict[str, Any] | None = None
_STRATEGY_REGISTRY = build_default_registry()
NEWS_AGE_MAX_MINUTES = 360
ETF_EXCLUDED_SYMBOLS = {"SPY", "QQQ", "DIA", "IWM"}
NY_TZ = ZoneInfo("America/New_York")
PR1050_FLOAT_DISCOVERY_MAX_PER_CYCLE = 15
PR1050_FLOAT_DISCOVERY_PROOF_FIELDS = (
    "float_discovery_requested_count",
    "float_discovery_success_count",
    "float_discovery_failed_count",
    "float_discovery_cache_hit_count",
    "float_discovery_same_cycle_rehydrated_count",
    "float_discovery_pending_count",
    "float_unknown_after_bounded_discovery_count",
    "symbols_rehydrated_from_same_cycle_float_discovery",
    "symbols_still_dropped_float_unknown",
)


def _scanner_reference_trace_symbols() -> set[str]:
    raw = os.environ.get("SCANNER_REFERENCE_TRACE_SYMBOLS", "")
    return {
        symbol.strip().upper()
        for symbol in raw.split(",")
        if symbol.strip()
    }


def _should_trace_scanner_symbol(symbol: str | None) -> bool:
    normalized = str(symbol or "").strip().upper()
    return bool(normalized) and normalized in _scanner_reference_trace_symbols()


def _emit_scanner_reference_trace(stage: str, context: Dict[str, Any]) -> None:
    symbol = str(context.get("symbol") or "").upper()
    if not _should_trace_scanner_symbol(symbol):
        return
    print(
        "[SCANNER][TRACE] "
        f"stage={stage} symbol={symbol} "
        f"conId={context.get('con_id') or context.get('conId')} "
        f"exchange={context.get('exchange')} primaryExchange={context.get('primary_exchange')} "
        f"identity_key={context.get('identity_key')} last={context.get('last_price')} close={context.get('close')} "
        f"reference_price={context.get('reference_price')} reference_source={context.get('reference_source')} "
        f"reference_resolved={context.get('reference_resolved')} pct_change={context.get('pct_change')} "
        f"pct_change_resolved={context.get('pct_change_resolved')} pct_source={context.get('pct_source')} "
        f"gap_pct_resolved={context.get('gap_pct_resolved')} avg_volume_20d={context.get('avg_volume_20d')} "
        f"adv20_resolved={context.get('adv20_resolved')} adv20_source={context.get('adv20_source')} "
        f"rvol={context.get('rvol')} rvol_discovery={context.get('rvol_discovery')} rvol_phase={context.get('rvol_phase')} "
        f"rvol_status={context.get('rvol_status')} focus_eligible={context.get('focus_eligible')} "
        f"execution_eligible={context.get('execution_eligible')} dq={context.get('data_quality_flags')}"
    )


def _context_identity(context: Dict[str, Any]) -> CandidateIdentity:
    return CandidateIdentity.from_mapping({
        "symbol": context.get("symbol"),
        "conId": context.get("con_id") or context.get("conId"),
        "secType": context.get("instrument_type") or context.get("secType") or "STK",
        "exchange": context.get("exchange") or "SMART",
        "primaryExchange": context.get("primary_exchange") or context.get("exchange"),
        "tradingClass": context.get("trading_class"),
        "currency": context.get("currency") or "USD",
        "localSymbol": context.get("local_symbol"),
    })


def _enrichment_audit_summary(evaluated_contexts: list[Dict[str, Any]]) -> dict[str, int]:
    return {
        "candidates": len(evaluated_contexts),
        "snapshot_ok": sum(1 for c in evaluated_contexts if any(c.get(k) is not None for k in ("last_price", "bid", "ask", "volume", "close"))),
        "reference_ok": sum(1 for c in evaluated_contexts if c.get("reference_price") is not None),
        "pct_ready": sum(1 for c in evaluated_contexts if c.get("pct_change") is not None),
        "gap_ready": sum(1 for c in evaluated_contexts if c.get("gap_pct_resolved") is not None),
        "rvol_ready": sum(1 for c in evaluated_contexts if c.get("rvol_discovery") is not None or c.get("rvol_phase") is not None),
        "float_ready": sum(1 for c in evaluated_contexts if c.get("float_shares") is not None),
        "identity_merge_failures": sum(1 for c in evaluated_contexts if c.get("identity_merge_failed")),
    }


def _gate_outcome_summary(watchlist_contexts: list[Dict[str, Any]]) -> dict[str, Any]:
    true_gate_pass_count = sum(
        1 for c in watchlist_contexts if not c.get("prep_seeded") and str(c.get("promotion_reason") or "LIVE_SCAN") != "PREP_CONTEXT_BACKFILL"
    )
    backfill_count = sum(1 for c in watchlist_contexts if str(c.get("promotion_reason") or "") == "PREP_CONTEXT_BACKFILL")
    seeded_count = sum(1 for c in watchlist_contexts if c.get("prep_seeded"))
    degraded_fallback_survivors = sum(
        1 for c in watchlist_contexts if c.get("reference_degraded") or c.get("degraded_pct_change") or c.get("degraded_rvol")
    )
    focus_eligible_count = sum(1 for c in watchlist_contexts if c.get("focus_eligible"))
    execution_eligible_count = sum(1 for c in watchlist_contexts if c.get("execution_eligible"))
    all_backfilled = bool(watchlist_contexts) and backfill_count == len(watchlist_contexts)
    return {
        "true_gate_pass_count": true_gate_pass_count,
        "backfill_count": backfill_count,
        "seeded_count": seeded_count,
        "degraded_fallback_survivor_count": degraded_fallback_survivors,
        "focus_eligible_count": focus_eligible_count,
        "execution_eligible_count": execution_eligible_count,
        "all_backfilled": all_backfilled,
    }


def _ordered_unique_symbols(values: Iterable[Any]) -> List[str]:
    symbols: List[str] = []
    seen: Set[str] = set()
    for value in values:
        if isinstance(value, dict):
            raw = value.get("symbol")
        else:
            raw = getattr(value, "symbol", value)
        symbol = str(raw or "").strip().upper()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _is_context_only_watchlist_row(context: Dict[str, Any], live_top_symbols: Set[str]) -> bool:
    symbol = str(context.get("symbol") or "").strip().upper()
    if not symbol:
        return False

    promotion_reason = str(context.get("promotion_reason") or "").strip().upper()
    watchlist_source = str(context.get("watchlist_source") or "").strip().upper()
    declared_live = promotion_reason == "LIVE_SCAN" or watchlist_source == "LIVE_SCAN"
    if promotion_reason == "PREP_CONTEXT_BACKFILL":
        return True
    if watchlist_source == "PREP_SEEDED":
        return True
    if bool(context.get("prep_seeded")) and bool(context.get("live_confirmation_pending")):
        return True
    if symbol not in live_top_symbols and not declared_live:
        return True
    return False


def _scanner_contract_view(
    *,
    top_n_symbols: Iterable[Any],
    watchlist_contexts: List[Dict[str, Any]],
    focus_symbols: Iterable[Any],
    requested_top_n: int | None = None,
) -> dict[str, Any]:
    live_top_symbols = _ordered_unique_symbols(top_n_symbols)
    live_top_set = set(live_top_symbols)
    live_watchlist_symbols: List[str] = []
    prep_context_symbols: List[str] = []

    for context in watchlist_contexts:
        symbol = str(context.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        if _is_context_only_watchlist_row(context, live_top_set):
            if symbol not in prep_context_symbols:
                prep_context_symbols.append(symbol)
            continue
        if symbol not in live_watchlist_symbols:
            live_watchlist_symbols.append(symbol)

    restored_watchlist_symbols = _ordered_unique_symbols(watchlist_contexts)
    focus = _ordered_unique_symbols(focus_symbols)
    live_watchlist_set = set(live_watchlist_symbols)
    focus_subset_valid = set(focus).issubset(live_watchlist_set)
    contract_valid = (
        0 <= len(focus) <= len(live_watchlist_symbols) <= len(live_top_symbols)
        and focus_subset_valid
    )

    return {
        "contract_scope": "LIVE_SCANNER_SELECTION",
        "top_n": len(live_top_symbols),
        "requested_top_n": requested_top_n,
        "watchlist_k": len(live_watchlist_symbols),
        "focus_m": len(focus),
        "contract_valid": contract_valid,
        "focus_subset_of_live_watchlist": focus_subset_valid,
        "top_n_symbols": live_top_symbols,
        "live_scanner_watchlist_k_symbols": live_watchlist_symbols,
        "prep_context_watchlist_symbols": prep_context_symbols,
        "restored_watchlist_symbols": restored_watchlist_symbols,
        "restored_watchlist_count": len(restored_watchlist_symbols),
    }


def _apply_non_operational_backfill_markers(
    watchlist_contexts: list[Dict[str, Any]],
    *,
    qualification_dead: bool,
) -> None:
    if not qualification_dead:
        return
    for context in watchlist_contexts:
        if str(context.get("promotion_reason") or "") != "PREP_CONTEXT_BACKFILL":
            continue
        flags = context.setdefault("data_quality_flags", [])
        if "NON_OPERATIONAL_BACKFILL" not in flags:
            flags.append("NON_OPERATIONAL_BACKFILL")
        context["scanner_operational"] = False
        context["qualification_dead"] = True
        context["non_operational_carryover"] = True

from src.strategies.ross_momentum.policy.catalyst_policy import (
    CATALYST_KEYWORDS, CATALYST_KEYWORD_FORMS, DILUTION_KEYWORDS, unresolved_issuer_news,
    classify_headline, detect_dilution, assess_issuer_event, select_qualification_evidence, issuer_event_time_state, ROSS_ISSUER_EVENT_PROFILE,
)
SESSION_DEFAULT_FOCUS_THRESHOLDS: dict[str, int] = {
    "RTH_OPEN": 250_000,
    "RTH_MID": 300_000,
    "RTH_CLOSE": 500_000,
}


@dataclass(frozen=True)
class GateThresholds:
    min_price: float
    max_price: float
    min_pct_change: float
    max_pct_change: Optional[float]
    watchlist_rvol_min: float
    focus_rvol_min: float
    focus_volume_min: int
    focus_volume_min_early_rth: int
    focus_volume_min_early_rth_ratio: float
    min_volume: int
    min_premarket_volume: int
    max_float: int
    spread_max_pct: Optional[float]
    min_dollar_volume: Optional[float]
    require_price: bool
    require_bid_ask: bool
    require_catalyst: bool
    allow_halts: bool
    allow_ssr: bool
    allow_unknown_float: bool
    session_focus_volume_min: Dict[str, int] = field(default_factory=dict)
    min_premarket_volume_threshold: int = 5_000
    focus_pct_change_min: float = 10.0
    live_quality_pct_change_min: float = 10.0
    live_quality_min_price: float = 2.0
    preferred_price_min: float = 5.0
    preferred_price_max: float = 10.0
    live_quality_required: bool = True
    validation_override_active: bool = False
    run_mode: str = "LIVE"
    ross_paper_volume_required: bool = False
    ross_daily_volume: bool = False


@dataclass(frozen=True)
class RuntimeThresholdResolution:
    watchlist_rvol_min: float
    watchlist_rvol_source: str
    focus_rvol_min: float
    focus_rvol_source: str
    spread_max_pct: Optional[float]
    spread_max_pct_source: str
    allow_unknown_float: bool
    allow_unknown_float_source: str
    session_label: str
    watchlist_pct_change_min: float
    focus_pct_change_min: float
    live_quality_pct_change_min: float
    live_quality_required: bool
    validation_override_active: bool
    run_mode: str


@dataclass(frozen=True)
class NewsDiagnostics:
    news_degraded: bool
    news_gate_bypassed: bool
    failure_reason: Optional[str]
    rss_sources: int
    rss_failures: int
    rss_failure_summary: Dict[str, Dict[str, int]]
    provider_status: str = "not_requested"
    result_status_counts: Dict[str, int] = field(default_factory=dict)
    symbols_by_status: Dict[str, List[str]] = field(default_factory=dict)
    tier_source_counts: Dict[str, int] = field(default_factory=dict)
    tier_match_counts: Dict[str, int] = field(default_factory=dict)
    extended_fallback_requested: bool = False
    extended_fallback_symbol_count: int = 0
    ticker_token_match_count: int = 0
    company_name_match_count: int = 0
    description_summary_match_count: int = 0
    qualifying_headline_count: int = 0
    non_qualifying_headline_count: int = 0
    max_entries_per_symbol: int = 0
    total_news_budget_seconds: float = 0.0
    news_elapsed_seconds: float = 0.0
    news_budget_exhausted: bool = False
    fast_budget_seconds: float = 0.0
    extended_budget_seconds: float = 0.0
    extended_budget_reserved_seconds: float = 0.0
    fast_budget_exhausted: bool = False
    extended_budget_exhausted: bool = False
    fast_sources_attempted_count: int = 0
    extended_sources_attempted_count: int = 0
    sources_skipped_due_to_budget_count: int = 0
    symbols_unresolved_at_budget_exhaustion: List[str] = field(default_factory=list)
    news_source_mode: str = "not_requested"
    cache_state: str = "not_checked"
    cache_hits_by_symbol: Dict[str, int] = field(default_factory=dict)
    cache_hit_symbols: List[str] = field(default_factory=list)
    stale_cache_miss_symbols: List[str] = field(default_factory=list)
    cache_miss_symbols: List[str] = field(default_factory=list)
    prep_reuse_symbols: List[str] = field(default_factory=list)
    prep_stale_symbols: List[str] = field(default_factory=list)
    refresh_requested_count: int = 0
    refresh_symbols: List[str] = field(default_factory=list)
    source_provenance_by_symbol: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    match_types_by_symbol: Dict[str, List[str]] = field(default_factory=dict)
    reliability_by_symbol: Dict[str, Optional[float]] = field(default_factory=dict)
    heat_by_symbol: Dict[str, Optional[float]] = field(default_factory=dict)
    velocity_by_symbol: Dict[str, Dict[str, Optional[int]]] = field(default_factory=dict)
    evidence_count_by_symbol: Dict[str, int] = field(default_factory=dict)
    freshest_evidence_age_seconds_by_symbol: Dict[str, Optional[float]] = field(default_factory=dict)
    cache_read_failed: bool = False
    cache_write_failed: bool = False
    news_intelligence_diagnostics: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RossSymbolState:
    symbol: str
    current_rank: Optional[int] = None
    last_rank: Optional[int] = None
    first_seen_utc: str = ""
    last_seen_utc: str = ""
    last_session: str = ""
    evaluation_stale_after_cycle: int = 0
    last_evaluated_cycle: int = 0
    watch_pass_reasons: list[str] = field(default_factory=list)
    focus_ready_reasons: list[str] = field(default_factory=list)
    rejection_reason: Optional[str] = None
    rejection_stale_after_cycle: int = 0
    float_class: Optional[str] = None


@dataclass
class RossDailyState:
    trading_day: str
    top_universe: Dict[str, RossSymbolState] = field(default_factory=dict)
    watchlist_k: Dict[str, RossSymbolState] = field(default_factory=dict)
    focus_m: Dict[str, RossSymbolState] = field(default_factory=dict)
    rejected_tracked: Dict[str, RossSymbolState] = field(default_factory=dict)


_ROSS_DAILY_STATE: Optional[RossDailyState] = None
_PERSISTENT_PROVIDER: ScannerDataProvider | None = None
_PERSISTENT_PROVIDER_SOURCE: str | None = None
_RUNTIME_CONTEXT_REGISTRY = RuntimeContextRegistry()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _is_mock_scanner_mode() -> bool:
    return str(get_config("SCANNER_DATA_SOURCE") or "").strip().upper() == "MOCK"


def reset_scanner_runtime_state(
    *,
    clear_persistent_provider: bool = True,
    suppress_disconnect_errors: bool = True,
) -> None:
    """Reset scanner module runtime globals to avoid cross-test/runtime leakage."""
    global _WATCHLIST_HASH, _LAST_SESSION_LABEL, _SCAN_CYCLE_COUNT, _LAST_PRINT_CYCLE, _PERSISTENT_PROVIDER, _PERSISTENT_PROVIDER_SOURCE, _ROSS_DAILY_STATE, _LAST_BROKER_SCAN_TS, _LAST_SCANNER_PAYLOAD
    _PREV_WATCHLIST.clear()
    _WATCHLIST_HASH = None
    _LAST_SESSION_LABEL = None
    _SCAN_CYCLE_COUNT = 0
    _LAST_PRINT_CYCLE = 0
    _LAST_BROKER_SCAN_TS = None
    _LAST_SCANNER_PAYLOAD = None
    _ROSS_DAILY_STATE = None
    if clear_persistent_provider:
        from src.market_data.float_discovery_worker import shutdown_float_discovery_workers
        workers_stopped = shutdown_float_discovery_workers()
        if _PERSISTENT_PROVIDER is not None:
            try:
                _PERSISTENT_PROVIDER.disconnect()
            except Exception:
                if not suppress_disconnect_errors:
                    raise
        _PERSISTENT_PROVIDER = None
        _PERSISTENT_PROVIDER_SOURCE = None
        if not workers_stopped:
            raise RuntimeError("Float discovery worker shutdown incomplete")


def _safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default




def _compute_quote_validity_contract(context: Dict[str, Any]) -> Dict[str, Any]:
    session = normalize_session_label(str(context.get("session") or ""))

    last_price = _safe_float(context.get("last_price"), None)
    bid = _safe_float(context.get("bid"), None)
    ask = _safe_float(context.get("ask"), None)
    pct_change = _safe_float(context.get("pct_change"), None)

    reference_price = context.get("reference_price") or context.get("prev_close") or context.get("ref_close_rth")
    reference_price = _safe_float(reference_price, None)

    has_valid_last = last_price is not None and last_price > 0
    has_valid_bid = bid is not None and bid > 0
    has_valid_ask = ask is not None and ask > 0
    has_valid_reference = reference_price is not None and reference_price > 0
    has_pct_change = pct_change is not None

    scanner_valid = has_valid_last or has_pct_change
    momentum_valid = has_valid_last and has_valid_reference
    execution_valid = has_valid_last and has_valid_bid and has_valid_ask

    if session in {"RTH_OPEN", "RTH_MID", "RTH_LATE"}:
        if not (has_valid_last or has_pct_change):
            scanner_valid = False

    existing_integrity_state = str(context.get("quote_integrity_state") or "").strip()
    if existing_integrity_state:
        integrity_state = existing_integrity_state
    else:
        integrity_state = "VALID" if has_valid_last else "INVALID"

    integrity_flags = list(context.get("integrity_flags") or context.get("data_integrity_flags") or [])

    quote_contract = {
        "scanner_valid": scanner_valid,
        "momentum_valid": momentum_valid,
        "execution_valid": execution_valid,
        "integrity_state": integrity_state,
        "integrity_flags": integrity_flags,
    }

    context["quote_integrity_state"] = integrity_state
    context["data_integrity_flags"] = integrity_flags
    context["quote_usability_state"] = (
        "EXECUTION_OK"
        if execution_valid
        else "MOMENTUM_OK"
        if momentum_valid
        else "SCANNER_ONLY"
        if scanner_valid
        else "INVALID"
    )
    context["quote_contract"] = quote_contract

    print(
        "[QUOTE_POLICY] "
        f"symbol={context.get('symbol')} scanner_valid={scanner_valid} "
        f"momentum_valid={momentum_valid} execution_valid={execution_valid} "
        f"usability={context['quote_usability_state']}"
    )
    return quote_contract

def _is_unsubscribed_market_data_error(exc: Exception) -> bool:
    message = str(exc).lower()
    if not message:
        return False
    keywords = (
        "market data subscription",
        "not subscribed",
        "no market data",
        "market data permissions",
        "not authorized",
    )
    return any(keyword in message for keyword in keywords)


def _market_session_label_utc(now: datetime) -> str:
    return resolve_market_session_label(now)


def _market_session_context_utc(now: datetime):
    return resolve_market_session_context(now)


def _print_symbol_limits(
    scanner_mode: str,
    provider_source: str,
    policy: StockSelectionPolicy,
    requested_top_n: Optional[int] = None,
) -> Dict[str, Any]:
    limit_keys = [
        "IBKR_MAX_SYMBOLS_PER_CYCLE",
        "SCANNER_TEACHING_SYMBOL_CAP",
    ]
    records = {key: get_config_record(key) for key in limit_keys}
    print("[SCANNER][LIMITS] Symbol limits (value/source/env)")
    for key in limit_keys:
        record = records[key]
        env = record.env or "-"
        print(f"[SCANNER][LIMITS] {key}={record.value} source={record.source} env={env}")
    resolved_top_n = int(requested_top_n or policy.top_gainers_n)
    print(
        "[SCANNER][LIMITS] Policy caps "
        f"top_gainers_n={policy.top_gainers_n} "
        f"watchlist_k={policy.watchlist_limit_k} "
        f"focus_m={policy.focus_limit_m} "
        f"max_symbols_per_cycle={policy.max_symbols_per_cycle}"
    )
    if requested_top_n and requested_top_n != policy.top_gainers_n:
        print(f"[SCANNER][LIMITS] Universe override top_n={requested_top_n}")

    resolved = resolved_top_n
    reductions: list[str] = []
    if policy.max_symbols_per_cycle and resolved > policy.max_symbols_per_cycle:
        reductions.append(f"policy_max_symbols({policy.max_symbols_per_cycle})")
        resolved = policy.max_symbols_per_cycle
    if scanner_mode == "TEACHING":
        teaching_cap = int(records["SCANNER_TEACHING_SYMBOL_CAP"].value)
        if teaching_cap and resolved > teaching_cap:
            reductions.append(f"teaching_cap({teaching_cap})")
            resolved = teaching_cap
    if provider_source == "IBKR":
        ibkr_cap = int(records["IBKR_MAX_SYMBOLS_PER_CYCLE"].value)
        if ibkr_cap and resolved > ibkr_cap:
            reductions.append(f"ibkr_snapshot_cap({ibkr_cap})")
            resolved = ibkr_cap

    watchlist_limit = int(policy.watchlist_limit_k)
    focus_limit = int(policy.focus_limit_m)
    if watchlist_limit and focus_limit > watchlist_limit:
        focus_limit = watchlist_limit
    print(
        "[SCANNER][LIMITS] "
        f"requested_top_n={resolved_top_n} requested_top_n_source=scanner_request_or_policy "
        f"broker_rows_requested={resolved} broker_rows_source=resolved_symbol_limit "
        f"effective_internal_processing_limit={resolved} effective_limit_source=resolved_symbol_limit "
        f"reductions={reductions or ['none']}"
    )
    print(f"[SCANNER][LIMITS] Focus list limit={focus_limit}")

    _LAST_SCANNER_PAYLOAD = {
        "resolved_symbol_limit": resolved,
        "reductions": reductions,
        "watchlist_limit": watchlist_limit,
        "focus_limit": focus_limit,
    }
    return _LAST_SCANNER_PAYLOAD


def _watchlist_hash(symbols: list[str], focus: list[str]) -> str:
    payload = json.dumps({"watchlist": symbols, "focus": focus}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _should_print_watchlist(
    *,
    watchlist_changed: bool,
    session_label: str,
    cycle_count: int,
) -> bool:
    global _LAST_PRINT_CYCLE, _LAST_SESSION_LABEL
    every_n = max(int(get_watchlist_print_every_n_cycles()), 1)
    session_changed = _LAST_SESSION_LABEL is not None and session_label != _LAST_SESSION_LABEL
    if watchlist_changed or session_changed:
        return True
    return (cycle_count - _LAST_PRINT_CYCLE) >= every_n


def _load_float_cache(path: Path) -> Dict[str, Dict[str, Any]]:
    try:
        data = read_float_cache_text(path)
        parsed = json.loads(data)
        if isinstance(parsed, dict):
            parsed.pop("_meta", None)
            normalized: Dict[str, Dict[str, Any]] = {}
            for k, v in parsed.items():
                if isinstance(v, dict):
                    value = v.get("float")
                    if value is None:
                        value = v.get("float_value")
                    if not isinstance(value, (int, float)):
                        continue
                    source = v.get("source")
                    if source is None:
                        source = v.get("float_source")
                    timestamp = v.get("timestamp")
                    if timestamp is None:
                        timestamp = v.get("float_asof")
                    if source is None:
                        print(f"[FLOAT][PROVENANCE] symbol={k} reason=schema_invalid detail=missing_source")
                        continue
                    if isinstance(timestamp, str):
                        try:
                            parsed_asof = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                            if parsed_asof.tzinfo is None:
                                parsed_asof = parsed_asof.replace(tzinfo=timezone.utc)
                            if datetime.now(timezone.utc) - parsed_asof > timedelta(days=7):
                                print(f"[FLOAT][PROVENANCE] symbol={k} reason=stale tolerated=True")
                        except ValueError:
                            pass
                    normalized[k] = {
                        "float_value": int(value),
                        "float_source": str(source),
                        "float_asof": timestamp,
                    }
            print(f"[FLOAT][CACHE_LOAD] path={resolve_float_cache_path(path)} entries={len(normalized)}")
            return normalized
    except Exception:
        print(f"[FLOAT][CACHE_LOAD] path={resolve_float_cache_path(path)} entries=0")
        return {}
    print(f"[FLOAT][CACHE_LOAD] path={resolve_float_cache_path(path)} entries=0")
    return {}


def _resolve_float_cache_path() -> Path:
    path = Path(get_config("SCANNER_FLOAT_CACHE_FILE"))
    print(f"[FLOAT][CACHE_PATH] path={resolve_float_cache_path(path)}")
    return path


def _empty_float_discovery_proof() -> Dict[str, Any]:
    return {
        "float_discovery_requested_count": 0,
        "float_discovery_success_count": 0,
        "float_discovery_failed_count": 0,
        "float_discovery_cache_hit_count": 0,
        "float_discovery_same_cycle_rehydrated_count": 0,
        "float_discovery_pending_count": 0,
        "float_unknown_after_bounded_discovery_count": 0,
        "symbols_rehydrated_from_same_cycle_float_discovery": [],
        "symbols_still_dropped_float_unknown": [],
        "symbols_pending_same_cycle_float_discovery": [],
        "symbols_failed_same_cycle_float_discovery": [],
        "max_same_cycle_float_discovery_requests": PR1050_FLOAT_DISCOVERY_MAX_PER_CYCLE,
    }


def _dedupe_sorted_symbols(values: Iterable[Any]) -> list[str]:
    return sorted({str(value or "").upper().strip() for value in values if str(value or "").strip()})


def _usable_market_data_for_float_discovery(context: Dict[str, Any]) -> bool:
    if context.get("snapshot_timeout") or context.get("snapshot_error"):
        return False
    last_price = _safe_float(context.get("last_price"), None)
    bid = _safe_float(context.get("bid"), None)
    ask = _safe_float(context.get("ask"), None)
    volume = _safe_float(context.get("volume"), None)
    return bool(
        last_price is not None
        and last_price > 0.0
        and bid is not None
        and bid > 0.0
        and ask is not None
        and ask > 0.0
        and ask >= bid
        and volume is not None
        and volume > 0.0
    )


def _float_cache_entry_from_discovery(value: int, source: str, asof: Any = None) -> Dict[str, Any]:
    return {
        "float_value": int(value),
        "float_source": str(source or "DISCOVERY"),
        "float_asof": asof or datetime.now(timezone.utc).isoformat(),
    }


def _rehydrate_context_float(
    context: Dict[str, Any],
    entry: Dict[str, Any],
    *,
    same_cycle: bool,
    cache_hit: bool,
) -> bool:
    global _FLOAT_SOURCE_BY_SYMBOL, _FLOAT_CACHE_HIT_SYMBOLS
    value = entry.get("float_value") if isinstance(entry, dict) else None
    value_float = _safe_float(value, None)
    if value_float is None or value_float <= 0:
        return False
    symbol = str(context.get("symbol") or "").upper().strip()
    source = str(entry.get("float_source") or "DISCOVERY")
    asof = entry.get("float_asof")
    context["float_shares"] = int(value_float)
    context["float_source"] = source
    context["float_asof"] = asof
    context["float_cache_hit"] = bool(cache_hit)
    context["float_class"] = _classify_float(int(value_float))
    context["float_discovery_same_cycle_rehydrated"] = bool(same_cycle)
    flags = list(context.get("data_quality_flags", []) or [])
    context["data_quality_flags"] = [flag for flag in flags if flag != "FLOAT_UNKNOWN"]
    if symbol:
        _FLOAT_SOURCE_BY_SYMBOL[symbol] = source
        if cache_hit:
            _FLOAT_CACHE_HIT_SYMBOLS.add(symbol)
    print(
        "[FLOAT][SAME_CYCLE_REHYDRATE] "
        f"symbol={symbol} value={int(value_float)} source={source} cache_hit={bool(cache_hit)}"
    )
    return True


def _float_cache_mtime_ns(path: Path) -> int | None:
    try:
        return float_cache_mtime_ns(path)
    except Exception:
        return None


def _refresh_float_cache_from_disk_if_changed(
    *,
    float_cache: Dict[str, Dict[str, Any]],
    cache_path: Path,
) -> bool:
    global _FLOAT_CACHE_STATE
    file_mtime_ns = _float_cache_mtime_ns(cache_path)
    path_key = str(resolve_float_cache_path(cache_path))
    if _FLOAT_CACHE_STATE.get("path") == path_key and _FLOAT_CACHE_STATE.get("mtime_ns") == file_mtime_ns:
        return False

    refreshed = _load_float_cache(cache_path)
    float_cache.clear()
    float_cache.update(refreshed)
    _FLOAT_CACHE_STATE = {"path": path_key, "mtime_ns": file_mtime_ns, "data": float_cache}
    print(
        "[FLOAT][CACHE_REFRESH] "
        f"path={resolve_float_cache_path(cache_path)} entries={len(float_cache)} reason=same_cycle_cache_change"
    )
    return True


def _parse_float_cache_asof(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _float_cache_entry_from_current_cycle(
    entry: Dict[str, Any],
    *,
    cycle_started_at_utc: datetime,
) -> bool:
    parsed_asof = _parse_float_cache_asof(entry.get("float_asof"))
    if parsed_asof is None:
        return False
    cycle_start = cycle_started_at_utc
    if cycle_start.tzinfo is None:
        cycle_start = cycle_start.replace(tzinfo=timezone.utc)
    cycle_start = cycle_start.astimezone(timezone.utc)
    return parsed_asof >= cycle_start - timedelta(seconds=1)


def _record_same_cycle_float_cache_rehydration(
    proof: Dict[str, Any],
    *,
    symbol: str,
    cache_used: bool,
) -> None:
    rehydrated = _dedupe_sorted_symbols(
        proof.get("symbols_rehydrated_from_same_cycle_float_discovery", [])
    )
    if symbol in rehydrated:
        return

    proof["float_discovery_success_count"] = int(proof.get("float_discovery_success_count", 0) or 0) + 1
    if cache_used:
        proof["float_discovery_cache_hit_count"] = int(proof.get("float_discovery_cache_hit_count", 0) or 0) + 1
    proof["float_discovery_same_cycle_rehydrated_count"] = (
        int(proof.get("float_discovery_same_cycle_rehydrated_count", 0) or 0) + 1
    )
    proof.setdefault("symbols_rehydrated_from_same_cycle_float_discovery", []).append(symbol)

    failed_symbols = _dedupe_sorted_symbols(proof.get("symbols_failed_same_cycle_float_discovery", []))
    if symbol in failed_symbols:
        proof["symbols_failed_same_cycle_float_discovery"] = [
            failed for failed in failed_symbols if failed != symbol
        ]
        proof["float_discovery_failed_count"] = max(
            0,
            int(proof.get("float_discovery_failed_count", 0) or 0) - 1,
        )


def _consume_same_cycle_float_cache_update(
    context: Dict[str, Any],
    *,
    float_cache: Dict[str, Dict[str, Any]],
    cache_path: Path,
    proof: Dict[str, Any],
    cycle_started_at_utc: datetime,
    runtime_bound_reached: Callable[[str], bool] | None = None,
) -> bool:
    symbol = str(context.get("symbol") or "").upper().strip()
    if not symbol or context.get("float_shares") is not None:
        return False
    if runtime_bound_reached is not None and runtime_bound_reached("same_cycle_float_cache_rehydrate"):
        return False

    _refresh_float_cache_from_disk_if_changed(float_cache=float_cache, cache_path=cache_path)
    entry = float_cache.get(symbol)
    if not isinstance(entry, dict):
        return False
    if not _float_cache_entry_from_current_cycle(entry, cycle_started_at_utc=cycle_started_at_utc):
        return False

    if _rehydrate_context_float(context, entry, same_cycle=True, cache_hit=False):
        _record_same_cycle_float_cache_rehydration(proof, symbol=symbol, cache_used=False)
        return True
    return False


def _attempt_same_cycle_float_discovery(
    context: Dict[str, Any],
    *,
    float_cache: Dict[str, Dict[str, Any]],
    cache_path: Path,
    proof: Dict[str, Any],
) -> None:
    global _FLOAT_CACHE_STATE
    symbol = str(context.get("symbol") or "").upper().strip()
    if not symbol or context.get("float_shares") is not None:
        return
    if not _usable_market_data_for_float_discovery(context):
        return
    if int(proof.get("float_discovery_requested_count", 0) or 0) >= PR1050_FLOAT_DISCOVERY_MAX_PER_CYCLE:
        proof["float_discovery_pending_count"] = int(proof.get("float_discovery_pending_count", 0) or 0) + 1
        proof.setdefault("symbols_pending_same_cycle_float_discovery", []).append(symbol)
        print(f"[FLOAT][SAME_CYCLE_DISCOVERY] symbol={symbol} status=PENDING reason=BOUNDED_LIMIT")
        return

    proof["float_discovery_requested_count"] = int(proof.get("float_discovery_requested_count", 0) or 0) + 1
    worker = get_float_discovery_worker(cache_path)
    discover_now = getattr(worker, "discover_now", None)
    if discover_now is None:
        proof["float_discovery_failed_count"] = int(proof.get("float_discovery_failed_count", 0) or 0) + 1
        proof.setdefault("symbols_failed_same_cycle_float_discovery", []).append(symbol)
        print(f"[FLOAT][SAME_CYCLE_DISCOVERY] symbol={symbol} status=FAILED reason=WORKER_UNSUPPORTED")
        return

    try:
        result = discover_now(symbol)
    except Exception as exc:
        proof["float_discovery_failed_count"] = int(proof.get("float_discovery_failed_count", 0) or 0) + 1
        proof.setdefault("symbols_failed_same_cycle_float_discovery", []).append(symbol)
        print(f"[FLOAT][SAME_CYCLE_DISCOVERY] symbol={symbol} status=FAILED reason={type(exc).__name__}")
        return

    value = getattr(result, "value", None)
    value_float = _safe_float(value, None)
    source = str(getattr(result, "source", "DISCOVERY") or "DISCOVERY")
    cache_used = bool(getattr(result, "cache_used", False))
    if value_float is None or value_float <= 0:
        proof["float_discovery_failed_count"] = int(proof.get("float_discovery_failed_count", 0) or 0) + 1
        proof.setdefault("symbols_failed_same_cycle_float_discovery", []).append(symbol)
        print(f"[FLOAT][SAME_CYCLE_DISCOVERY] symbol={symbol} status=FAILED source={source}")
        return

    proof["float_discovery_success_count"] = int(proof.get("float_discovery_success_count", 0) or 0) + 1
    if cache_used:
        proof["float_discovery_cache_hit_count"] = int(proof.get("float_discovery_cache_hit_count", 0) or 0) + 1
    entry = _float_cache_entry_from_discovery(int(value_float), source)
    float_cache[symbol] = entry
    _FLOAT_CACHE_STATE["data"] = float_cache
    if _rehydrate_context_float(context, entry, same_cycle=True, cache_hit=cache_used):
        proof["float_discovery_same_cycle_rehydrated_count"] = int(proof.get("float_discovery_same_cycle_rehydrated_count", 0) or 0) + 1
        proof.setdefault("symbols_rehydrated_from_same_cycle_float_discovery", []).append(symbol)


def _finalize_float_discovery_proof(
    proof: Dict[str, Any],
    drop_ledger: Dict[str, str],
) -> Dict[str, Any]:
    finalized = dict(proof)
    still_unknown = _dedupe_sorted_symbols(
        symbol for symbol, reason in drop_ledger.items() if reason == "DROP_FLOAT_UNKNOWN"
    )
    finalized["symbols_rehydrated_from_same_cycle_float_discovery"] = _dedupe_sorted_symbols(
        finalized.get("symbols_rehydrated_from_same_cycle_float_discovery", [])
    )
    finalized["symbols_still_dropped_float_unknown"] = still_unknown
    finalized["float_unknown_after_bounded_discovery_count"] = len(still_unknown)
    finalized["symbols_pending_same_cycle_float_discovery"] = _dedupe_sorted_symbols(
        finalized.get("symbols_pending_same_cycle_float_discovery", [])
    )
    finalized["symbols_failed_same_cycle_float_discovery"] = _dedupe_sorted_symbols(
        finalized.get("symbols_failed_same_cycle_float_discovery", [])
    )
    for field_name in PR1050_FLOAT_DISCOVERY_PROOF_FIELDS:
        finalized.setdefault(field_name, [] if field_name.startswith("symbols_") else 0)
    return finalized


def _float_focus_failure_diagnostics(
    *,
    evaluated_contexts: List[Dict[str, Any]],
    watchlist_contexts: List[Dict[str, Any]],
    focus_symbols: List[str],
    drop_ledger: Dict[str, str],
) -> Dict[str, Any]:
    context_by_symbol = {str(context.get("symbol") or "").upper(): context for context in evaluated_contexts if context.get("symbol")}
    usable_market_data_symbols = {
        symbol for symbol, context in context_by_symbol.items() if _usable_market_data_for_float_discovery(context)
    }
    market_data_drop_reasons = {
        "DROP_QUOTE_UNAVAILABLE",
        "DROP_MD_CONFLICT",
        "DROP_UNSUBSCRIBED_MARKET_DATA",
        "DROP_SNAPSHOT_TIMEOUT",
        "DROP_MISSING_PRICE",
        "DROP_MISSING_BID_ASK",
        "DATA_QUALITY_FAIL_SNAPSHOT",
    }
    rvol_drop_reasons = {"DROP_MISSING_RVOL", "DROP_RVOL_DISCOVERY", "DROP_RVOL_FOCUS"}
    focus_drop_by_symbol = {
        str(context.get("symbol") or "").upper(): str(context.get("focus_drop_reason") or "")
        for context in watchlist_contexts
        if context.get("symbol") and context.get("focus_drop_reason")
    }
    missing_market_data_symbols = _dedupe_sorted_symbols(
        symbol
        for symbol, context in context_by_symbol.items()
        if symbol not in usable_market_data_symbols or drop_ledger.get(symbol) in market_data_drop_reasons
    )
    unknown_float_symbols = _dedupe_sorted_symbols(
        symbol
        for symbol, reason in drop_ledger.items()
        if reason == "DROP_FLOAT_UNKNOWN" and symbol in usable_market_data_symbols
    )
    over_float_symbols = _dedupe_sorted_symbols(
        symbol
        for symbol, reason in drop_ledger.items()
        if reason == "DROP_FLOAT_MAX" and symbol in usable_market_data_symbols
    )
    rvol_failure_symbols = _dedupe_sorted_symbols(
        symbol
        for symbol, reason in {**drop_ledger, **focus_drop_by_symbol}.items()
        if reason in rvol_drop_reasons and symbol in usable_market_data_symbols
    )
    catalyst_failure_symbols = _dedupe_sorted_symbols(
        symbol
        for symbol, reason in focus_drop_by_symbol.items()
        if reason in _CATALYST_FOCUS_DROPS and symbol in usable_market_data_symbols
    )
    if focus_symbols:
        focus_empty_explanation = "FOCUS_M_POPULATED"
    elif focus_drop_by_symbol and all(reason == "DROP_STALE_MARKET_DATA" for reason in focus_drop_by_symbol.values()):
        focus_empty_explanation = "STALE_MARKET_DATA_AT_FOCUS"
    elif catalyst_failure_symbols:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_CATALYST_NEWS_FAILURE"
    elif rvol_failure_symbols and focus_drop_by_symbol:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_RVOL_FAILURE"
    elif focus_drop_by_symbol:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_NO_ROSS_QUALITY_FOCUS_CANDIDATE"
    elif unknown_float_symbols:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_UNKNOWN_FLOAT"
    elif over_float_symbols:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_OVER_FLOAT"
    elif rvol_failure_symbols:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_RVOL_FAILURE"
    elif usable_market_data_symbols:
        focus_empty_explanation = "USABLE_MARKET_DATA_BUT_NO_ROSS_QUALITY_FOCUS_CANDIDATE"
    else:
        focus_empty_explanation = "MISSING_MARKET_DATA"
    return {
        "symbols_with_usable_market_data": sorted(usable_market_data_symbols),
        "missing_market_data_symbols": missing_market_data_symbols,
        "usable_market_data_but_unknown_float_symbols": unknown_float_symbols,
        "usable_market_data_but_over_float_symbols": over_float_symbols,
        "usable_market_data_but_rvol_failure_symbols": rvol_failure_symbols,
        "usable_market_data_but_catalyst_news_failure_symbols": catalyst_failure_symbols,
        "focus_empty_explanation": focus_empty_explanation,
        "focus_drop_reason_counts": dict(Counter(reason for reason in focus_drop_by_symbol.values() if reason)),
    }


def _bootstrap_float_cache(
    symbols: Iterable[str],
    provider: ScannerDataProvider,
) -> Dict[str, Dict[str, Any]]:
    global _FLOAT_CACHE_STATE, _FLOAT_SOURCE_BY_SYMBOL, _FLOAT_CACHE_HIT_SYMBOLS
    cache_path = _resolve_float_cache_path()

    file_mtime_ns = _float_cache_mtime_ns(cache_path)

    path_key = str(resolve_float_cache_path(cache_path))
    if _FLOAT_CACHE_STATE.get("path") != path_key or _FLOAT_CACHE_STATE.get("mtime_ns") != file_mtime_ns:
        _FLOAT_CACHE_STATE = {"path": path_key, "mtime_ns": file_mtime_ns, "data": _load_float_cache(cache_path)}

    float_cache: Dict[str, Dict[str, Any]] = _FLOAT_CACHE_STATE.get("data", {})
    worker = get_float_discovery_worker(cache_path)
    _FLOAT_SOURCE_BY_SYMBOL = {}
    _FLOAT_CACHE_HIT_SYMBOLS = set()

    requested = 0
    cache_hits = 0
    unknown_tolerated = 0
    discovery_queued = 0

    for symbol in symbols:
        requested += 1
        cached = float_cache.get(symbol)
        if isinstance(cached, dict) and isinstance(cached.get("float_value"), int):
            cache_hits += 1
            value = int(cached.get("float_value"))
            source = str(cached.get("float_source") or "CACHE")
            _FLOAT_CACHE_HIT_SYMBOLS.add(symbol)
            _FLOAT_SOURCE_BY_SYMBOL[symbol] = source
            print(f"[FLOAT][SOURCE] symbol={symbol} source={source}")
            print(f"[FLOAT][CACHE_USED] symbol={symbol} used=True")
            print(f"[FLOAT][FALLBACK_USED] symbol={symbol} used=False")
            print(
                "[FLOAT][RESOLVE] "
                f"symbol={symbol} source=CACHE value={round(value / 1_000_000.0, 2)}M"
            )
            continue

        _FLOAT_SOURCE_BY_SYMBOL[symbol] = "UNKNOWN"
        unknown_tolerated += 1
        if symbol not in float_cache:
            reason = "cache_missing" if _float_cache_mtime_ns(cache_path) is None else "json_miss"
        else:
            reason = "schema_invalid"
        print(f"[FLOAT][PROVENANCE] symbol={symbol} reason={reason}")
        print(f"[FLOAT][REQUIRED] symbol={symbol} status=RESOLVING")
        print(f"[FLOAT][SOURCE] symbol={symbol} source=UNKNOWN")
        print(f"[FLOAT][CACHE_USED] symbol={symbol} used=False")
        print(f"[FLOAT][FALLBACK_USED] symbol={symbol} used=True")
        print(f"[FLOAT][RESOLVE] symbol={symbol} source=UNKNOWN tolerated=True")
        if worker.enqueue(symbol):
            discovery_queued += 1
            print(f"[FLOAT][QUEUE] symbol={symbol} queued_for_discovery")
            print(f"[FLOAT][RESOLVE] symbol={symbol} source=DISCOVERY_QUEUED")
        else:
            print(f"[FLOAT][REQUIRED] symbol={symbol} status=FAILED")

    _FLOAT_CACHE_STATE["data"] = float_cache
    print(
        "[FLOAT][SUMMARY] "
        f"requested={requested} cache_hits={cache_hits} "
        f"unknown_tolerated={unknown_tolerated} discovery_queued={discovery_queued}"
    )
    return float_cache


def _allow_history_enrichment(provider: ScannerDataProvider | None = None) -> bool:
    run_mode = get_run_mode()
    if run_mode in {RunMode.SIM, RunMode.PAPER}:
        return True
    if provider is not None:
        provider_name = type(provider).__name__
        if provider_name != "IbkrScannerProvider":
            return True
    return bool(get_config("HISTORICAL_ENRICH_ENABLED"))


def _emit_watchlist_pipeline_exit(reason: str) -> None:
    print("[WATCHLIST][SUMMARY]")
    print("total_incoming=0")
    print("total_passed=0")
    print("total_rejected=0")
    print("dominant_rejection_reasons={}")
    print("[WATCHLIST][PIPELINE_EXIT_POINT]")
    print(f"reason={reason}")


def _resolve_reference_snapshot(
    *,
    provider: ScannerDataProvider,
    symbol: str,
    session_label: str,
    scan_detail: Dict[str, Any],
    last_price: Optional[float],
    current_volume: Optional[int],
    intraday_avg_volume_20d: Optional[int],
    rth_open_price: Optional[float],
    rth_close_price: Optional[float],
    ibkr_change_pct: Optional[float],
    persisted_pct_change: Optional[float],
    intraday_history_end_received: Optional[bool] = None,
    intraday_average_daily_volume_window_days: Optional[int] = None,
) -> Dict[str, Any]:
    trace_enabled = _should_trace_scanner_symbol(symbol)
    identity = CandidateIdentity.from_mapping({
        "symbol": symbol,
        "conId": scan_detail.get("conId"),
        "secType": scan_detail.get("secType") or "STK",
        "exchange": scan_detail.get("exchange") or scan_detail.get("primaryExchange") or "SMART",
        "primaryExchange": scan_detail.get("primaryExchange"),
        "tradingClass": scan_detail.get("tradingClass"),
        "currency": scan_detail.get("currency") or "USD",
        "localSymbol": scan_detail.get("localSymbol") or symbol,
    })
    previous_debug_trace = getattr(provider, "debug_reference_trace", False)
    if trace_enabled:
        setattr(provider, "debug_reference_trace", True)
        print(
            "[SCANNER][TRACE] "
            f"stage=reference_resolver_input symbol={symbol} identity_key={identity.key} "
            f"conId={scan_detail.get('conId')} exchange={scan_detail.get('exchange')} "
            f"primaryExchange={scan_detail.get('primaryExchange')} tradingClass={scan_detail.get('tradingClass')} "
            f"last={last_price} volume={current_volume} intraday_avg_volume_20d={intraday_avg_volume_20d} "
            f"rth_open={rth_open_price} rth_close={rth_close_price} ibkr_change_pct={ibkr_change_pct}"
        )
    try:
        result = _REFERENCE_RESOLVER.resolve(
            identity=identity,
            provider=provider,
            session_label=session_label,
            current_volume=current_volume,
            intraday_avg_volume_20d=intraday_avg_volume_20d,
            current_last_price=last_price,
            rth_open_price=rth_open_price,
            rth_close_price=rth_close_price,
            ibkr_change_pct=ibkr_change_pct,
            persisted_pct_change=persisted_pct_change,
            reuse_intraday_lookback=(
                get_run_mode() == RunMode.READ_ONLY
                and getattr(provider, "source_name", "") == "IBKR"
                and type(intraday_history_end_received) is bool
            ),
            intraday_history_end_received=intraday_history_end_received,
            intraday_average_daily_volume_window_days=intraday_average_daily_volume_window_days,
        )
    finally:
        setattr(provider, "debug_reference_trace", previous_debug_trace)
    if trace_enabled:
        trace = _REFERENCE_RESOLVER.get_last_resolution_trace(result.identity_key)
        print(
            "[SCANNER][TRACE] "
            f"stage=reference_resolver_selected symbol={symbol} identity_key={result.identity_key} "
            f"reference_source={result.reference_source} reference_price={result.reference_price} "
            f"reference_resolved={result.reference_resolved} adv20_source={result.adv20_source} "
            f"avg_volume_20d={result.avg_volume_20d} rvol_discovery={result.rvol_discovery} "
            f"rvol_phase={result.rvol_phase} history_attempts={trace.get('history_attempts', [])}"
        )
    return {
        "_history_ownership_guard": getattr(result, "_history_ownership_guard", None),
        "identity": identity,
        "qualified_identity": result.qualified_identity,
        "prev_close": result.reference_price,
        "completed_pct": getattr(result, "completed_pct", None),
        "completed_rvol": getattr(result, "completed_rvol", None),
        "completed_date": getattr(result, "completed_date", None),
        "average_daily_volume_20d": result.avg_volume_20d,
        "average_daily_volume_window_days": result.average_daily_volume_window_days,
        "historical_outcome": result.historical_outcome,
        "historical_end_received": result.historical_end_received,
        "adv20_outcome": result.adv20_outcome,
        "lookup_key": result.history_lookup_key_used or result.identity_key,
        "reference_source": result.reference_source,
        "reference_quality_tier": result.reference_quality_tier,
        "reference_resolved": result.reference_resolved,
        "continuity_usable_reference": result.continuity_usable_reference,
        "qualification_usable_reference": result.qualification_usable_reference,
        "execution_usable_reference": result.execution_usable_reference,
        "reference_asof_trading_date": result.reference_asof_trading_date,
        "reference_semantics": result.reference_semantics,
        "reference_trading_date": result.reference_trading_date,
        "reference_is_previous_completed_session": result.reference_is_previous_completed_session,
        "adv20_source": result.adv20_source,
        "adv20_resolved": result.adv20_resolved,
        "expected_phase_volume": result.expected_phase_volume,
        "rvol_discovery": result.rvol_discovery,
        "rvol_phase": result.rvol_phase,
        "identity_key": result.identity_key,
        "reference_failure_reason": result.reference_failure_reason,
        "rvol_failure_reason": result.rvol_failure_reason,
        "reference_degraded": result.reference_degraded,
        "reference_synthetic": result.reference_synthetic,
        "history_attempted": bool((trace.get("history_attempts") if trace_enabled else _REFERENCE_RESOLVER.get_last_resolution_trace(result.identity_key).get("history_attempts")) or []),
    }


def _reference_quality_penalty(context: Dict[str, Any]) -> float:
    quality = str(context.get("reference_quality_tier") or "NONE").upper()
    if quality == "WEAK":
        return 18.0
    if quality == "SECONDARY":
        return 8.0
    return 0.0


def _apply_degraded_contract(context: Dict[str, Any]) -> None:
    reason_codes = list(dict.fromkeys(context.get("eligibility_reason_codes", []) or []))
    session = normalize_session_label(str(context.get("session") or ""))
    reference_quality_tier = str(context.get("reference_quality_tier") or "NONE").upper()
    pct_usable = bool(context.get("pct_change_qualification_usable"))
    pct_execution_usable = bool(context.get("pct_change_execution_usable", pct_usable))
    degraded_reference = reference_quality_tier in {"SECONDARY", "WEAK", "DEGRADED_SYNTHETIC"}
    degraded_pct = bool(context.get("pct_change_degraded"))
    degraded_rvol = bool(context.get("rvol_status") == "UNKNOWN")
    degraded_adv20 = not bool(context.get("adv20_resolved"))
    major_degraded_count = sum(int(flag) for flag in (degraded_reference, degraded_pct, degraded_rvol, degraded_adv20))

    if not bool(context.get("continuity_usable_reference")) and reference_quality_tier == "NONE":
        profile = "UNQUALIFIED_CONTINUITY_ONLY"
    elif major_degraded_count >= 2:
        profile = "MULTI_FACTOR_DEGRADED"
    elif degraded_rvol:
        profile = "RVOL_DEGRADED"
    elif degraded_reference or degraded_pct:
        profile = "REFERENCE_DEGRADED"
    else:
        profile = "NONE"

    watchlist_eligible = True
    focus_eligible = context.get("focus_eligible")
    execution_eligible = context.get("execution_eligible")
    if focus_eligible is None:
        focus_eligible = pct_usable and reference_quality_tier in {"PRIMARY", "SECONDARY", "DEGRADED_SYNTHETIC"}
    if execution_eligible is None:
        execution_eligible = focus_eligible and pct_execution_usable and not degraded_rvol and not degraded_adv20
    if reference_quality_tier == "WEAK" and not bool(context.get("degraded_rvol_gate_bypass")):
        focus_eligible = False
        execution_eligible = False
        reason_codes.extend(["PCT_CHANGE_CONTINUITY_ONLY", "PCT_CHANGE_NOT_QUALIFICATION_USABLE", "DEGRADED_EXECUTION_BLOCKED"])
    if reference_quality_tier == "DEGRADED_SYNTHETIC":
        execution_eligible = False
        reason_codes.extend(["SYNTHETIC_REFERENCE_DEGRADED", "DEGRADED_EXECUTION_BLOCKED"])
    if profile == "MULTI_FACTOR_DEGRADED" and session == "PRE":
        execution_eligible = False
        if not focus_eligible:
            profile = "UNQUALIFIED_CONTINUITY_ONLY"
        reason_codes.append("DEGRADED_EXECUTION_BLOCKED")
    if profile == "UNQUALIFIED_CONTINUITY_ONLY":
        focus_eligible = False
        execution_eligible = False
        reason_codes.append("UNQUALIFIED_CONTINUITY_ONLY")
    volume_rejection = context.get("volume_rejection")
    if READ_ONLY_VOLUME_DIAGNOSTIC in (context.get("data_quality_flags") or ()):
        execution_eligible = False
        reason_codes.append(READ_ONLY_VOLUME_DIAGNOSTIC)
    if volume_rejection:
        execution_eligible = False
        reason_codes.append(volume_rejection)
    if focus_eligible and (degraded_reference or degraded_rvol or degraded_adv20):
        reason_codes.append("DEGRADED_FOCUS_ALLOWED")

    context["degraded_reference"] = degraded_reference
    context["degraded_pct_change"] = degraded_pct
    context["degraded_rvol"] = degraded_rvol
    context["degraded_adv20"] = degraded_adv20
    context["degraded_focus_eligibility"] = bool(focus_eligible and (degraded_reference or degraded_rvol or degraded_adv20))
    context["degraded_execution_eligibility"] = bool(not execution_eligible and (degraded_reference or degraded_rvol or degraded_adv20))
    context["degraded_data_profile"] = profile
    context["watchlist_eligible"] = watchlist_eligible
    context["focus_eligible"] = bool(focus_eligible)
    context["execution_eligible"] = bool(execution_eligible)
    context["execution_ready"] = bool(context.get("execution_ready")) and bool(execution_eligible)
    context["eligibility_reason_codes"] = list(dict.fromkeys(reason_codes))


def _resolve_price(quote) -> Optional[float]:
    if quote.last is not None:
        return float(quote.last)
    if quote.bid is not None and quote.ask is not None:
        return float(round((quote.bid + quote.ask) / 2.0, 4))
    if quote.bid is not None:
        return float(quote.bid)
    if quote.ask is not None:
        return float(quote.ask)
    return None


def _spread_values(quote) -> tuple[Optional[float], Optional[float]]:
    if quote.bid is None or quote.ask is None:
        return None, None
    spread = float(round(quote.ask - quote.bid, 4))
    mid = float(round((quote.ask + quote.bid) / 2.0, 4))
    if mid <= 0:
        return spread, None
    return spread, float(round(spread / mid, 4))


def _resolve_pct_change_min_for_session(session: str, thresholds: GateThresholds) -> float:
    if not str(session or "").strip():
        print("[ROSS][SESSION_ERROR] missing_canonical_session")
        raise ValueError("missing_canonical_session")
    normalized = normalize_session_label(session)
    if normalized in {"", "CLOSED"}:
        print("[ROSS][SESSION_ERROR] missing_canonical_session")
        raise ValueError("missing_canonical_session")
    print(f"[ROSS][GATE] session={normalized} pct_change_min={thresholds.min_pct_change}")
    return float(thresholds.min_pct_change)


def _ross_policy_for_stock_selection(policy: StockSelectionPolicy) -> RossPolicy:
    return RossPolicy.from_stock_selection(policy)


def _ensure_provider_connection(provider: ScannerDataProvider, *, max_attempts: int = 4) -> None:
    delay_s = 0.5
    for attempt in range(1, max_attempts + 1):
        try:
            provider.connect()
            print("[IBKR][MD] heartbeat ok")
            return
        except ProviderConnectionError:
            if attempt >= max_attempts:
                raise
            time.sleep(delay_s)
            delay_s = min(delay_s * 2.0, 8.0)


def _resolve_runtime_thresholds(policy: StockSelectionPolicy, session_label: str | None = None) -> RuntimeThresholdResolution:
    ross_pct_override = get_config_record("ROSS_PCT_CHANGE_MIN")
    ross_rvol_override = get_config_record("ROSS_RVOL_MIN")
    watchlist_override = get_config_record("WATCHLIST_RVOL_MIN")
    focus_override = get_config_record("FOCUS_RVOL_MIN")
    spread_override = get_config_record("MAX_SPREAD_PCT")
    allow_unknown_float_override = get_config_record("ALLOW_UNKNOWN_FLOAT")

    normalized = normalize_session_label(session_label or "PRE")
    canonical = canonical_session_label(normalized)
    ross_policy = _ross_policy_for_stock_selection(policy)
    rvol_policy = ross_policy.rvol
    gap_policy = ross_policy.gap
    watchlist_default = rvol_policy.watchlist_threshold_for(normalized or canonical)
    focus_default = rvol_policy.focus_threshold_for(normalized or canonical)
    watchlist_pct_change_min = gap_policy.discovery_threshold_for(normalized or canonical)
    focus_pct_change_min = gap_policy.focus_threshold_for(normalized or canonical)
    live_quality_pct_change_min = gap_policy.live_quality_min_pct
    spread_default = getattr(policy, "spread_max_pct", None)
    run_mode_value = normalize_run_mode(get_run_mode())
    validation_requested = bool(get_config("ROSS_VALIDATION_OVERRIDE_ENABLED"))
    validation_active = validation_override_allowed(run_mode_value, validation_requested)
    live_quality_required = run_mode_value in {"LIVE", "READ_ONLY", "PAPER"} and not validation_active

    if ross_pct_override.source in {"OVERRIDE", "ENV"} and ross_pct_override.value is not None:
        override_pct = float(ross_pct_override.value)
        watchlist_pct_change_min = override_pct
        if override_pct < focus_pct_change_min:
            print(
                "[ROSS][PCT][OVERRIDE_RELAXED] "
                f"source={ross_pct_override.source} value={override_pct} "
                f"focus_threshold={focus_pct_change_min} validation_active={validation_active}"
            )

    if ross_rvol_override.source in {"OVERRIDE", "ENV"} and ross_rvol_override.value is not None:
        watchlist_rvol_min = float(ross_rvol_override.value)
        watchlist_source = ross_rvol_override.source
    else:
        watchlist_rvol_min = watchlist_default
        watchlist_source = "STRATEGY"
        if watchlist_override.source in {"OVERRIDE", "ENV"} and watchlist_override.value is not None:
            watchlist_rvol_min = float(watchlist_override.value)
            watchlist_source = watchlist_override.source

    focus_rvol_min = focus_default
    focus_source = "STRATEGY"
    if focus_override.source in {"OVERRIDE", "ENV"} and focus_override.value is not None:
        focus_rvol_min = float(focus_override.value)
        focus_source = focus_override.source

    spread_max_pct = spread_default
    spread_source = "STRATEGY"
    if spread_override.source in {"OVERRIDE", "ENV"} and spread_override.value is not None:
        spread_max_pct = float(spread_override.value)
        spread_source = spread_override.source

    if allow_unknown_float_override.source in {"OVERRIDE", "ENV"}:
        requested_allow_unknown = bool(allow_unknown_float_override.value)
        if requested_allow_unknown and validation_active:
            allow_unknown_float = True
            allow_unknown_float_source = allow_unknown_float_override.source
        elif requested_allow_unknown:
            allow_unknown_float = False
            allow_unknown_float_source = f"{allow_unknown_float_override.source}_BLOCKED"
            print(
                "[ROSS][FLOAT][UNKNOWN_OVERRIDE_BLOCKED] "
                f"mode={run_mode_value} source={allow_unknown_float_override.source} "
                "reason=explicit_validation_required"
            )
        else:
            allow_unknown_float = False
            allow_unknown_float_source = allow_unknown_float_override.source
    else:
        allow_unknown_float = False
        allow_unknown_float_source = "STRATEGY"

    return RuntimeThresholdResolution(
        watchlist_rvol_min=watchlist_rvol_min,
        watchlist_rvol_source=watchlist_source,
        focus_rvol_min=focus_rvol_min,
        focus_rvol_source=focus_source,
        spread_max_pct=spread_max_pct,
        spread_max_pct_source=spread_source,
        allow_unknown_float=allow_unknown_float,
        allow_unknown_float_source=allow_unknown_float_source,
        session_label=normalized,
        watchlist_pct_change_min=watchlist_pct_change_min,
        focus_pct_change_min=focus_pct_change_min,
        live_quality_pct_change_min=live_quality_pct_change_min,
        live_quality_required=live_quality_required,
        validation_override_active=validation_active,
        run_mode=run_mode_value,
    )


def _gate_thresholds(
    policy: StockSelectionPolicy,
    runtime: RuntimeThresholdResolution,
    *,
    native_adv20_authority: Optional[bool] = None,
) -> GateThresholds:
    ross_policy = _ross_policy_for_stock_selection(policy)
    price_policy = ross_policy.price
    float_policy = ross_policy.float
    execution_min_volume = int(policy.min_volume)
    premarket_min_volume = int(getattr(policy, "premarket_volume_min", policy.min_premarket_volume))
    configured_session_focus_volume = getattr(policy, "session_focus_volume_min", {}) or {}
    early_rth_focus_ratio = 0.25
    early_rth_focus_min = max(
        premarket_min_volume,
        int(configured_session_focus_volume.get("RTH_OPEN", execution_min_volume * early_rth_focus_ratio)),
    )
    session_focus_volume_min = {
        str(session).upper(): int(value)
        for session, value in configured_session_focus_volume.items()
        if value is not None
    }
    session_focus_volume_min["RTH_OPEN"] = early_rth_focus_min
    return GateThresholds(
        min_price=policy.price_min,
        max_price=policy.price_max,
        min_pct_change=runtime.watchlist_pct_change_min,
        max_pct_change=policy.gap_max_pct,
        watchlist_rvol_min=runtime.watchlist_rvol_min,
        focus_rvol_min=runtime.focus_rvol_min,
        focus_volume_min=execution_min_volume,
        focus_volume_min_early_rth=early_rth_focus_min,
        focus_volume_min_early_rth_ratio=early_rth_focus_ratio,
        session_focus_volume_min=session_focus_volume_min,
        min_volume=execution_min_volume,
        min_premarket_volume=premarket_min_volume,
        max_float=float_policy.max_shares,
        spread_max_pct=runtime.spread_max_pct,
        min_dollar_volume=policy.liquidity_min_dollar_volume,
        require_price=policy.data_quality_require_price,
        require_bid_ask=policy.data_quality_require_bid_ask,
        require_catalyst=policy.require_catalyst,
        allow_halts=policy.allow_halts,
        allow_ssr=policy.allow_ssr,
        allow_unknown_float=runtime.allow_unknown_float,
        min_premarket_volume_threshold=premarket_min_volume,
        focus_pct_change_min=runtime.focus_pct_change_min,
        live_quality_pct_change_min=runtime.live_quality_pct_change_min,
        live_quality_min_price=price_policy.live_quality_min,
        preferred_price_min=price_policy.preferred_min,
        preferred_price_max=price_policy.preferred_max,
        live_quality_required=runtime.live_quality_required,
        validation_override_active=runtime.validation_override_active,
        run_mode=runtime.run_mode,
        ross_paper_volume_required=runtime.run_mode == "PAPER" and policy.policy_name == "ROSS_MOMENTUM",
        # Provider capability controls whether the receipt can be acquired; it
        # must never control whether Ross requires the receipt. Missing native
        # authority therefore fails closed at Focus instead of restoring the
        # legacy phase/discovery RVOL path.
        # Runtime call sites always pass an observed capability boolean. False
        # still means the receipt is required and unavailable (fail closed).
        # None is reserved for isolated legacy policy/gate unit construction;
        # it cannot occur in the scanner or reassessment paths.
        ross_daily_volume=(
            policy.policy_name == "ROSS_MOMENTUM"
            and native_adv20_authority is not None
        ),
    )


def _gate_checks(
    context: Dict[str, Any],
    thresholds: GateThresholds,
    *,
    catalyst_present: Optional[bool] = None,
) -> Dict[str, bool]:
    watchlist_checks = _watchlist_gate_checks(context, thresholds)
    focus_checks = _focus_gate_checks(context, thresholds)
    price_ok = _price_gate_check_ok(context, thresholds)
    catalyst_ok = True
    if thresholds.require_catalyst:
        catalyst_ok = bool(catalyst_present)
    return {
        "watch_price": price_ok,
        "watch_pct_change": watchlist_checks.get("pct_change_ok", False),
        "watch_rvol": watchlist_checks.get("rvol_ok", False),
        "watch_float": watchlist_checks.get("float_ok", False),
        "focus_volume": focus_checks.get("volume_ok", False),
        "focus_spread": focus_checks.get("spread_ok", False),
        "focus_bid_ask": focus_checks.get("bid_ask_ok", False),
        "focus_halt": focus_checks.get("halt_ok", False),
        "focus_ssr": focus_checks.get("ssr_ok", False),
        "focus_dollar_volume": focus_checks.get("dollar_volume_ok", False),
        "catalyst_ok": catalyst_ok,
    }


def _price_gate_check_ok(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> bool:
    price = _safe_float(context.get("last_price"), None)
    if thresholds.require_price and price is None and bool(context.get("snapshot_fetch_attempted")):
        return False
    if price is None:
        return True
    return PricePolicy(
        minimum=float(thresholds.min_price),
        maximum=float(thresholds.max_price),
        live_quality_min=float(thresholds.live_quality_min_price),
        preferred_min=float(thresholds.preferred_price_min),
        preferred_max=float(thresholds.preferred_price_max),
    ).assess(price).satisfied


def _evaluate_price_gate(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> Optional[str]:
    price = _safe_float(context.get("last_price"), None)
    snapshot_fetch_attempted = bool(context.get("snapshot_fetch_attempted"))
    if thresholds.require_price and price is None and snapshot_fetch_attempted:
        context["price_quality"] = PriceQuality.MISSING.value
        return "DROP_MISSING_PRICE"
    if price is None:
        return None
    decision = PricePolicy(
        minimum=float(thresholds.min_price),
        maximum=float(thresholds.max_price),
        live_quality_min=float(thresholds.live_quality_min_price),
        preferred_min=float(thresholds.preferred_price_min),
        preferred_max=float(thresholds.preferred_price_max),
    ).assess(price)
    context["price_quality"] = decision.quality.value
    context["price_rank_bonus"] = decision.rank_bonus
    context["price_policy_reason"] = decision.reason
    if not decision.satisfied:
        return "DROP_PRICE_RANGE"
    if not decision.live_quality:
        flags = context.setdefault("data_quality_flags", [])
        if "PRICE_LOW_DEGRADED" not in flags:
            flags.append("PRICE_LOW_DEGRADED")
        context.setdefault("eligibility_reason_codes", []).append("PRICE_BELOW_LIVE_QUALITY")
        context["execution_eligible"] = False
        context["selection_tier"] = "DISCOVERY"
        _apply_degraded_contract(context)
    return None


def _evaluate_gates(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> Optional[str]:
    drop_reason = _evaluate_price_gate(context, thresholds)
    if drop_reason:
        return drop_reason
    session = normalize_session_label(str(context.get("session") or ""))
    if session == "PRE":
        focus_drop_reason = _evaluate_focus_gates(context, thresholds)
        if focus_drop_reason == "DROP_MISSING_RVOL":
            return focus_drop_reason
    drop_reason = _evaluate_watchlist_gates(context, thresholds)
    if drop_reason == "DROP_FLOAT_MISSING":
        drop_reason = None
    if drop_reason:
        return drop_reason
    return _evaluate_focus_gates(context, thresholds)


def _watchlist_gate_checks(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> Dict[str, bool]:
    pct_change = _safe_float(context.get("pct_change"), None)
    _, scanner_rvol = _resolve_rvol_for_focus_gate(context)
    float_shares = context.get("float_shares")

    pct_ok = pct_change is not None and pct_change >= thresholds.min_pct_change
    if thresholds.max_pct_change is not None:
        pct_ok = pct_ok and pct_change is not None and pct_change <= thresholds.max_pct_change
    rvol_ok = scanner_rvol is not None and scanner_rvol >= thresholds.watchlist_rvol_min
    if float_shares is None:
        float_ok = bool(thresholds.allow_unknown_float or not thresholds.live_quality_required)
    else:
        float_ok = float_shares <= thresholds.max_float

    return {
        "pct_change_ok": pct_ok,
        "rvol_ok": rvol_ok,
        "float_ok": float_ok,
    }


def _focus_gate_checks(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> Dict[str, bool]:
    volume = _safe_float(context.get("volume"), None)
    premarket_volume = _safe_float(context.get("premarket_volume"), None)
    dollar_volume = _safe_float(context.get("dollar_volume"), None)
    session = normalize_session_label(str(context.get("session") or ""))
    spread_pct = _safe_float(context.get("spread_pct"), None)
    bid = _safe_float(context.get("bid"), None)
    ask = _safe_float(context.get("ask"), None)
    halted = context.get("halted")
    ssr = context.get("ssr")

    volume_ok = volume is not None and volume > 0
    if session in {"PRE", "OVN"}:
        volume_ok = volume is not None and volume >= thresholds.min_premarket_volume
    else:
        # Diagnostic checks must use the same session floor as the focus evaluator.
        volume_threshold, _ = _focus_volume_threshold_for_session(session, thresholds)
        volume_ok = volume is not None and volume >= volume_threshold

    dollar_volume_ok = True
    if thresholds.min_dollar_volume is not None:
        dollar_volume_ok = dollar_volume is not None and dollar_volume >= thresholds.min_dollar_volume

    spread_ok = True
    if thresholds.spread_max_pct is not None:
        spread_ok = spread_pct is not None and spread_pct <= thresholds.spread_max_pct

    bid_ask_ok = True
    if thresholds.require_bid_ask:
        bid_ask_ok = bid is not None and ask is not None

    halt_ok = not (halted is True and not thresholds.allow_halts)
    ssr_ok = not (ssr is True and not thresholds.allow_ssr)

    return {
        "volume_ok": volume_ok,
        "dollar_volume_ok": dollar_volume_ok,
        "spread_ok": spread_ok,
        "bid_ask_ok": bid_ask_ok,
        "halt_ok": halt_ok,
        "ssr_ok": ssr_ok,
    }


def _populate_pct_change(
    context: Dict[str, Any],
    provider: ScannerDataProvider,
) -> None:
    # _build_symbol_context already resolved this exact enrichment's history.
    # An unavailable projection is authoritative for this context too: later
    # gates must not start another acquisition merely because pct is still None.
    reference_snapshot = context.pop("_enrichment_reference_snapshot", None)
    guard = context.get("_history_ownership_guard")
    if reference_snapshot is not None:
        guard = reference_snapshot.get("_history_ownership_guard")
        context["_history_ownership_guard"] = guard
    if callable(guard) and not guard():
        # Recheck after the attempt cache is gone: a later order callback may
        # quarantine IDs whose history had already ended. Never reacquire here.
        failure = guard.unavailable_reason()
        context.pop("readonly_rvol", None)
        for key in ("avg_volume_20d", "average_daily_volume_window_days", "rvol",
                    "relative_volume", "rvol_discovery", "rvol_phase", "persisted_rvol",
                    "scanner_rvol", "time_normalized_rvol", "rvol_baseline",
                    "scanner_rvol_source", "expected_volume_source",
                    "expected_phase_volume", "phase_volume_ratio"):
            context[key] = None
        context.update(historical_outcome=failure, historical_end_received=False,
                       adv20_outcome=failure, adv20_resolved=False,
                       adv20_source="UNAVAILABLE", adv20_volume_basis=None,
                       rvol_status="UNKNOWN", rvol_failure_reason=failure)
        if context.get("reference_source") not in {"IBKR_PREV_CLOSE", "QUOTE_CLOSE_FALLBACK",
                "SCANNER_PCT_SYNTHETIC_FALLBACK", "SNAPSHOT_LAST_PRICE_FALLBACK"}:
            for key in ("prev_close", "ref_close_rth", "reference_price", "pct_change", "pct_change_resolved"):
                context[key] = None
            context.update(reference_resolved=False, qualification_usable_reference=False,
                           execution_usable_reference=False, pct_change_qualification_usable=False,
                           pct_change_execution_usable=False, reference_failure_reason=failure)
        _apply_degraded_contract(context)
        return
    if context.get("_enrichment_reference_projected"):
        return
    if reference_snapshot is not None:
        context["_enrichment_reference_projected"] = True
    if context.get("pct_change") is not None:
        return
    last_price = _safe_float(context.get("last_price"), None)
    scan_detail = {
        "conId": context.get("con_id") or context.get("conId"),
        "secType": context.get("instrument_type") or context.get("secType") or "STK",
        "exchange": context.get("exchange") or "SMART",
        "primaryExchange": context.get("primary_exchange") or context.get("exchange"),
        "tradingClass": context.get("trading_class"),
        "currency": context.get("currency") or "USD",
        "localSymbol": context.get("local_symbol") or context.get("symbol"),
    }
    if reference_snapshot is None:
        reference_snapshot = _resolve_reference_snapshot(
            provider=provider,
            symbol=context["symbol"],
            session_label=str(context.get("session") or ""),
            scan_detail=scan_detail,
            last_price=last_price,
            current_volume=_safe_float(context.get("volume"), None),
            intraday_avg_volume_20d=_safe_float(context.get("avg_volume_20d"), None),
            intraday_history_end_received=context.get("intraday_history_end_received"),
            intraday_average_daily_volume_window_days=context.get("average_daily_volume_window_days"),
            rth_open_price=_safe_float(context.get("rth_open_price"), None),
            rth_close_price=_safe_float(context.get("rth_close_price"), None),
            ibkr_change_pct=_safe_float(context.get("ibkr_change_pct"), None),
            persisted_pct_change=_safe_float(context.get("persisted_pct_change"), None),
        )
    prev_close = reference_snapshot.get("prev_close")
    context["prev_close"] = prev_close
    context["ref_close_rth"] = prev_close
    context["avg_volume_20d"] = context.get("avg_volume_20d") if context.get("avg_volume_20d") is not None else reference_snapshot.get("average_daily_volume_20d")
    context["average_daily_volume_window_days"] = context.get("average_daily_volume_window_days") if context.get("average_daily_volume_window_days") is not None else reference_snapshot.get("average_daily_volume_window_days")
    metrics_context = build_market_metrics_context(
        symbol=str(context.get("symbol") or ""),
        session_label=str(context.get("session") or ""),
        last_price=last_price,
        bid=_safe_float(context.get("bid"), None),
        ask=_safe_float(context.get("ask"), None),
        spread_abs=_safe_float(context.get("spread"), None),
        spread_pct=_safe_float(context.get("spread_pct"), None),
        current_volume=_safe_float(context.get("volume"), None),
        avg_volume_20d=_safe_float(context.get("avg_volume_20d"), None),
        last_rth_close=prev_close,
        rth_open_price=_safe_float(context.get("rth_open_price"), None),
        rth_close_price=_safe_float(context.get("rth_close_price"), None),
        ibkr_change_pct=_safe_float(context.get("ibkr_change_pct"), None),
        persisted_pct_change=_safe_float(context.get("persisted_pct_change"), None),
        persisted_rvol=_safe_float(context.get("persisted_rvol"), None),
        float_shares=_safe_float(context.get("float_shares"), None),
        reference_source=str(reference_snapshot.get("reference_source") or "UNRESOLVED"),
    )
    if last_price is None:
        context.setdefault("data_quality_flags", []).append("MISSING_LAST")
    if prev_close is None:
        context.setdefault("data_quality_flags", []).append("MISSING_REF_CLOSE_RTH")
    if metrics_context.pct_change is None:
        context.setdefault("data_quality_flags", []).append("MISSING_PCT_CHANGE")
    context["pct_change"] = metrics_context.pct_change
    context["reference_price"] = metrics_context.last_rth_close
    context["reference_label"] = "LAST_RTH_CLOSE"
    context["pct_source"] = metrics_context.pct_source
    context["pct_change_resolved"] = metrics_context.pct_change
    context["reference_quality_tier"] = reference_snapshot.get("reference_quality_tier")
    context["continuity_usable_reference"] = reference_snapshot.get("continuity_usable_reference")
    context["qualification_usable_reference"] = reference_snapshot.get("qualification_usable_reference")
    context["pct_change_qualification_usable"] = metrics_context.session_phase not in {"OVN", "HOLIDAY", "WEEKEND"} and bool(reference_snapshot.get("qualification_usable_reference")) and metrics_context.pct_change is not None
    context["pct_change_execution_usable"] = metrics_context.session_phase not in {"OVN", "HOLIDAY", "WEEKEND"} and bool(reference_snapshot.get("execution_usable_reference")) and metrics_context.pct_change is not None
    context["pct_change_source_quality"] = reference_snapshot.get("reference_quality_tier")
    context["pct_change_degraded"] = metrics_context.pct_change is not None and str(reference_snapshot.get("reference_quality_tier") or "NONE") in {"SECONDARY", "WEAK", "DEGRADED_SYNTHETIC"}
    context["pct_change_synthetic"] = bool(reference_snapshot.get("reference_synthetic")) and metrics_context.pct_change is not None
    context["pct_change_failure_reason"] = None if metrics_context.pct_change is not None else reference_snapshot.get("reference_failure_reason")
    context["open_relative_pct_change"] = metrics_context.open_relative_pct_change
    context["gap_pct_resolved"] = metrics_context.gap_pct
    context["gap_source"] = "SESSION_OPEN_VS_REF" if metrics_context.open_relative_pct_change is not None else metrics_context.pct_source
    context["reference_source"] = reference_snapshot.get("reference_source")
    context["reference_resolved"] = reference_snapshot.get("reference_resolved")
    context["reference_asof_trading_date"] = reference_snapshot.get("reference_asof_trading_date")
    context["reference_semantics"] = reference_snapshot.get("reference_semantics")
    context["reference_trading_date"] = reference_snapshot.get("reference_trading_date")
    context["reference_is_previous_completed_session"] = reference_snapshot.get("reference_is_previous_completed_session")
    context["adv20_source"] = reference_snapshot.get("adv20_source")
    context["adv20_resolved"] = reference_snapshot.get("adv20_resolved")
    context["identity_key"] = reference_snapshot.get("identity_key")
    context["history_lookup_key_used"] = reference_snapshot.get("lookup_key")
    context["reference_failure_reason"] = reference_snapshot.get("reference_failure_reason")
    context["rvol_failure_reason"] = reference_snapshot.get("rvol_failure_reason")
    context["reference_degraded"] = reference_snapshot.get("reference_degraded")
    context["reference_synthetic"] = reference_snapshot.get("reference_synthetic")
    _apply_degraded_contract(context)
    _emit_scanner_reference_trace("pct_payload_created", context)
    print(
        "[REFERENCE][RESULT] "
        f"symbol={context['symbol']} identity_key={reference_snapshot.get('identity_key')} found={metrics_context.last_rth_close is not None} "
        f"value={metrics_context.last_rth_close} asof={reference_snapshot.get('lookup_key')} source={reference_snapshot.get('reference_source')}"
    )




def _missingness_map(drop_reason: str, context: Dict[str, Any]) -> Dict[str, bool]:
    if drop_reason in {"DROP_PCT_CHANGE", "DROP_PCT_CHANGE_MAX", "DROP_MISSING_PCT_CHANGE"}:
        return {
            "close": context.get("close") is None,
            "prev_close": context.get("prev_close") is None,
            "last": context.get("last_price") is None,
        }
    if drop_reason in {"DROP_PRICE_RANGE", "DROP_MISSING_PRICE"}:
        return {
            "last": context.get("last_price") is None,
            "bid": context.get("bid") is None,
            "ask": context.get("ask") is None,
        }
    if drop_reason in {"DROP_MISSING_RVOL", "DROP_RVOL_DISCOVERY", "DROP_RVOL_FOCUS"}:
        return {"rvol": context.get("rvol") is None}
    if drop_reason in {"DROP_MISSING_DOLLAR_VOLUME", "DROP_DOLLAR_VOLUME"}:
        return {"dollar_volume": context.get("dollar_volume") is None}
    if drop_reason in {"DROP_MISSING_VOLUME", "DROP_VOLUME", "DROP_PREMARKET_VOLUME"}:
        return {"volume": context.get("volume") is None}
    if drop_reason in {"DROP_FLOAT_MISSING", "DROP_FLOAT_MAX"}:
        return {"float_shares": context.get("float_shares") is None}
    if drop_reason in {"DROP_MISSING_BID_ASK"}:
        return {"bid": context.get("bid") is None, "ask": context.get("ask") is None}
    if drop_reason in {"DROP_MISSING_SPREAD", "DROP_SPREAD"}:
        return {
            "spread_pct": context.get("spread_pct") is None,
            "bid": context.get("bid") is None,
            "ask": context.get("ask") is None,
        }
    return {
        "last": context.get("last_price") is None,
        "prev_close": context.get("prev_close") is None,
        "pct_change": context.get("pct_change") is None,
        "volume": context.get("volume") is None,
    }


def _resolve_rvol_for_focus_gate(context: Dict[str, Any]) -> tuple[str, Optional[float]]:
    """Return canonical RVOL input for FOCUS promotion with provenance."""
    if context.get("session") and normalize_session_label(str(context["session"])) in {"OVN", "HOLIDAY", "WEEKEND"}:
        return "closed_session", None
    scanner_rvol = _safe_float(context.get("scanner_rvol"), None)
    if scanner_rvol is not None:
        return "scanner_rvol", scanner_rvol

    session = normalize_session_label(str(context.get("session") or ""))
    if session in {"RTH_OPEN", "RTH_MID", "RTH_LATE"}:
        return "rvol_phase", _safe_float(context.get("rvol_phase"), None)
    return "rvol_discovery", _safe_float(context.get("rvol_discovery"), None)


def _strict_ross_rvol_20d(context: Dict[str, Any], *, sim_clock: datetime | None = None) -> tuple[Optional[float], Optional[str]]:
    """Resolve daily Ross RVOL only from one exact quote/history receipt pair."""
    evidence = context.get("volume_evidence")
    con_id, symbol = context.get("con_id"), context.get("symbol")
    source_rejection = native_stock_volume_rejection(evidence, con_id=con_id, symbol=symbol, now=sim_clock)
    if source_rejection:
        return None, source_rejection
    # Matching receipts cannot provide identity on behalf of the candidate.
    if (type(con_id) is not int or con_id <= 0 or context.get("con_id_is_synthetic")
            or not isinstance(symbol, str) or not symbol.strip()):
        return None, "ROSS_VOLUME_SCOPE_MISMATCH"
    shares = verified_volume_shares(evidence)
    if (type(shares) not in (int, float)
            or not isfinite(float(shares))
            or not float(shares).is_integer()):
        return None, "ROSS_VOLUME_UNIT_UNVERIFIED"
    basis = context.get("adv20_volume_basis")
    selected_rejection = ross_selected_adv20_rejection(
        evidence,
        basis,
        average=context.get("avg_volume_20d"),
        window=context.get("average_daily_volume_window_days"), now=sim_clock,
    )
    if selected_rejection:
        if (selected_rejection == "ROSS_RVOL_ADV20_VALUE_UNAVAILABLE"
                and isinstance(basis, Mapping)
                and type(basis.get("sample_count")) is int
                and basis["sample_count"] != 20):
            return None, "INCOMPLETE_ADV20"
        return None, selected_rejection
    quote_request_id = context.get("quote_request_id")
    if (type(quote_request_id) is not int
            or type(evidence.get("request_id")) is not int
            or quote_request_id != evidence["request_id"]):
        return None, "ROSS_VOLUME_REQUEST_MISMATCH"
    context_volume = context.get("volume")
    if (type(context_volume) not in (int, float)
            or not isfinite(float(context_volume))
            or not float(context_volume).is_integer()
            or context_volume != shares):
        return None, "ROSS_VOLUME_VALUE_MISMATCH"
    average = context.get("avg_volume_20d")
    if type(average) not in (int, float) or not isfinite(float(average)) or average <= 0:
        return None, "ROSS_RVOL_ADV20_VALUE_UNAVAILABLE"
    total_shares = basis.get("total_shares")
    sample_count = basis.get("sample_count")
    if (type(total_shares) is not int or total_shares <= 0
            or type(sample_count) is not int or sample_count != 20):
        return None, "ROSS_RVOL_ADV20_VALUE_UNAVAILABLE"
    # Use the exact selected-session sum. The retained integer average is only
    # a compatibility projection and can floor a fractional-share denominator.
    ratio = (float(shares) * float(sample_count)) / float(total_shares)
    if not isfinite(ratio) or ratio < 0:
        return None, "ROSS_RVOL_VALUE_INVALID"
    return ratio, None


def _load_premarket_prep_candidates() -> Dict[str, Dict[str, Any]]:
    payload = load_canonical_premarket_prep_artifact() or {}
    symbols = payload.get("symbols") if isinstance(payload, dict) else []
    result: Dict[str, Dict[str, Any]] = {}
    for entry in symbols or []:
        if not isinstance(entry, dict):
            continue
        symbol = str(entry.get("symbol") or "").upper()
        if not symbol:
            continue
        result[symbol] = entry
    return result


def _seed_watchlist_from_prep(
    *,
    session_label: str,
    watchlist_contexts: List[Dict[str, Any]],
    context_by_symbol: Dict[str, Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    drop_ledger: Dict[str, str],
    watchlist_limit: int,
    prep_candidates: Dict[str, Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], int, int]:
    if normalize_session_label(session_label) != "PRE" or not prep_candidates:
        return watchlist_contexts, 0, 0
    prep_seeded_count = 0
    prep_invalidated_count = 0
    existing = {context["symbol"]: context for context in watchlist_contexts if context.get("symbol")}
    live_confirmed_symbols = {c["symbol"] for c in candidates}
    for symbol, prep_entry in prep_candidates.items():
        context = existing.get(symbol) or context_by_symbol.get(symbol)
        # Keep benchmark context in PRE artifacts without reintroducing ETFs
        # through a path that bypasses the live scanner's instrument filter.
        if (drop_ledger.get(symbol) == "DROP_ETF_EXCLUDED"
                or _is_etf_context({**prep_entry, "symbol": symbol})
                or (context is not None and _is_etf_context(context))):
            prep_invalidated_count += 1
            print(f"[PREP][INVALIDATE] symbol={symbol} reason=DROP_ETF_EXCLUDED")
            continue
        if context is None:
            context = {
                "symbol": symbol,
                "session": session_label,
                "pct_change": prep_entry.get("pct_change_context"),
                "rvol_discovery": prep_entry.get("persisted_rvol"),
                "rvol_phase": prep_entry.get("persisted_rvol"),
                "phase_volume_ratio": None,
                "scanner_rvol": prep_entry.get("persisted_rvol"),
                "rvol": prep_entry.get("persisted_rvol"),
                "volume": prep_entry.get("persisted_volume"),
                "avg_volume_20d": None,
                "reference_label": prep_entry.get("persisted_reference_label"),
                "prep_only": False,
                "data_quality_flags": list(dict.fromkeys([
                    *(prep_entry.get("data_quality_flags") or []), "PREP_WATCHLIST_SEEDED"
                ])),
            }
        drop_reason = _stale_market_data_drop(context) or drop_ledger.get(symbol)
        if drop_reason in {"DROP_QUOTE_UNAVAILABLE", "DROP_MD_CONFLICT", "DROP_UNSUBSCRIBED_MARKET_DATA", "DROP_STALE_MARKET_DATA", "DROP_FUTURE_MARKET_DATA", "DROP_UNKNOWN_MARKET_TIMESTAMP"}:
            prep_invalidated_count += 1
            print(f"[PREP][INVALIDATE] symbol={symbol} reason={drop_reason}")
            continue
        context["prep_seeded"] = True
        context["live_confirmation_pending"] = symbol not in live_confirmed_symbols
        context["promotion_reason"] = context.get("promotion_reason") or "PREP_WATCHLIST_SEEDED"
        context["watchlist_source"] = "HYBRID" if symbol in context_by_symbol else "PREP_SEEDED"
        if symbol not in existing:
            watchlist_contexts.append(context)
            existing[symbol] = context
        prep_seeded_count += 1
    if watchlist_limit > 0:
        watchlist_contexts = watchlist_contexts[:watchlist_limit]
    return watchlist_contexts, prep_seeded_count, prep_invalidated_count


def _stale_market_data_drop(context: Dict[str, Any], *, sim_clock: datetime | None = None) -> Optional[str]:
    # Long passes can age a previously fresh quote before selection consumes it.
    # Receipt/scan time must never replace the retained broker trade timestamp.
    flags = list(context.get("data_quality_flags") or ())
    # Production contexts always carry these keys, including explicit None on
    # absence. Historical prep-only monitoring has no quote permission to grant.
    if "quote_timestamp_utc" in context or "quote_timestamp_source" in context:
        assessed_at = sim_clock or datetime.now(timezone.utc)
        reason = quote_time_rejection(context.get("quote_timestamp_utc"), context.get("quote_timestamp_source"), now=assessed_at)
        if reason and reason not in flags:
            flags.append(reason)
            context.setdefault('quote_time_assessments', {}).setdefault(reason, {
                'assessor': 'scanner._stale_market_data_drop', 'assessed_at_utc': assessed_at.isoformat(),
                'reason': reason, 'request_id': context.get('quote_request_id'),
                'timestamp_utc': context.get('quote_timestamp_utc'), 'timestamp_source': context.get('quote_timestamp_source')})
            context["data_quality_flags"] = flags
    reason = next((flag for flag in ("MD_TIMESTAMP_FUTURE", "MD_STALE", "MD_TIMESTAMP_UNKNOWN")
                   if flag in flags), None)
    if reason is None:
        return None
    context["watchlist_eligible"] = False
    context["focus_eligible"] = False
    context["execution_eligible"] = False
    context["execution_ready"] = False
    reasons = context.setdefault("eligibility_reason_codes", [])
    if reason not in reasons:
        reasons.append(reason)
    return {"MD_STALE": "DROP_STALE_MARKET_DATA", "MD_TIMESTAMP_FUTURE": "DROP_FUTURE_MARKET_DATA",
            "MD_TIMESTAMP_UNKNOWN": "DROP_UNKNOWN_MARKET_TIMESTAMP"}[reason]


def _evaluate_watchlist_gates(
    context: Dict[str, Any],
    thresholds: GateThresholds,
    *,
    provisional: bool = False,
    sim_clock: datetime | None = None,
) -> Optional[str]:
    if sim_clock is not None and (thresholds.run_mode != "SIM" or sim_clock.utcoffset() is None
                                  or thresholds.ross_paper_volume_required):
        raise ValueError("replay clock requires SIM thresholds and an aware timestamp")
    # Only acquisition ranking may defer freshness. Final selection and Focus
    # must consume fresh broker evidence through the existing strict gates.
    if not provisional:
        stale_drop = _stale_market_data_drop(context, sim_clock=sim_clock)
        if stale_drop:
            return stale_drop
    float_drop = _evaluate_float_gate(context, thresholds)
    if float_drop:
        return float_drop
    pct_change = _safe_float(context.get("pct_change"), None)
    session = normalize_session_label(str(context.get("session") or ""))
    calendar_session = str(context.get("calendar_session") or "")
    pct_source = context.get("pct_source") or context.get("reference_source") or "UNKNOWN"

    if pct_change is None:
        if session == "PRE":
            context.setdefault("eligibility_reason_codes", []).append("PCT_CHANGE_CONTINUITY_ONLY")
            _apply_degraded_contract(context)
            print(f"[GATE][PCT] symbol={context.get('symbol')} pct_change={pct_change} source={pct_source} verdict=PASS reason=PRE_CONTINUITY_ALLOWED")
            return None
        if calendar_session in {"WEEKEND", "OVN"}:
            context.setdefault("eligibility_reason_codes", []).append("PCT_CHANGE_FALLBACK_ALLOWED")
            print(f"[GATE][PCT] symbol={context.get('symbol')} pct_change={pct_change} source={pct_source} verdict=PASS reason=CALENDAR_OVN_WEEKEND_FALLBACK_ALLOWED")
            return None
        print(f"[GATE][PCT] symbol={context.get('symbol')} pct_change={pct_change} source={pct_source} verdict=FAIL reason=MISSING_PCT_CHANGE")
        return "DROP_MISSING_PCT_CHANGE"
    pct_change_min = _resolve_pct_change_min_for_session(str(context.get("session") or ""), thresholds)
    if pct_change < pct_change_min:
        print(f"[GATE][PCT] symbol={context.get('symbol')} pct_change={pct_change} source={pct_source} verdict=FAIL reason=BELOW_MIN threshold={pct_change_min}")
        return "DROP_PCT_CHANGE"
    if thresholds.max_pct_change is not None and pct_change > thresholds.max_pct_change:
        print(f"[GATE][PCT] symbol={context.get('symbol')} pct_change={pct_change} source={pct_source} verdict=FAIL reason=ABOVE_MAX threshold={thresholds.max_pct_change}")
        return "DROP_PCT_CHANGE_MAX"
    rvol_metric, watchlist_rvol_value = _resolve_rvol_for_focus_gate(context)
    if watchlist_rvol_value is None:
        if bool(context.get("degraded_rvol_gate_bypass")):
            context.setdefault("eligibility_reason_codes", []).append("PRE_RVOL_BYPASS_APPLIED")
            print(
                "[GATE][RVOL] "
                f"symbol={context.get('symbol')} metric={rvol_metric} verdict=PASS reason=PRE_RVOL_BYPASS_APPLIED"
            )
            return None
        if bool(context.get("prep_only")):
            context.setdefault("eligibility_reason_codes", []).append("PREP_RVOL_DEFERRED")
            print(
                "[GATE][RVOL] "
                f"symbol={context.get('symbol')} metric={rvol_metric} verdict=PASS reason=PREP_RVOL_DEFERRED"
            )
            return None
        print(
            "[GATE][RVOL] "
            f"symbol={context.get('symbol')} metric={rvol_metric} verdict=FAIL reason=MISSING_RVOL"
        )
        return "DROP_MISSING_RVOL"
    if watchlist_rvol_value < thresholds.watchlist_rvol_min:
        if bool(context.get("prep_only")):
            context.setdefault("eligibility_reason_codes", []).append("PREP_RVOL_DEFERRED")
            print(
                "[GATE][RVOL] "
                f"symbol={context.get('symbol')} metric={rvol_metric} value={watchlist_rvol_value} "
                f"threshold={thresholds.watchlist_rvol_min} verdict=PASS reason=PREP_RVOL_DEFERRED"
            )
            return None
        print(
            "[GATE][RVOL] "
            f"symbol={context.get('symbol')} metric={rvol_metric} value={watchlist_rvol_value} "
            f"threshold={thresholds.watchlist_rvol_min} verdict=FAIL reason=BELOW_WATCHLIST_MIN"
        )
        return "DROP_RVOL_DISCOVERY"
    print(f"[GATE][PCT] symbol={context.get('symbol')} pct_change={pct_change} source={pct_source} verdict=PASS reason=VALUE_PRESENT")
    return None


def _evaluate_float_gate(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> Optional[str]:
    float_shares = context.get("float_shares")
    policy = FloatPolicy(
        max_millions=float(thresholds.max_float) / 1_000_000.0,
        data_sources=(),
        cache_policy="scanner_runtime_thresholds",
    )
    decision = policy.assess(float_shares)
    context["float_status"] = decision.quality.value
    context["float_policy_reason"] = decision.reason
    if float_shares is None:
        rvol = _safe_float(context.get("rvol"), None)
        volume = _safe_float(context.get("volume"), None)
        pct_change = _safe_float(context.get("pct_change"), None)
        rvol_ok = rvol is not None and rvol >= float(thresholds.watchlist_rvol_min)
        volume_ok = volume is not None and volume >= float(thresholds.min_volume)
        pct_ok = pct_change is not None and pct_change >= float(thresholds.min_pct_change)
        all_threshold_inputs_present = rvol is not None and volume is not None and pct_change is not None
        context["float_unknown_gate"] = {
            "rvol_ok": rvol_ok,
            "volume_ok": volume_ok,
            "pct_change_ok": pct_ok,
        }
        if all_threshold_inputs_present and not (rvol_ok and volume_ok and pct_ok):
            context.setdefault("eligibility_reason_codes", []).append("FLOAT_UNKNOWN_POLICY_GATES")
        flags = context.setdefault("data_quality_flags", [])
        context["float_tolerated"] = bool(thresholds.allow_unknown_float)
        if isinstance(flags, list) and "FLOAT_UNKNOWN" in flags:
            context["data_quality_flags"] = [flag for flag in flags if flag != "FLOAT_UNKNOWN"]
        if not thresholds.allow_unknown_float:
            degraded_flags = context.setdefault("data_quality_flags", [])
            if "FLOAT_REQUIRED_DEGRADED" not in degraded_flags:
                degraded_flags.append("FLOAT_REQUIRED_DEGRADED")
            context.setdefault("eligibility_reason_codes", []).append("FLOAT_REQUIRED_DEGRADED")
            context["execution_eligible"] = False
            _apply_degraded_contract(context)
            print(
                f"[FLOAT][FALLBACK_USED] symbol={context.get('symbol')} used=True policy=DEGRADED_ONLY"
            )
            if thresholds.live_quality_required:
                return "DROP_FLOAT_UNKNOWN"
            return None
        print(
            f"[FLOAT][FALLBACK_USED] symbol={context.get('symbol')} used=True policy=ALLOW_UNKNOWN_VALIDATION"
        )
        return None
    if not decision.satisfied:
        return "DROP_FLOAT_MAX"
    return None


def _allow_pre_rvol_bypass(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> bool:
    session = normalize_session_label(str(context.get("session") or ""))
    if session != "PRE":
        return False
    price = _safe_float(context.get("last_price"), None)
    if price is None or price < thresholds.min_price or price > thresholds.max_price:
        return False
    volume = _safe_float(context.get("premarket_volume"), None)
    if volume is None or volume <= 0:
        volume = _safe_float(context.get("volume"), None)
    if volume is None or volume < thresholds.min_premarket_volume:
        return False
    spread_limit = thresholds.spread_max_pct
    spread_pct = _safe_float(context.get("spread_pct"), None)
    if spread_limit is not None and spread_pct is not None and spread_pct > spread_limit:
        return False
    if thresholds.require_catalyst and not bool(context.get("catalyst_present") or context.get("catalyst_summary")):
        return False
    float_status = str(context.get("float_status") or "")
    if float_status in {"UNKNOWN", FloatQuality.UNKNOWN_FLOAT.value} and not thresholds.allow_unknown_float:
        return False
    has_strong_anchor = (
        str(context.get("reference_quality_tier") or "").upper() in {"PRIMARY", "SECONDARY"}
        or bool(context.get("prep_seeded"))
        or bool(context.get("valid_premarket_prep_anchor"))
    )
    return has_strong_anchor


def _is_etf_context(context: Dict[str, Any]) -> bool:
    symbol = str(context.get("symbol") or "").upper()
    if symbol in ETF_EXCLUDED_SYMBOLS:
        return True
    instrument_type = str(context.get("instrument_type") or "").upper()
    return instrument_type == "ETF"


def _resolve_focus_rvol_min_for_session(session: str, thresholds: GateThresholds | None = None) -> float:
    if thresholds is not None:
        return float(thresholds.focus_rvol_min)
    return _ross_policy_for_stock_selection(policy_from_config()).rvol.focus_threshold_for(session)


def _float_gate_check_ok(
    context: Dict[str, Any],
    thresholds: GateThresholds,
) -> bool:
    float_shares = context.get("float_shares")
    if float_shares is None:
        return bool(thresholds.allow_unknown_float or not thresholds.live_quality_required)
    return _safe_float(float_shares, thresholds.max_float + 1.0) <= thresholds.max_float


_CATALYST_FOCUS_DROPS = ("DROP_NO_CATALYST", "DROP_CATALYST_UNAVAILABLE", "DROP_CATALYST_UNKNOWN")


def _has_focus_catalyst(context: Dict[str, Any]) -> bool:
    return bool(
        context.get("catalyst_present")
        or context.get("catalyst_summary")
    )


def _focus_pct_change(context: Dict[str, Any], thresholds: GateThresholds) -> Optional[float]:
    reported = _safe_float(context.get("pct_change"), None)
    if (reported is None or not thresholds.ross_daily_volume
            or context.get("pct_source") != "CALC(SESSION_REF)"):
        return reported
    last = _safe_float(context.get("last_price"), None)
    reference = _safe_float(context.get("reference_price"), None)
    if (last is None or reference is None or not isfinite(last)
            or not isfinite(reference) or last <= 0 or reference <= 0):
        return None
    # Compare the price-derived gain before rounding it for scanner output.
    try:
        return float(100 * (Fraction(str(last)) / Fraction(str(reference)) - 1))
    except OverflowError:
        return None


def _forced_premarket_focus_eligible(
    context: Dict[str, Any],
    thresholds: GateThresholds,
    *,
    session_label: str,
) -> bool:
    session = normalize_session_label(session_label or str(context.get("session") or ""))
    if session not in {"PRE", "PREMARKET"}:
        return False
    if _stale_market_data_drop(context):
        return False
    if context.get("focus_drop_reason") or context.get("drop_reason"):
        return False
    if not _price_gate_check_ok(context, thresholds):
        return False
    if not _float_gate_check_ok(context, thresholds):
        return False
    if thresholds.require_catalyst and not _has_focus_catalyst(context):
        return False
    pct_change = (_focus_pct_change(context, thresholds) if thresholds.ross_daily_volume
                  else _safe_float(context.get("pct_change"), 0.0))
    if pct_change is None or pct_change < thresholds.min_pct_change:
        return False
    pre_focus_rvol_min = _resolve_focus_rvol_min_for_session(session_label, thresholds)
    if thresholds.ross_daily_volume:
        daily_rvol, daily_reason = _strict_ross_rvol_20d(context)
        context["rvol_20d"], context["rvol_20d_reason"] = daily_rvol, daily_reason
        if daily_reason or daily_rvol is None or daily_rvol < pre_focus_rvol_min:
            return False
    elif _safe_float(context.get("rvol_phase"), 0.0) < pre_focus_rvol_min:
        return False
    if _safe_float(context.get("last_price"), None) is None:
        return False
    spread_limit = thresholds.spread_max_pct
    spread_pct = _safe_float(context.get("spread_pct"), None)
    if spread_limit is not None and spread_pct is not None and spread_pct > spread_limit:
        return False
    return True


def _evaluate_focus_gates(
    context: Dict[str, Any],
    thresholds: GateThresholds,
    *, sim_clock: datetime | None = None,
) -> Optional[str]:
    if sim_clock is not None and (thresholds.run_mode != "SIM" or sim_clock.utcoffset() is None
                                  or thresholds.ross_paper_volume_required):
        raise ValueError("replay clock requires SIM thresholds and an aware timestamp")
    stale_drop = _stale_market_data_drop(context, sim_clock=sim_clock)
    if stale_drop:
        return stale_drop
    price = _safe_float(context.get("last_price"), None)
    volume = _safe_float(context.get("volume"), None)
    premarket_volume = _safe_float(context.get("premarket_volume"), None)
    dollar_volume = _safe_float(context.get("dollar_volume"), None)
    session = normalize_session_label(str(context.get("session") or ""))
    if thresholds.ross_daily_volume and session in {"OVN", "HOLIDAY", "WEEKEND"}:
        return "DROP_MISSING_RVOL"
    if thresholds.ross_paper_volume_required:
        volume_evidence = context.get("volume_evidence")
        source_rejection = native_stock_volume_rejection(
            volume_evidence, con_id=context.get("con_id"), symbol=context.get("symbol"),
        )
        if source_rejection:
            context["volume_rejection"] = source_rejection
        elif verified_volume_shares(volume_evidence) is None:
            context["volume_rejection"] = "ROSS_VOLUME_UNIT_UNVERIFIED"
        elif session in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"} and volume is not None and volume < thresholds.min_volume:
            context["volume_rejection"] = "ROSS_VOLUME_BELOW_STOCK_SELECTION_MINIMUM"
        if not context.get("volume_rejection") and (
                volume_evidence.get("calibration_id") or os.environ.get("ROSS_PAPER_RELEASE_ENABLED") == "1"):
            basis = context.get("adv20_volume_basis")
            context["volume_rejection"] = ross_selected_adv20_rejection(
                volume_evidence, basis, average=context.get("avg_volume_20d"),
                window=context.get("average_daily_volume_window_days"),
            )
        _apply_degraded_contract(context)
    spread_pct = _safe_float(context.get("spread_pct"), None)
    bid = _safe_float(context.get("bid"), None)
    ask = _safe_float(context.get("ask"), None)
    halted = context.get("halted")
    ssr = context.get("ssr")

    price_drop = _evaluate_price_gate(context, thresholds)
    if price_drop:
        return price_drop
    if thresholds.require_price and price is None:
        return "DROP_MISSING_PRICE"
    if halted is True and not thresholds.allow_halts:
        return "DROP_HALTED"
    if ssr is True and not thresholds.allow_ssr:
        return "DROP_SSR"
    if bool(context.get("live_confirmation_pending")):
        return "DROP_LIVE_CONFIRMATION_PENDING"
    if session == "PRE" and not thresholds.ross_daily_volume:
        _, pre_focus_rvol_value = _resolve_rvol_for_focus_gate(context)
        if pre_focus_rvol_value is None and not _allow_pre_rvol_bypass(context, thresholds):
            context.setdefault("eligibility_reason_codes", []).append("PRE_RVOL_BYPASS_REJECTED")
            return "DROP_MISSING_RVOL"
    pct_change = _focus_pct_change(context, thresholds)
    if pct_change is None:
        return "DROP_MISSING_PCT_CHANGE"
    if thresholds.max_pct_change is not None and pct_change > thresholds.max_pct_change:
        return "DROP_PCT_CHANGE_MAX"
    if pct_change < thresholds.focus_pct_change_min:
        context["pct_change_quality"] = "BELOW_FOCUS_THRESHOLD"
        print(
            "[FOCUS][PCT_FAIL] "
            f"symbol={context.get('symbol')} value={pct_change} "
            f"threshold={thresholds.focus_pct_change_min}"
        )
        return "DROP_PCT_CHANGE_FOCUS"
    if pct_change < thresholds.live_quality_pct_change_min:
        context["pct_change_quality"] = "SESSION_ADAPTATION"
        context["selection_tier"] = "SESSION_ADAPTATION"
        context["execution_eligible"] = False
        context.setdefault("eligibility_reason_codes", []).append("PCT_CHANGE_SESSION_ADAPTATION")
        _apply_degraded_contract(context)
        print(
            "[FOCUS][PCT_SESSION_ADAPTATION] "
            f"symbol={context.get('symbol')} value={pct_change} "
            f"live_quality_threshold={thresholds.live_quality_pct_change_min}"
        )
    else:
        context["pct_change_quality"] = "LIVE_QUALITY"
    if thresholds.require_catalyst and not _has_focus_catalyst(context):
        context.setdefault("eligibility_reason_codes", []).append(
            f"CATALYST_{str(context.get('catalyst_status') or 'UNKNOWN').upper()}"
        )
        status = context.get("catalyst_status")
        if status == CatalystStatus.DATA_UNAVAILABLE:
            return "DROP_CATALYST_UNAVAILABLE"
        if status == CatalystStatus.ABSENT:
            return "DROP_NO_CATALYST"
        return "DROP_CATALYST_UNKNOWN"
    if thresholds.ross_daily_volume:
        rvol_metric_used = "rvol_20d"
        focus_rvol_value, daily_reason = _strict_ross_rvol_20d(context, sim_clock=sim_clock)
        context["rvol_20d"], context["rvol_20d_reason"] = focus_rvol_value, daily_reason
    else:
        rvol_metric_used, focus_rvol_value = _resolve_rvol_for_focus_gate(context)
        daily_reason = None
    rvol_phase = _safe_float(context.get("rvol_phase"), None)
    rvol_discovery = _safe_float(context.get("rvol_discovery"), None)
    threshold_value = _resolve_focus_rvol_min_for_session(session, thresholds)
    print(
        "[FOCUS][RVOL_THRESHOLD] "
        f"session={session} rvol_min={threshold_value} source=RossPolicy.session_focus_rvol_min"
    )
    if daily_reason or focus_rvol_value is None:
        context["rvol_status"] = "UNKNOWN"
        if not thresholds.ross_daily_volume and _allow_pre_rvol_bypass(context, thresholds):
            context["degraded_rvol_gate_bypass"] = True
            context.setdefault("eligibility_reason_codes", []).append("PRE_RVOL_BYPASS_APPLIED")
            _apply_degraded_contract(context)
            print(
                "[FOCUS_GATE] "
                f"symbol={context.get('symbol')} focus_threshold_used={threshold_value} "
                f"rvol_metric_used={rvol_metric_used} rvol_metric_value=None "
                "reason=PRE_RVOL_BYPASS_APPLIED decision=KEEP_DEGRADED"
            )
            return None
        context.setdefault("eligibility_reason_codes", []).append(
            str(daily_reason or "PRE_RVOL_BYPASS_REJECTED")
        )
        print(
            "[FOCUS_GATE] "
            f"symbol={context.get('symbol')} focus_threshold_used={threshold_value} "
            f"rvol_metric_used={rvol_metric_used} rvol_metric_value=None "
            f"reason={daily_reason or 'WAIT_MISSING_RVOL'} decision=WAIT"
        )
        _emit_scanner_reference_trace("focus_gate_wait_missing_rvol", context)
        return "DROP_MISSING_RVOL"
    context["rvol_status"] = "RESOLVED"

    print(
        "[RVOL][AUTHORITY] "
        f"symbol={context.get('symbol')} primary={rvol_metric_used} "
        f"primary_value={focus_rvol_value} threshold={threshold_value} "
        f"rvol_discovery={rvol_discovery} rvol_phase={rvol_phase}"
    )

    if focus_rvol_value >= threshold_value:
        focus_decision = "KEEP"
        focus_reason = "PASS_RVOL_THRESHOLD"
        if focus_rvol_value >= 5.0:
            context["rvol_quality"] = "LIVE_QUALITY"
        else:
            context["rvol_quality"] = "SESSION_FOCUS_ACCEPTABLE"
            if thresholds.live_quality_required:
                context["selection_tier"] = context.get("selection_tier") or "SESSION_ADAPTATION"
    else:
        fallback_values = [] if thresholds.ross_daily_volume else [rvol_discovery, rvol_phase]
        fallback_pass = any(v is not None and v >= threshold_value for v in fallback_values)
        if fallback_pass:
            print(
                "[RVOL][FALLBACK_PASS] "
                f"symbol={context.get('symbol')} using_discovery_or_phase"
            )
            focus_decision = "KEEP"
            focus_reason = "PASS_RVOL_FALLBACK"
        else:
            print(
                "[RVOL][FOCUS_FAIL] "
                f"symbol={context.get('symbol')} reason=ALL_RVOL_BELOW_THRESHOLD"
            )
            focus_decision = "WAIT"
            focus_reason = "WAIT_RVOL_BELOW_THRESHOLD"

    print(
        "[FOCUS_GATE] "
        f"symbol={context.get('symbol')} focus_threshold_used={threshold_value} "
        f"rvol_metric_used={rvol_metric_used} rvol_metric_value={focus_rvol_value} "
        f"rvol_discovery={rvol_discovery} rvol_phase={rvol_phase} "
        f"reason={focus_reason} decision={focus_decision}"
    )
    _emit_scanner_reference_trace("focus_gate_eval", context)
    if focus_decision == "WAIT":
        return "DROP_RVOL_FOCUS"
    if volume is None:
        if context.get("volume_evidence") is not None and session not in {"PRE", "OVN"}:
            context["focus_volume_flag"] = "UNKNOWN_UNIT_OR_SOURCE"
            return "SOFT_FAIL_VOLUME"
        _log_focus_volume_drop(
            context=context,
            stage="focus",
            compared_field="volume",
            threshold=None,
            threshold_source="missing",
        )
        return "DROP_MISSING_VOLUME"
    if session in {"PRE", "OVN"}:
        effective_premarket_volume = premarket_volume if premarket_volume is not None else volume
        now_ny = sim_clock.astimezone(NY_TZ) if sim_clock is not None else datetime.now(NY_TZ)
        premarket_threshold = _resolve_premarket_volume_threshold(now_ny.time(), thresholds)
        relaxed_premarket_threshold = premarket_threshold * 0.2
        decision = "PASS" if effective_premarket_volume is not None and effective_premarket_volume >= relaxed_premarket_threshold else "FAIL"
        print(
            "[VOLUME_GATE_POLICY] "
            f"session={session} time_ny={now_ny.strftime('%H:%M')} "
            f"threshold={int(premarket_threshold)} relaxed_threshold={int(relaxed_premarket_threshold)} "
            f"symbol_volume={int(effective_premarket_volume or 0)} "
            f"decision={decision}"
        )
        if effective_premarket_volume is None or effective_premarket_volume < relaxed_premarket_threshold:
            _log_focus_volume_drop(
                context=context,
                stage="focus",
                compared_field="premarket_volume",
                threshold=float(relaxed_premarket_threshold),
                threshold_source="policy.session_aware_premarket_volume_relaxed",
            )
            print(f"[ROSS][GATE] symbol={context.get('symbol')} premarket_volume={int(effective_premarket_volume or 0)} FAIL")
            return "DROP_PREMARKET_VOLUME"
    else:
        focus_threshold, threshold_source = _focus_volume_threshold_for_session(session, thresholds)
        if volume < focus_threshold:
            context["focus_volume_flag"] = "WEAK"
            context["focus_volume_value"] = volume
            context["focus_volume_threshold"] = focus_threshold
            context["focus_volume_threshold_source"] = threshold_source
            print(
                "[FOCUS][SOFT_FAIL][VOLUME] "
                f"symbol={context.get('symbol')} value={volume:g} threshold={focus_threshold:g} "
                f"threshold_source={threshold_source} session={session}"
            )
            return "SOFT_FAIL_VOLUME"
    if thresholds.min_dollar_volume is not None:
        if dollar_volume is None:
            return "DROP_MISSING_DOLLAR_VOLUME"
        if dollar_volume < thresholds.min_dollar_volume:
            return "DROP_DOLLAR_VOLUME"
    if thresholds.spread_max_pct is not None:
        if spread_pct is None:
            return "DROP_MISSING_SPREAD"
        if spread_pct > thresholds.spread_max_pct:
            return "DROP_SPREAD"
    if thresholds.require_bid_ask and (bid is None or ask is None):
        print(
            "[FOCUS_GATE] "
            f"symbol={context.get('symbol')} focus_threshold_used={threshold_value} "
            f"rvol_metric_used={rvol_metric_used} rvol_metric_value={focus_rvol_value} "
            "reason=DROP_MISSING_BID_ASK decision=DROP"
        )
        return "DROP_MISSING_BID_ASK"
    print(
        "[FOCUS][PASS] "
        f"symbol={context.get('symbol')} focus_threshold_used={threshold_value} "
        f"rvol_metric_used={rvol_metric_used} rvol_metric_value={focus_rvol_value}"
    )
    return None


def _resolve_premarket_volume_threshold(session_time_ny: dtime, thresholds: GateThresholds) -> int:
    if session_time_ny < dtime(7, 30):
        return 10_000
    if session_time_ny < dtime(9, 30):
        return 50_000
    return int(thresholds.min_premarket_volume)


def _focus_volume_threshold_for_session(session: str, thresholds: GateThresholds) -> tuple[float, str]:
    normalized_session_map = {
        "MORNING": "RTH_OPEN",
        "OPENING": "RTH_OPEN",
        "MIDDAY": "RTH_MID",
        "AFTERNOON": "RTH_LATE",
        "EVENING": "AH",
    }
    session_key = normalize_session_label(session).upper()
    session_key = normalized_session_map.get(session_key, session_key)
    session_threshold = thresholds.session_focus_volume_min.get(session_key)
    if session_threshold is not None:
        return float(session_threshold), f"policy.session_focus_volume_min[{session_key}]"
    mapped_default = SESSION_DEFAULT_FOCUS_THRESHOLDS.get(session_key)
    if mapped_default is not None:
        return float(mapped_default), f"session_default[{session_key}]"
    return float(thresholds.focus_volume_min), "policy.min_volume"


def _focus_summary_counts(
    watchlist: Iterable[Dict[str, Any]], focus: Iterable[Dict[str, Any]]
) -> Dict[str, int]:
    rows = list(watchlist)
    accepted_symbols = {str(row.get("symbol")) for row in focus}
    accepted = sum(str(row.get("symbol")) in accepted_symbols for row in rows)
    rejected = sum(
        str(row.get("symbol")) not in accepted_symbols
        and bool(row.get("focus_drop_reason"))
        and row.get("focus_drop_reason") != "SOFT_FAIL_VOLUME"
        for row in rows
    )
    return {
        "evaluated": len(rows),
        "accepted": accepted,
        "rejected": rejected,
        "ranked_out": len(rows) - accepted - rejected,
    }


def _bounded_pass_focus_candidates(
    candidates: list[Dict[str, Any]],
    *,
    thresholds: GateThresholds,
    focus_limit: int,
) -> list[Dict[str, Any]]:
    bounded_limit = max(1, min(5, focus_limit))
    spread_limit = thresholds.spread_max_pct
    bounded_pool = [
        context
        for context in candidates
        if _safe_float(context.get("last_price"), None) is not None
        and (
            spread_limit is None
            or _safe_float(context.get("spread_pct"), None) is None
            or _safe_float(context.get("spread_pct"), None) <= spread_limit
        )
    ]
    bounded_pool.sort(key=lambda item: _safe_float(item.get("pct_change"), 0.0), reverse=True)
    return bounded_pool[:bounded_limit]


def _log_focus_volume_drop(
    *,
    context: Dict[str, Any],
    stage: str,
    compared_field: str,
    threshold: Optional[float],
    threshold_source: str,
) -> None:
    session = normalize_session_label(str(context.get("session") or ""))
    phase = str(context.get("phase") or session or "UNKNOWN")
    value = _safe_float(context.get(compared_field), None)
    threshold_value = "None" if threshold is None else f"{threshold:g}"
    value_repr = "None" if value is None else f"{value:g}"
    print(
        "[VOLUME_GATE] "
        f"symbol={context.get('symbol')} stage={stage} reason=DROP_VOLUME "
        f"field={compared_field} value={value_repr} threshold={threshold_value} "
        f"threshold_source={threshold_source} session={session} phase={phase}"
    )


def _attention_tier(vel5: int, vel10: int, vel30: int) -> str:
    if vel5 >= 3 or vel10 >= 5:
        return "T3"
    if vel5 >= 2 or vel10 >= 3 or vel30 >= 5:
        return "T2"
    if vel5 >= 1 or vel10 >= 2 or vel30 >= 3:
        return "T1"
    return "T0"


def _detect_catalyst_type(titles: Iterable[str]) -> Optional[str]:
    return next((kind for title in titles if (kind := classify_headline(title))), None)


def _detect_dilution(titles: Iterable[str]) -> bool:
    return any(detect_dilution(title) for title in titles)


def _news_provider_status(summary: Any) -> str:
    return _rss_news_provider_status(summary)


def _news_status_index(news_by_symbol: Dict[str, Dict[str, Any]]) -> tuple[Dict[str, int], Dict[str, List[str]]]:
    counts: Counter[str] = Counter()
    symbols_by_status: Dict[str, List[str]] = {}
    for symbol, context in news_by_symbol.items():
        status = str(context.get("news_diagnostic_status") or "unknown")
        counts[status] += 1
        symbols_by_status.setdefault(status, []).append(str(symbol).upper())
    return dict(counts), {status: sorted(symbols) for status, symbols in symbols_by_status.items()}


def _with_news_status_index(diagnostics: NewsDiagnostics, news_by_symbol: Dict[str, Dict[str, Any]]) -> NewsDiagnostics:
    counts, symbols_by_status = _news_status_index(news_by_symbol)
    return replace(
        diagnostics,
        result_status_counts=counts,
        symbols_by_status=symbols_by_status,
    )


def _disabled_news_diagnostics(
    *,
    news_enabled: bool,
    run_mode: Any,
    explicit_mock: bool,
    symbols: Iterable[str],
    status_override: str | None = None,
) -> NewsDiagnostics:
    normalized_symbols = _dedupe_sorted_symbols(symbols)
    if status_override:
        status = status_override
    elif not news_enabled:
        status = "provider_disabled"
    elif explicit_mock:
        status = "provider_disabled_for_mock"
    else:
        status = f"provider_disabled_for_{normalize_run_mode(run_mode).lower()}"
    counts = {status: len(normalized_symbols)} if normalized_symbols else {}
    symbols_by_status = {status: normalized_symbols} if normalized_symbols else {}
    return NewsDiagnostics(
        news_degraded=False,
        news_gate_bypassed=False,
        failure_reason=status,
        rss_sources=0,
        rss_failures=0,
        rss_failure_summary={},
        provider_status=status,
        result_status_counts=counts,
        symbols_by_status=symbols_by_status,
    )


def _prep_tag_to_catalyst_type(tag: Any) -> Optional[str]:
    normalized = str(tag or "").strip().lower()
    if not normalized or normalized in {"generic", "none", "offering"}:
        return None
    return {
        "earnings": "EARNINGS",
        "guidance": "EARNINGS",
        "fda_clinical": "FDA",
        "contract_order": "CONTRACT",
        "partnership": "CONTRACT",
        "acquisition_merger": "ACQUISITION",
        "upgrade_analyst": "ANALYST_ACTION",
        "sector_sympathy": "SECTOR_SYMPATHY",
    }.get(normalized, normalized.upper())


def _parse_utc_datetime(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _merge_news_contexts(
    base: Dict[str, Dict[str, Any]],
    preferred: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    merged = dict(base)
    for symbol, context in preferred.items():
        current = merged.get(symbol)
        if current is None:
            merged[symbol] = context
            continue
        left, right = current.get("catalyst_evidence"), context.get("catalyst_evidence")
        if left and right:
            from src.news.evidence_store import evidence_from_mapping
            issuer = left["issuer"]
            candidate = NewsCandidate(**issuer)
            items = tuple(item for row in left["evidence"] + right["evidence"]
                          if (item := evidence_from_mapping(row)) is not None)
            # Reassess both fact cohorts. Neither old positive flags nor old
            # acquisition receipts can override new veto facts or publication age.
            combined = _ross_news_context_from_evidence(symbol, items, None,
                NewsBatchResult(candidates=(candidate,)))
            for key in ("news_available", "news_provider_status", "acquisition_health", "acquisition_reason",
                        "acquisition_available", "source_coverage_complete", "source_coverage_status",
                        "search_completeness_established", "coverage_deadline_exhausted", "issuer_query_outcomes"):
                if key in current:
                    combined[key] = current[key]
            combined["catalyst_evidence"]["acquisition_snapshot"]["health"] = combined.get("acquisition_health", "unknown")
            combined["catalyst_evidence"]["acquisition_snapshot"]["reason"] = combined.get("acquisition_reason", "acquisition_not_verified")
            merged[symbol] = combined
        elif context.get("dilution_flag"):
            # Preserve preexisting conservative vetoes; never promote an opaque
            # legacy positive over a newer canonical acquisition.
            merged[symbol] = context
        elif not left and not current.get("dilution_flag") and context.get("ross_catalyst_valid"):
            merged[symbol] = context
    return merged


def _merge_rss_failure_summaries(*summaries: Any) -> RssFailureSummary:
    return _rss_merge_rss_failure_summaries(*summaries)


def _metadata_value_from_context(context: Dict[str, Any], key: str) -> Any:
    value = context.get(key)
    if value:
        return value
    quote_contract = context.get("quote_contract")
    if isinstance(quote_contract, dict):
        return quote_contract.get(key)
    return None


def _news_alias_values(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, (set, frozenset)):
        return tuple(sorted(item for item in value if isinstance(item, str) and item.strip()))
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str) and item.strip())
    return ()


def _news_acquisition_order(contexts, survivors):
    """Spend the existing issuer-query cap on discovery survivors first.

    Retain rejected symbols for explicit partial-coverage accounting. This changes
    acquisition priority only, never strategy ranking or membership.
    """
    eligible = {row.get("symbol") for row in survivors}
    return sorted(contexts, key=lambda row: row.get("symbol") not in eligible)


def _news_symbol_metadata_for_contexts(contexts: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    metadata_keys = (
        "company_name",
        "companyName",
        "issuer_name",
        "issuerName",
        "security_name",
        "securityName",
        "long_name",
        "longName",
        "short_name",
        "shortName",
        "contract_description",
        "contractDescription",
        "description",
        "name",
        "aliases", "alias", "company_aliases", "issuer_aliases",
        "exchange", "primary_exchange", "primaryExchange", "local_symbol", "localSymbol",
        "trading_class", "tradingClass", "currency", "instrument_type", "secType",
        "con_id", "conId", "isin", "figi", "cik", "lei",
    )
    metadata_by_symbol: Dict[str, Dict[str, Any]] = {}
    for position, context in enumerate(contexts, 1):
        symbol = str(context.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        values = {
            key: _metadata_value_from_context(context, key)
            for key in metadata_keys
            if _metadata_value_from_context(context, key)
        }
        if RossPolicy().issuer_query_enabled:
            rank = _metadata_value_from_context(context, "priority_rank")
            # Preserve caller priority before the cap; no new ranking authority.
            values["priority_rank"] = rank if isinstance(rank, int) and not isinstance(rank, bool) and rank > 0 else position
        if context.get("con_id_is_synthetic"):
            values.pop("con_id", None)
            values.pop("conId", None)
        for key in ("aliases", "alias", "company_aliases", "issuer_aliases"):
            if key in values:
                values[key] = _news_alias_values(values[key])
        for key in ("con_id", "conId"):
            if key in values:
                value = values[key]
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    continue
                if isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
                    values[key] = int(value)
                else:
                    values.pop(key)
        if values:
            metadata_by_symbol[symbol] = values
    return metadata_by_symbol


def _dedupe_bounded_headlines(headlines: Iterable[Headline], max_entries_per_symbol: int) -> List[Headline]:
    return _rss_dedupe_bounded_headlines(headlines, max_entries_per_symbol)


def _headline_is_fresh(headline: Headline, now_ts: float) -> bool:
    return max(0.0, (now_ts - headline.published_ts) / 60.0) <= NEWS_AGE_MAX_MINUTES


def _headlines_have_confirmed_catalyst(headlines: Iterable[Headline], now_ts: float | None = None) -> bool:
    current_ts = time.time() if now_ts is None else now_ts
    for headline in headlines:
        if not _headline_is_fresh(headline, current_ts):
            continue
        if _detect_catalyst_type([headline.title]) and not _detect_dilution([headline.title]):
            return True
    return False


def _headline_quality_counts(headlines_by_symbol: Dict[str, List[Headline]], now_ts: float) -> tuple[int, int]:
    qualifying = 0
    non_qualifying = 0
    for headlines in headlines_by_symbol.values():
        for headline in _dedupe_bounded_headlines(headlines, int(get_config("NEWS_MAX_ENTRIES_PER_SYMBOL") or 5)):
            is_qualifying = (
                _headline_is_fresh(headline, now_ts)
                and bool(_detect_catalyst_type([headline.title]))
                and not _detect_dilution([headline.title])
            )
            if is_qualifying:
                qualifying += 1
            else:
                non_qualifying += 1
    return qualifying, non_qualifying


def _news_stage_budget_seconds() -> float:
    try:
        return max(0.0, float(get_config("NEWS_TOTAL_BUDGET_S") or 0.0))
    except Exception:
        return 0.0


def _news_extended_tier_reserve_fraction() -> float:
    try:
        raw = get_config("NEWS_EXTENDED_TIER_RESERVE_FRACTION")
    except Exception:
        return 0.0
    return _rss_extended_tier_reserve_fraction(raw)


def _news_fast_tier_budget_seconds(total_budget_seconds: float, *, extended_sources_available: bool) -> float:
    return _rss_fast_tier_budget_seconds(
        total_budget_seconds,
        extended_sources_available=extended_sources_available,
        extended_reserve_fraction=_news_extended_tier_reserve_fraction(),
    )


def _news_stage_remaining_seconds(stage_deadline_s: float) -> float:
    return _rss_stage_remaining_seconds(stage_deadline_s)


def _news_stage_elapsed_seconds(stage_started_at_s: float) -> float:
    return _rss_stage_elapsed_seconds(stage_started_at_s)


def _news_config_float(name: str, default: float) -> float:
    try:
        return float(get_config(name))
    except Exception:
        return default


def _news_config_int(name: str, default: int) -> int:
    try:
        return int(get_config(name))
    except Exception:
        return default


def _ross_news_request() -> NewsRequest:
    presentation = max(1, _news_config_int("NEWS_MAX_ENTRIES_PER_SYMBOL", 5))
    enabled = RossPolicy().issuer_query_enabled
    from src.strategies.ross_momentum.policy.catalyst_policy import next_session_request_metadata, PROTECTED_WITNESS_SLOTS
    extra = next_session_request_metadata() if enabled else {}
    return NewsRequest(
        strategy_id="ross_momentum",
        lookback_seconds=max(0.0, _news_config_float("NEWS_LOOKBACK_HOURS", 24.0)) * 3600.0,
        freshness_seconds=float(NEWS_AGE_MAX_MINUTES * 60),
        include_generic_news=True,
        need_heat=True,
        need_velocity=True,
        need_reliability=True,
        max_evidence_per_symbol=presentation + (PROTECTED_WITNESS_SLOTS if extra else int(enabled)),
        metadata=({"qualification_profile": ROSS_ISSUER_EVENT_PROFILE, "presentation_limit": presentation,
                   "retention_selector": select_qualification_evidence, "fallback_resolver": unresolved_issuer_news, **extra} if enabled else {}),
        audit_reason="ross_readonly_scanner_news",
    )


def _ross_retrieval_policy(
    *,
    refresh_mode: str,
    network_allowed: bool,
    refresh_symbols: Iterable[str] = (),
    source_groups: tuple[str, ...] = ("FAST_TRADING", "PREP_EXTENDED"),
    tier_budgets: Optional[Dict[str, float]] = None,
    total_budget_seconds: float | None = None,
) -> RetrievalPolicy:
    normalized_refresh_symbols = tuple(_dedupe_sorted_symbols(refresh_symbols))
    metadata: Dict[str, Any] = {}
    enabled = RossPolicy().issuer_query_enabled
    if enabled:
        source_groups = ("FAST_TRADING", "PREP_EXTENDED", "ROSS_ISSUER_QUERY")
        total_budget_seconds = min(8.0, _news_stage_budget_seconds())
        reserve = _news_extended_tier_reserve_fraction()
        tier_budgets = {"fast": total_budget_seconds * (1-reserve), "extended": total_budget_seconds * reserve}
        metadata.update(ross_issuer_query=True, require_compatible_acquisition=True,
                        query_limit=RossPolicy().issuer_query_limit, qualification_profile=ROSS_ISSUER_EVENT_PROFILE,
                        operational_scheduling_contract=OPERATIONAL_SCHEDULING_CONTRACT)
    if normalized_refresh_symbols:
        metadata["refresh_symbols"] = normalized_refresh_symbols
        metadata["unresolved_symbols"] = normalized_refresh_symbols
    return RetrievalPolicy(
        source_groups=source_groups,
        provider_groups=("rss_batch",),
        allow_cache_read=True,
        allow_cache_write=True,
        refresh_mode=refresh_mode,  # type: ignore[arg-type]
        network_allowed=network_allowed,
        total_budget_seconds=(
            _news_stage_budget_seconds()
            if total_budget_seconds is None
            else max(0.0, float(total_budget_seconds))
        ),
        refresh_interval_seconds=_news_config_float("NEWS_REFRESH_SECONDS_RTH", 90.0) if enabled else None,
        tier_budgets=tier_budgets or {},
        extended_reserve_fraction=_news_extended_tier_reserve_fraction(),
        request_timeout_seconds=max(0.0, _news_config_float("NEWS_REQUEST_TIMEOUT_S", 5.0)),
        fallback_mode="unresolved_only",
        metadata=metadata,
    )


def _news_intelligence_service_for_scanner() -> CanonicalNewsIntelligenceService:
    from src.news.rss_lifecycle import RssFetchLifecycle
    return CanonicalNewsIntelligenceService(
        retrieval_provider=BatchRssNewsIntelligenceProvider(
            lifecycle=RssFetchLifecycle() if RossPolicy().issuer_query_enabled else None,
            fast_fetcher=fetch_fast_headlines_for_symbols,
            extended_fetcher=fetch_headlines_for_symbols,
        )
    )


def _first_metadata_value(metadata: Dict[str, Any], keys: Iterable[str]) -> Optional[str]:
    for key in keys:
        value = metadata.get(key)
        if value:
            return str(value)
    return None


def _news_candidates_for_symbols(
    symbols: Iterable[str],
    symbol_metadata_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
) -> tuple[NewsCandidate, ...]:
    metadata_by_symbol = symbol_metadata_by_symbol or {}
    candidates: list[NewsCandidate] = []
    for symbol in _dedupe_sorted_symbols(symbols):
        metadata = dict(metadata_by_symbol.get(symbol, {}) or {})
        for key in ("aliases", "alias", "company_aliases", "issuer_aliases"):
            if key in metadata:
                metadata[key] = _news_alias_values(metadata[key])
        aliases = metadata.get("aliases") or metadata.get("alias") or metadata.get("company_aliases") or metadata.get("issuer_aliases") or ()
        company_name = _first_metadata_value(
            metadata,
            (
                "company_name",
                "companyName",
                "issuer_name",
                "issuerName",
                "security_name",
                "securityName",
                "long_name",
                "longName",
                "short_name",
                "shortName",
                "contract_description",
                "contractDescription",
                "description",
                "name",
            ),
        )
        candidates.append(
            NewsCandidate(
                symbol=symbol,
                company_name=company_name,
                aliases=aliases,
                exchange=_first_metadata_value(metadata, ("exchange", "primary_exchange", "primaryExchange")),
                priority_rank=metadata.get("priority_rank"),
                price=_safe_float(metadata.get("last_price"), None),
                gap_pct=_safe_float(metadata.get("gap_pct") or metadata.get("pct_change"), None),
                percentage_move=_safe_float(metadata.get("pct_change"), None),
                float_shares=int(metadata["float_shares"]) if metadata.get("float_shares") is not None else None,
                absolute_share_volume=(
                    int(metadata["volume"]) if metadata.get("volume") is not None
                    and READ_ONLY_VOLUME_DIAGNOSTIC not in (metadata.get("data_quality_flags") or ()) else None
                ),
                relative_volume_rvol=_safe_float(metadata.get("rvol"), None),
                metadata=metadata,
            )
        )
    return tuple(candidates)


def _news_intelligence_diag(result: NewsBatchResult) -> Dict[str, Any]:
    return dict(result.diagnostics.diagnostics or {})


def _refresh_diag_value(diagnostics: Dict[str, Any], key: str, default: Any = None) -> Any:
    refresh = diagnostics.get("refresh_diagnostics")
    if isinstance(refresh, dict) and key in refresh:
        return refresh.get(key)
    return diagnostics.get(key, default)


def _evidence_signature(
    evidence: Iterable[NewsEvidence],
    summary: NewsEvidenceSummary | None,
    *,
    candidate: NewsCandidate | None = None,
    diagnostics: Any = None,
) -> tuple[Any, ...]:
    # Snapshot all context authority inputs, including exact-case text, summary
    # issuer mentions, metadata, freshness, metrics and retrieval failure state.
    # Storing only IDs (or references to mutable metadata) can reuse stale authority.
    payload = {
        "evidence": [asdict(item) for item in evidence],
        "summary": asdict(summary) if summary is not None else None,
        "candidate": asdict(candidate) if candidate is not None else None,
        "diagnostics": asdict(diagnostics) if diagnostics is not None else None,
    }
    encoded = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=True).encode("utf-8")
    return (hashlib.sha256(encoded).hexdigest(),)


def _evidence_source_mode(evidence: Iterable[NewsEvidence], summary: NewsEvidenceSummary | None) -> str:
    items = list(evidence)
    if not items:
        if summary is not None and summary.cache_state in {"hit", "stale"}:
            return "news_intelligence_cache"
        return "news_intelligence"
    providers = {str(item.provider or "") for item in items}
    tiers = {str(item.source_tier or "") for item in items}
    cache_states = {str(item.cache_state or "") for item in items}
    if "extended" in tiers:
        return "rss_batch_extended"
    if providers == {"prep_cache"}:
        return "prep_cache"
    if "rss_batch" in providers and "not_checked" in cache_states:
        return "rss_batch"
    if "prep_cache" in providers:
        return "news_intelligence_prep_cache"
    return "news_intelligence_cache"


def _evidence_domains_and_links(evidence: Iterable[NewsEvidence]) -> tuple[list[str], list[str]]:
    domains: list[str] = []
    links: list[str] = []
    seen_domains: set[str] = set()
    for item in evidence:
        domain = str(item.source_domain or "")
        if not domain and item.url:
            domain = item.url.split("/")[2] if "//" in item.url else item.url
        if domain and domain not in seen_domains:
            seen_domains.add(domain)
            domains.append(domain)
        if len(links) < 5 and item.url:
            links.append(str(item.url))
    return domains[:2], links[:5]


def _fresh_evidence_count(evidence: Iterable[NewsEvidence]) -> int:
    count = 0
    for item in evidence:
        if item.stale is False:
            count += 1
            continue
        if item.stale is None and item.age_seconds is not None and item.age_seconds <= NEWS_AGE_MAX_MINUTES * 60:
            count += 1
    return count


def _evidence_age_minutes(evidence: Iterable[NewsEvidence]) -> Optional[int]:
    ages = [item.age_seconds for item in evidence if item.age_seconds is not None]
    if not ages:
        return None
    return int(max(0.0, min(ages)) // 60)


def _summary_velocity(summary: NewsEvidenceSummary | None, evidence: Iterable[NewsEvidence], attr: str, seconds: int) -> int:
    if summary is not None:
        value = getattr(summary, attr, None)
        if value is not None:
            return int(value)
    return sum(1 for item in evidence if item.age_seconds is not None and item.age_seconds <= seconds)


def _catalyst_type_from_evidence(evidence: Iterable[NewsEvidence]) -> Optional[str]:
    items = list(evidence)
    catalyst_type = _detect_catalyst_type([str(item.headline or "") for item in items])
    if catalyst_type:
        return catalyst_type
    for item in items:
        for raw_value in (
            item.catalyst_classification,
            item.event_class,
            dict(item.raw or {}).get("catalyst_tag"),
        ):
            mapped = _prep_tag_to_catalyst_type(raw_value)
            if mapped:
                return mapped
    return None


def _dilution_from_evidence(evidence: Iterable[NewsEvidence]) -> bool:
    items = list(evidence)
    if _detect_dilution([str(item.headline or "") for item in items]):
        return True
    return any(
        bool(item.dilution_or_offering)
        or str(dict(item.raw or {}).get("catalyst_tag") or "").strip().lower() == "offering"
        for item in items
    )


def _news_retrieval_state_for_symbol(
    symbol: str,
    summary: NewsEvidenceSummary | None,
    result: NewsBatchResult,
) -> tuple[bool, bool]:
    """Keep per-symbol unavailability separate from batch budget exhaustion."""
    incomplete_negative = bool(
        summary is not None
        and summary.provider_available is False
        and summary.retrieval_status in {"unknown", "not_requested"}
        and not summary.budget_exhausted
        and summary.provider_status in {None, "", "unknown", "not_requested", "available"}
    )
    if summary is not None:
        if not incomplete_negative and (summary.retrieval_unavailable or summary.provider_status in {"provider_unavailable", "provider_request_failure"}):
            return True, summary.budget_exhausted or summary.retrieval_status == "budget_exhausted"
        if summary.retrieval_status in {"available", "partial", "cache_hit"}:
            return False, False
        # Reachability or an optional/default summary does not prove completion.
        # Retain explicit failure facts for this symbol without affecting a
        # different symbol whose summary reports a definite successful outcome.
    diagnostics = result.diagnostics
    if diagnostics.unresolved_symbols and symbol not in diagnostics.unresolved_symbols:
        return incomplete_negative, False
    return (
        incomplete_negative or diagnostics.unavailable
        or symbol in diagnostics.unresolved_symbols
        or diagnostics.provider_status in {"provider_unavailable", "provider_request_failure"},
        diagnostics.budget_exhausted or diagnostics.retrieval_status == "budget_exhausted",
    )


def _news_provider_status_for_symbol(
    symbol: str,
    summary: NewsEvidenceSummary | None,
    result: NewsBatchResult,
) -> str:
    if summary is None:
        return result.diagnostics.provider_status or "cache_miss"
    incomplete_negative = bool(
        summary.provider_available is False
        and summary.retrieval_status in {"unknown", "not_requested"}
        and not summary.budget_exhausted
        and summary.provider_status in {None, "", "unknown", "not_requested", "available"}
    )
    if summary.provider_status and not incomplete_negative:
        return summary.provider_status
    if summary.provider_available is False:
        if incomplete_negative:
            diagnostics = result.diagnostics
            applies = not diagnostics.unresolved_symbols or symbol in diagnostics.unresolved_symbols
            failed = (diagnostics.unavailable or symbol in diagnostics.unresolved_symbols
                      or diagnostics.provider_status in {"provider_unavailable", "provider_request_failure"})
            if applies and failed:
                return diagnostics.provider_status or "unknown"
        return summary.provider_status or "provider_unavailable"
    return "available" if summary.provider_available is True else "unknown"


def _empty_news_context_from_summary(
    symbol: str,
    summary: NewsEvidenceSummary | None,
    result: NewsBatchResult,
) -> Dict[str, Any]:
    diagnostics = _news_intelligence_diag(result)
    provider_status = _news_provider_status_for_symbol(symbol, summary, result)
    cache_state = (summary.cache_state if summary is not None else result.diagnostics.cache_state) or "not_checked"
    retrieval_unavailable, budget_exhausted = _news_retrieval_state_for_symbol(symbol, summary, result)
    if retrieval_unavailable and provider_status in {"provider_unavailable", "provider_request_failure"}:
        news_status = provider_status
        news_available = False
        notes = provider_status
    elif budget_exhausted:
        news_status = "budget_exhausted"
        news_available = False
        notes = "News retrieval budget exhausted before full source coverage"
    elif summary is not None and summary.diagnostics.get("objective_news_status") in (
        "partial_coverage_no_match_observed", "coverage_unknown",
    ):
        # An explicit incomplete-coverage fact is more precise than generic
        # unresolved-symbol unavailability, but never masks hard provider or
        # budget failures handled above.
        news_status = summary.diagnostics["objective_news_status"]
        news_available = False
        notes = news_status
    elif retrieval_unavailable:
        news_status = "provider_unavailable"
        news_available = False
        notes = provider_status
    else:
        news_status = "no_recent_news"
        news_available = True
        notes = "No recent news present"
    return {
        "news_present": False,
        "qualification_reason": "no_valid_canonical_event",
        "acquisition_health": "healthy" if news_available else "degraded",
        "acquisition_reason": "acquisition_available" if news_available else "acquisition_unavailable",
        "news_available": news_available,
        "first_seen_ts": None,
        "news_age_minutes": None,
        "velocity_5m": 0,
        "velocity_10m": 0,
        "velocity_30m": 0,
        "attention_tier": "T0",
        "top_domains": [],
        "top_links": [],
        "catalyst_type": None,
        "dilution_flag": False,
        "gam_ea_eligible": False,
        "ross_catalyst_valid": False,
        "ross_catalyst_notes": notes,
        "news_count": 0,
        "fresh_news_count": 0,
        "stale_news_count": 0,
        "top_news_title": None,
        "top_news_age_hours": None,
        "top_news_catalyst_tag": None,
        "news_source_mode": "news_intelligence_cache" if cache_state in {"hit", "stale"} else "news_intelligence",
        "news_asof": datetime.now(timezone.utc).isoformat(),
        "news_provider_status": provider_status,
        "news_diagnostic_status": news_status,
        "news_intelligence_cache_state": cache_state,
        "news_intelligence_evidence_ids": tuple(),
        "news_intelligence_source_provenance": diagnostics.get("source_provenance_by_symbol", {}).get(symbol, []),
        "news_intelligence_match_types": diagnostics.get("match_types_by_symbol", {}).get(symbol, []),
        "news_heat_score": None,
        "news_hotness_score": None,
        "news_top_source_credibility_score": None,
        "news_source_reliability_score": None,
        "news_independent_source_count": 0,
        "velocity_60m": 0,
    }



def _ross_news_context_from_evidence(
    symbol: str,
    evidence: tuple[NewsEvidence, ...],
    summary: NewsEvidenceSummary | None,
    result: NewsBatchResult,
) -> Dict[str, Any]:
    original_evidence_count = len(evidence)
    accepted_evidence = []
    for item in evidence:
        if _evidence_issuer_relevance_verified(symbol, item, result):
            accepted_evidence.append(item)
        else:
            print(
                "[NEWS][RELEVANCE_REJECT] "
                f"symbol={symbol} evidence_id={item.evidence_id} reason=issuer_match_unverified"
            )
    evidence = tuple(accepted_evidence)
    relevance_filtered = len(evidence) != original_evidence_count
    if not evidence:
        context = _empty_news_context_from_summary(symbol, summary, result)
        if relevance_filtered:
            context["news_intelligence_source_provenance"] = []
            context["news_intelligence_match_types"] = []
        return context

    ordered = tuple(
        sorted(
            evidence,
            key=lambda item: (
                item.age_seconds is None,
                item.age_seconds if item.age_seconds is not None else float("inf"),
                str(item.headline or ""),
            ),
        )
    )
    presentation_limit = int(result.request.metadata.get("presentation_limit", len(ordered))) if result.request else len(ordered)
    from src.news.evidence_store import publication_facts
    presentation = tuple(publication_facts(ordered)[:presentation_limit])
    if not presentation:
        presentation = ordered[:presentation_limit]  # Orphan veto still cannot disappear.
    qualification_split = bool(result.request and result.request.metadata.get("qualification_profile"))
    metrics_filtered = relevance_filtered or qualification_split
    diagnostics = _news_intelligence_diag(result)
    news_age_minutes = _evidence_age_minutes(presentation)
    fresh_news_count = _fresh_evidence_count(presentation)
    stale_news_count = max(len(presentation) - fresh_news_count, 0)
    news_is_fresh = news_age_minutes is not None and news_age_minutes <= NEWS_AGE_MAX_MINUTES
    # Stored per-item fields can themselves contain the original batch's
    # aggregate metrics. After rejecting evidence, derive a fresh cohort view
    # from accepted text/source/time facts, never those inherited aggregates.
    filtered_metrics = None
    if metrics_filtered:
        metric_now = time.time()
        metric_headlines = [
            Headline(
                title=str(item.headline or ""),
                source=str(item.observed_source or item.original_source or item.source_domain or ""),
                published_ts=(
                    metric_now - item.age_seconds if item.age_seconds is not None
                    else item.published_at.timestamp() if item.published_at is not None
                    else 0.0
                ),
                url=str(item.url or ""),
            )
            for item in presentation
        ]
        filtered_metrics = normalize_headlines(metric_headlines, now_ts=metric_now)
    velocity_summary = None if metrics_filtered else summary
    vel5 = _summary_velocity(velocity_summary, presentation, "velocity_5m", 5 * 60)
    vel10 = _summary_velocity(velocity_summary, presentation, "velocity_10m", 10 * 60)
    vel30 = _summary_velocity(velocity_summary, presentation, "velocity_30m", 30 * 60)
    vel60 = _summary_velocity(velocity_summary, presentation, "velocity_60m", 60 * 60)
    attribution = [assess_issuer_event(symbol, item, result.candidates, request=result.request) for item in ordered]
    qualifying_ids = {row["evidence_id"] for row in attribution if row["qualified"]}
    catalyst_type = next((row["catalyst_type"] for row in attribution if row["qualified"]), None)
    dilution_flag = _dilution_from_evidence(ordered)
    retrieval_unavailable, budget_exhausted = _news_retrieval_state_for_symbol(symbol, summary, result)
    # Event validity is independent of acquisition health. Facts are reclassified
    # above on every boundary; an expired/failed receipt cannot erase a valid event.
    ross_catalyst_valid = bool(qualifying_ids and not dilution_flag)
    acquisition_reason = ("budget_exhausted" if budget_exhausted else
                          "acquisition_unavailable" if retrieval_unavailable else "acquisition_available")
    if summary is not None and summary.provider_status == "coverage_unknown":
        acquisition_reason = "acquisition_receipt_expired_or_incompatible"
    acquisition_health = "degraded" if retrieval_unavailable or budget_exhausted else "healthy"
    candidate = next((row for row in result.candidates if row.normalized_symbol == symbol), None)
    from src.strategies.ross_momentum.policy.catalyst_lifecycle import evidence_handoff
    handoff = evidence_handoff(symbol, ordered, candidate,
        acquisition_health=acquisition_health, acquisition_reason=acquisition_reason, request=result.request)
    if ross_catalyst_valid:
        news_status = "catalyst_confirmed"
    elif budget_exhausted:
        news_status = "budget_exhausted"
    elif retrieval_unavailable:
        news_status = "provider_unavailable"
    elif not news_is_fresh:
        news_status = "stale_news"
    else:
        news_status = "news_present_non_qualifying"
    gam_ea_eligible = bool(
        not dilution_flag
        and news_age_minutes is not None
        and news_age_minutes <= NEWS_AGE_MAX_MINUTES
    )
    domains, links = _evidence_domains_and_links(presentation)
    top_news = presentation[0]
    reliability_values = [
        float(value)
        for item in presentation
        for value in (item.source_reliability_score, item.source_credibility_score)
        if value is not None
    ]
    heat_values = [float(item.heat_score) for item in presentation if item.heat_score is not None]
    hotness_values = [float(item.hotness_score) for item in presentation if item.hotness_score is not None]
    source_provenance = diagnostics.get("source_provenance_by_symbol", {}).get(symbol, [])
    match_types = diagnostics.get("match_types_by_symbol", {}).get(symbol, [])
    independent_source_count = summary.independent_source_count if summary is not None else 0
    if filtered_metrics is not None:
        heat_values = [compute_news_heat_score(filtered_metrics)]
        hotness_values = heat_values
        reliability_values = [float(filtered_metrics.get("news_top_source_credibility_score") or 0.0)]
        independent_source_count = int(filtered_metrics.get("news_sources_count") or 0)
        source_provenance = [
            {
                "source": item.observed_source or item.original_source,
                "domain": item.source_domain,
                "url": item.url,
                "published_at": item.published_at.isoformat() if item.published_at else None,
                "source_group": item.source_group,
                "source_tier": item.source_tier,
                "cache_state": item.cache_state,
                "retrieval_status": item.retrieval_status,
            }
            for item in presentation
        ]
        match_types = sorted({str(item.match_type) for item in presentation if item.match_type})
    return {
        "news_present": True,
        "news_available": not retrieval_unavailable,
        "qualification_reason": "retained_dilution_veto" if dilution_flag else "verified_issuer_event_valid" if qualifying_ids else "no_valid_canonical_event",
        "acquisition_health": acquisition_health,
        "acquisition_reason": acquisition_reason,
        "catalyst_evidence": handoff,
        "first_seen_ts": min(
            (
                item.first_seen_at.timestamp()
                for item in presentation
                if item.first_seen_at is not None
            ),
            default=None,
        ),
        "news_age_minutes": news_age_minutes,
        "velocity_5m": vel5,
        "velocity_10m": vel10,
        "velocity_30m": vel30,
        "attention_tier": _attention_tier(vel5, vel10, vel30),
        "top_domains": domains,
        "top_links": links,
        "catalyst_type": catalyst_type,
        "dilution_flag": dilution_flag,
        "gam_ea_eligible": gam_ea_eligible,
        "ross_catalyst_valid": ross_catalyst_valid,
        "ross_catalyst_notes": "Catalyst present" if ross_catalyst_valid else news_status,
        "news_count": len(presentation),
        "qualification_evidence_count": len(ordered),
        "qualification_decisions": attribution,
        "qualification_evidence_ids": [item.evidence_id for item in ordered],
        "qualifying_evidence_ids": sorted(qualifying_ids),
        "presentation_evidence_ids": [item.evidence_id for item in presentation],
        "fresh_news_count": fresh_news_count,
        "stale_news_count": stale_news_count,
        "top_news_title": top_news.headline if top_news else None,
        "top_news_age_hours": round((news_age_minutes or 0) / 60.0, 3) if news_age_minutes is not None else None,
        "top_news_catalyst_tag": (_detect_catalyst_type([str(top_news.headline or "")]) or "generic") if qualification_split else catalyst_type or dict(top_news.raw or {}).get("catalyst_tag") or "generic",
        "news_source_mode": _evidence_source_mode(ordered, summary),
        "news_asof": datetime.now(timezone.utc).isoformat(),
        "news_provider_status": _news_provider_status_for_symbol(symbol, summary, result),
        "news_diagnostic_status": news_status,
        "news_intelligence_cache_state": (summary.cache_state if summary is not None else result.diagnostics.cache_state),
        "news_intelligence_evidence_ids": tuple(item.evidence_id for item in ordered if item.evidence_id),
        "news_intelligence_source_provenance": source_provenance,
        "news_intelligence_match_types": match_types,
        "news_heat_score": max(heat_values) if heat_values else None,
        "news_hotness_score": max(hotness_values) if hotness_values else None,
        "news_top_source_credibility_score": max(reliability_values) if reliability_values else None,
        "news_source_reliability_score": max(reliability_values) if reliability_values else None,
        "news_independent_source_count": independent_source_count,
        "velocity_60m": vel60,
    }


def _ross_operational_acquisition_scope(symbol, summary, result):
    coverage = _refresh_diag_value(_news_intelligence_diag(result), "operational_acquisition_by_symbol", {})
    if not coverage and summary is not None:
        coverage = summary.diagnostics.get("last_retrieval", {}).get("coverage", {}).get("diagnostics", {}).get("operational_acquisition_by_symbol", {})
    return coverage.get(symbol, {})


def _ross_news_contexts_from_news_intelligence_result(
    result: NewsBatchResult,
) -> Dict[str, Dict[str, Any]]:
    # Same-second requests can have different presentation limits, retention
    # contracts or publication bounds. Snapshot the complete request once per batch.
    # Retrieval diagnostics cover every symbol and can be much larger than
    # the individual evidence rows. Avoid hashing that same payload N times.
    batch_key = hashlib.sha256(json.dumps({
        "request": asdict(result.request) if result.request is not None else None,
        "diagnostics": asdict(result.diagnostics) if result.diagnostics is not None else None,
    }, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    news_by_symbol: Dict[str, Dict[str, Any]] = {}
    for symbol in result.symbols:
        normalized = str(symbol or "").strip().upper()
        if not normalized:
            continue
        evidence = result.evidence_for_symbol(normalized)
        summary = result.summary_for_symbol(normalized)
        candidate = next((row for row in result.candidates if row.normalized_symbol == normalized), None)
        signature = _evidence_signature(evidence, summary, candidate=candidate)
        cached = _NEWS_CACHE.get(normalized)
        now_ts = time.time()
        # Integer-second metric reuse must not retain authority across the exact
        # publication/future or inclusive six-hour qualification boundary.
        time_states = tuple(issuer_event_time_state(item, now_ts=now_ts, request=result.request) for item in evidence)
        signature = (*signature, int(now_ts), time_states, batch_key,
                     repr(_ross_operational_acquisition_scope(normalized, summary, result)))
        if cached and cached.get("signature") == signature:
            context = deepcopy(cached["context"])
            news_by_symbol[normalized] = context
            print(f"[NEWS] symbol={normalized} catalyst_tag={context.get('catalyst_type') or 'NONE'} news_changed=False")
            continue
        context = _ross_news_context_from_evidence(normalized, evidence, summary, result)
        if result.request and result.request.metadata.get("qualification_profile") == ROSS_ISSUER_EVENT_PROFILE:
            acquisition = _refresh_diag_value(_news_intelligence_diag(result), "issuer_query", {})
            if not acquisition and summary is not None:
                acquisition = summary.diagnostics.get("last_retrieval", {}).get("coverage", {}).get("diagnostics", {}).get("issuer_query", {})
            outcomes = acquisition.get("per_issuer", {}).get(normalized, [])
            scope = _ross_operational_acquisition_scope(normalized, summary, result)
            context["acquisition_available"] = bool(scope.get("acquisition_completed"))
            context["source_coverage_complete"] = bool(scope.get("source_coverage_complete"))
            context["source_coverage_status"] = scope.get("source_coverage_status", "unknown")
            context["search_completeness_established"] = False
            context["coverage_deadline_exhausted"] = bool(scope.get("coverage_deadline_exhausted"))
            # Partial acquisition can supply a validated positive witness, but
            # cannot prove catalyst absence. Keep observed dilution vetoes and
            # their explicit reasons even when mandatory status is unavailable.
            if scope and not scope.get("source_coverage_complete") and not context.get("ross_catalyst_valid"):
                context["news_available"] = False
                partial_reason = "partial_coverage_dilution_veto" if context.get("dilution_flag") else "partial_coverage_no_qualifying_catalyst"
                context["ross_catalyst_notes"] = partial_reason
                context["news_diagnostic_status"] = partial_reason
            if not scope.get("source_coverage_complete"):
                context["acquisition_health"] = "degraded"
                if context.get("acquisition_reason") == "acquisition_available":
                    context["acquisition_reason"] = "partial_or_unknown_source_coverage"
                if context.get("catalyst_evidence"):
                    context["catalyst_evidence"]["acquisition_snapshot"]["health"] = context["acquisition_health"]
                    context["catalyst_evidence"]["acquisition_snapshot"]["reason"] = context["acquisition_reason"]
            context["issuer_query_outcomes"] = outcomes
            context["issuer_query_requests_completed"] = bool(outcomes) and all(
                row.get("attempted") and row.get("status") == "available" and not row.get("processing_truncated") for row in outcomes)
        # Neither issuer diagnostics nor cached qualification may be changed by
        # consumers enriching their own rows. Isolate fresh and cached deliveries.
        _NEWS_CACHE[normalized] = {"signature": signature, "context": deepcopy(context)}
        news_by_symbol[normalized] = deepcopy(context)
        if context.get("news_present"):
            print(
                f"[NEWS] symbol={normalized} catalyst_tag={(context.get('catalyst_type') or 'generic news').upper()} "
                f"headlines={context.get('news_count') or 0}"
            )
        else:
            print(f"[NEWS] symbol={normalized} catalyst_tag=NONE headlines=0")
        print(f"[NEWS] symbol={normalized} news_changed=True")
    return news_by_symbol


def _unresolved_ross_news_symbols(symbols: Iterable[str], news_by_symbol: Dict[str, Dict[str, Any]]) -> list[str]:
    unresolved: list[str] = []
    for symbol in _dedupe_sorted_symbols(symbols):
        context = news_by_symbol.get(symbol, {})
        if not context.get("ross_catalyst_valid") or context.get("acquisition_health") == "degraded":
            unresolved.append(symbol)
    return unresolved


def _news_diagnostics_from_news_intelligence_result(
    result: NewsBatchResult,
    news_by_symbol: Dict[str, Dict[str, Any]],
) -> NewsDiagnostics:
    diagnostics = _news_intelligence_diag(result)
    refresh_diag = diagnostics.get("refresh_diagnostics") if isinstance(diagnostics.get("refresh_diagnostics"), dict) else {}
    failure_reason = _refresh_diag_value(diagnostics, "failure_reason", None)
    provider_status = result.diagnostics.provider_status or "unknown"
    all_failed = provider_status in {"provider_unavailable", "provider_request_failure"}
    news_degraded = bool(
        all_failed
        or failure_reason
        or result.diagnostics.budget_exhausted
        or (result.retrieval_policy is not None and result.retrieval_policy.metadata.get("ross_issuer_query")
            and (result.diagnostics.unavailable or any(
                context.get("source_coverage_status") == "partial" for context in news_by_symbol.values())))
        or diagnostics.get("cache_read_failed")
        or diagnostics.get("cache_write_failed")
    )
    news_gate_bypassed = all_failed or failure_reason in {"no_sources", "feedparser_missing"}
    tier_attempt_counts = dict(refresh_diag.get("tier_sources_attempted_counts", {}) or {})
    return _with_news_status_index(
        NewsDiagnostics(
            news_degraded=news_degraded,
            news_gate_bypassed=news_gate_bypassed,
            failure_reason=failure_reason,
            rss_sources=int(_refresh_diag_value(diagnostics, "rss_sources", 0) or 0),
            rss_failures=int(_refresh_diag_value(diagnostics, "rss_failures", 0) or 0),
            rss_failure_summary=dict(_refresh_diag_value(diagnostics, "rss_failure_summary", {}) or {}),
            provider_status=provider_status,
            tier_source_counts=dict(_refresh_diag_value(diagnostics, "tier_source_counts", {}) or {}),
            tier_match_counts=dict(_refresh_diag_value(diagnostics, "tier_match_counts", {}) or {}),
            extended_fallback_requested=bool(_refresh_diag_value(diagnostics, "extended_fallback_requested", False)),
            extended_fallback_symbol_count=int(_refresh_diag_value(diagnostics, "extended_fallback_symbol_count", 0) or 0),
            ticker_token_match_count=int(_refresh_diag_value(diagnostics, "ticker_token_match_count", 0) or 0),
            company_name_match_count=int(_refresh_diag_value(diagnostics, "company_name_match_count", 0) or 0),
            description_summary_match_count=int(_refresh_diag_value(diagnostics, "description_summary_match_count", 0) or 0),
            qualifying_headline_count=sum(1 for context in news_by_symbol.values() if context.get("ross_catalyst_valid")),
            non_qualifying_headline_count=sum(1 for context in news_by_symbol.values() if context.get("news_present") and not context.get("ross_catalyst_valid")),
            max_entries_per_symbol=max(1, _news_config_int("NEWS_MAX_ENTRIES_PER_SYMBOL", 5)),
            total_news_budget_seconds=float(result.diagnostics.total_budget_seconds or 0.0),
            news_elapsed_seconds=float(result.diagnostics.elapsed_seconds or 0.0),
            news_budget_exhausted=bool(result.diagnostics.budget_exhausted),
            fast_budget_seconds=float(_refresh_diag_value(diagnostics, "fast_budget_seconds", 0.0) or 0.0),
            extended_budget_seconds=float(_refresh_diag_value(diagnostics, "extended_budget_seconds", 0.0) or 0.0),
            extended_budget_reserved_seconds=float(_refresh_diag_value(diagnostics, "extended_budget_reserved_seconds", 0.0) or 0.0),
            fast_budget_exhausted=bool(_refresh_diag_value(diagnostics, "fast_budget_exhausted", False)),
            extended_budget_exhausted=bool(_refresh_diag_value(diagnostics, "extended_budget_exhausted", False)),
            fast_sources_attempted_count=int(tier_attempt_counts.get("fast", _refresh_diag_value(diagnostics, "fast_sources_attempted_count", 0)) or 0),
            extended_sources_attempted_count=int(tier_attempt_counts.get("extended", _refresh_diag_value(diagnostics, "extended_sources_attempted_count", 0)) or 0),
            sources_skipped_due_to_budget_count=int(result.diagnostics.sources_skipped_due_to_budget_count or 0),
            symbols_unresolved_at_budget_exhaustion=list(result.diagnostics.unresolved_symbols),
            news_source_mode="news_intelligence",
            cache_state=result.diagnostics.cache_state,
            cache_hits_by_symbol=dict(diagnostics.get("cache_hits_by_symbol", {}) or {}),
            cache_hit_symbols=list(diagnostics.get("cache_hit_symbols", []) or []),
            stale_cache_miss_symbols=list(diagnostics.get("stale_cache_miss_symbols", []) or []),
            cache_miss_symbols=list(diagnostics.get("cache_miss_symbols", []) or []),
            prep_reuse_symbols=list(diagnostics.get("prep_reuse_symbols", []) or []),
            prep_stale_symbols=list(diagnostics.get("prep_stale_symbols", []) or []),
            refresh_requested_count=int(diagnostics.get("refresh_requested_count", 0) or 0),
            refresh_symbols=list(diagnostics.get("refresh_symbols", []) or []),
            source_provenance_by_symbol=dict(diagnostics.get("source_provenance_by_symbol", {}) or {}),
            match_types_by_symbol=dict(diagnostics.get("match_types_by_symbol", {}) or {}),
            reliability_by_symbol=dict(diagnostics.get("reliability_by_symbol", {}) or {}),
            heat_by_symbol=dict(diagnostics.get("heat_by_symbol", {}) or {}),
            velocity_by_symbol=dict(diagnostics.get("velocity_by_symbol", {}) or {}),
            evidence_count_by_symbol=dict(diagnostics.get("evidence_count_by_symbol", {}) or {}),
            freshest_evidence_age_seconds_by_symbol=dict(diagnostics.get("freshest_evidence_age_seconds_by_symbol", {}) or {}),
            cache_read_failed=bool(diagnostics.get("cache_read_failed", False)),
            cache_write_failed=bool(diagnostics.get("cache_write_failed", False)),
            news_intelligence_diagnostics=diagnostics,
        ),
        news_by_symbol,
    )


def _merge_int_diagnostics(first: Dict[str, int], second: Dict[str, int]) -> Dict[str, int]:
    merged: Dict[str, int] = dict(first or {})
    for key, value in dict(second or {}).items():
        merged[key] = int(merged.get(key, 0) or 0) + int(value or 0)
    return merged


def _merge_news_diagnostics(
    fast_diagnostics: NewsDiagnostics,
    extended_diagnostics: NewsDiagnostics,
    news_by_symbol: Dict[str, Dict[str, Any]],
) -> NewsDiagnostics:
    merged_failure_summary = dict(fast_diagnostics.rss_failure_summary or {})
    merged_failure_summary.update(dict(extended_diagnostics.rss_failure_summary or {}))
    refresh_symbols = _dedupe_sorted_symbols(
        list(fast_diagnostics.refresh_symbols) + list(extended_diagnostics.refresh_symbols)
    )
    merged_raw = dict(extended_diagnostics.news_intelligence_diagnostics or {})
    merged_raw["fast_refresh_news_intelligence_diagnostics"] = dict(fast_diagnostics.news_intelligence_diagnostics or {})
    merged_raw["extended_refresh_news_intelligence_diagnostics"] = dict(extended_diagnostics.news_intelligence_diagnostics or {})
    return _with_news_status_index(
        replace(
            extended_diagnostics,
            news_degraded=fast_diagnostics.news_degraded or extended_diagnostics.news_degraded,
            news_gate_bypassed=fast_diagnostics.news_gate_bypassed or extended_diagnostics.news_gate_bypassed,
            failure_reason=extended_diagnostics.failure_reason or fast_diagnostics.failure_reason,
            rss_sources=int(fast_diagnostics.rss_sources or 0) + int(extended_diagnostics.rss_sources or 0),
            rss_failures=int(fast_diagnostics.rss_failures or 0) + int(extended_diagnostics.rss_failures or 0),
            rss_failure_summary=merged_failure_summary,
            tier_source_counts=_merge_int_diagnostics(fast_diagnostics.tier_source_counts, extended_diagnostics.tier_source_counts),
            tier_match_counts=_merge_int_diagnostics(fast_diagnostics.tier_match_counts, extended_diagnostics.tier_match_counts),
            extended_fallback_requested=fast_diagnostics.extended_fallback_requested or extended_diagnostics.extended_fallback_requested,
            extended_fallback_symbol_count=extended_diagnostics.extended_fallback_symbol_count,
            ticker_token_match_count=int(fast_diagnostics.ticker_token_match_count or 0) + int(extended_diagnostics.ticker_token_match_count or 0),
            company_name_match_count=int(fast_diagnostics.company_name_match_count or 0) + int(extended_diagnostics.company_name_match_count or 0),
            description_summary_match_count=int(fast_diagnostics.description_summary_match_count or 0) + int(extended_diagnostics.description_summary_match_count or 0),
            qualifying_headline_count=sum(1 for context in news_by_symbol.values() if context.get("ross_catalyst_valid")),
            non_qualifying_headline_count=sum(1 for context in news_by_symbol.values() if context.get("news_present") and not context.get("ross_catalyst_valid")),
            total_news_budget_seconds=float(fast_diagnostics.total_news_budget_seconds or _news_stage_budget_seconds()),
            news_elapsed_seconds=float(fast_diagnostics.news_elapsed_seconds or 0.0) + float(extended_diagnostics.news_elapsed_seconds or 0.0),
            news_budget_exhausted=fast_diagnostics.news_budget_exhausted or extended_diagnostics.news_budget_exhausted,
            fast_budget_seconds=fast_diagnostics.fast_budget_seconds,
            extended_budget_reserved_seconds=fast_diagnostics.extended_budget_reserved_seconds,
            fast_budget_exhausted=fast_diagnostics.fast_budget_exhausted,
            extended_budget_exhausted=extended_diagnostics.extended_budget_exhausted,
            fast_sources_attempted_count=fast_diagnostics.fast_sources_attempted_count,
            extended_sources_attempted_count=extended_diagnostics.extended_sources_attempted_count,
            sources_skipped_due_to_budget_count=int(fast_diagnostics.sources_skipped_due_to_budget_count or 0) + int(extended_diagnostics.sources_skipped_due_to_budget_count or 0),
            symbols_unresolved_at_budget_exhaustion=_dedupe_sorted_symbols(
                list(fast_diagnostics.symbols_unresolved_at_budget_exhaustion)
                + list(extended_diagnostics.symbols_unresolved_at_budget_exhaustion)
            ),
            refresh_requested_count=int(fast_diagnostics.refresh_requested_count or 0) + int(extended_diagnostics.refresh_requested_count or 0),
            refresh_symbols=refresh_symbols,
            news_intelligence_diagnostics=merged_raw,
        ),
        news_by_symbol,
    )


def _with_extended_budget_skip(
    diagnostics: NewsDiagnostics,
    unresolved_symbols: Iterable[str],
    news_by_symbol: Dict[str, Dict[str, Any]],
) -> NewsDiagnostics:
    skipped_symbols = _dedupe_sorted_symbols(unresolved_symbols)
    raw = dict(diagnostics.news_intelligence_diagnostics or {})
    raw["extended_fallback_skipped_due_to_budget"] = True
    raw["extended_fallback_skipped_symbols"] = skipped_symbols
    return _with_news_status_index(
        replace(
            diagnostics,
            extended_budget_exhausted=True,
            sources_skipped_due_to_budget_count=int(diagnostics.sources_skipped_due_to_budget_count or 0) + len(RSS_PREP_EXTENDED),
            symbols_unresolved_at_budget_exhaustion=skipped_symbols,
            news_intelligence_diagnostics=raw,
        ),
        news_by_symbol,
    )


def _fast_only_tier_budget() -> float:
    return _news_fast_tier_budget_seconds(
        _news_stage_budget_seconds(),
        extended_sources_available=True,
    )


def _extended_only_tier_budget() -> float:
    total_budget_seconds = _news_stage_budget_seconds()
    return max(0.0, total_budget_seconds - _fast_only_tier_budget())


def _enrich_news_context(symbols, provider_source, symbol_metadata_by_symbol=None, news_maintenance=None, *, cache_only=False):
    started = time.monotonic()
    checkpoint()
    contexts, diagnostic = _enrich_news_context_impl(symbols, provider_source, symbol_metadata_by_symbol, news_maintenance,
        **({"cache_only": True} if cache_only else {}))
    checkpoint()
    if RossPolicy().issuer_query_enabled:
        diagnostic.news_intelligence_diagnostics["ross_consumer_elapsed_seconds"] = time.monotonic() - started
    return contexts, diagnostic


def _enrich_news_context_impl(
    symbols: List[str],
    provider_source: str,
    symbol_metadata_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    news_maintenance=None,
    *,
    cache_only=False,
) -> tuple[Dict[str, Dict[str, Any]], NewsDiagnostics]:
    candidates = _news_candidates_for_symbols(symbols, symbol_metadata_by_symbol)
    if not candidates:
        diagnostics = NewsDiagnostics(False, False, None, 0, 0, {}, provider_status="no_symbols")
        return {}, diagnostics

    request = _ross_news_request()
    if cache_only:
        # PAPER consumes original canonical facts under the existing issuer/
        # publication/dilution policy. This grants no acquisition or publication
        # authority, including on cache miss or degraded coverage.
        policy = replace(_ross_retrieval_policy(refresh_mode="cache_only", network_allowed=False),
            allow_cache_write=False)
        result = (news_maintenance.read(candidates,request,policy) if news_maintenance is not None
            else _news_intelligence_service_for_scanner().get_news(candidates,request,policy))
        contexts = _ross_news_contexts_from_news_intelligence_result(result)
        return contexts, _news_diagnostics_from_news_intelligence_result(result,contexts)
    if news_maintenance is not None:
        policy = _ross_retrieval_policy(refresh_mode="bounded_refresh", network_allowed=True)
        news_maintenance.submit(candidates,request,policy)
        result = news_maintenance.read(candidates,request,policy)
        contexts = _ross_news_contexts_from_news_intelligence_result(result)
        return contexts, _news_diagnostics_from_news_intelligence_result(result,contexts)
    service = _news_intelligence_service_for_scanner()
    cache_result = service.get_news(
        candidates,
        request,
        _ross_retrieval_policy(refresh_mode="cache_only", network_allowed=False),
    )
    policy_started = time.monotonic()
    cache_news_by_symbol = _ross_news_contexts_from_news_intelligence_result(cache_result)
    if RossPolicy().issuer_query_enabled:
        cache_result.diagnostics.diagnostics["ross_policy_context_seconds"] = time.monotonic() - policy_started
    unresolved_symbols = _unresolved_ross_news_symbols([candidate.normalized_symbol for candidate in candidates], cache_news_by_symbol)

    compatible_hits = set(cache_result.diagnostics.diagnostics.get("acquisition_cache_hit_symbols", ()))
    cache_acquisition_current = RossPolicy().issuer_query_enabled and all(c.normalized_symbol in compatible_hits for c in candidates)
    if provider_source == "MOCK" or not unresolved_symbols or cache_acquisition_current:
        return cache_news_by_symbol, _news_diagnostics_from_news_intelligence_result(cache_result, cache_news_by_symbol)

    if RossPolicy().issuer_query_enabled:
        lifecycle = getattr(service.retrieval_provider, "_lifecycle", None)
        try:
            operational_result = service.get_news(candidates, request,
                _ross_retrieval_policy(refresh_mode="bounded_refresh", network_allowed=True))
        finally:
            cleanup = lifecycle.snapshot() if lifecycle is not None else {"cleanup_complete": None}
        policy_started = time.monotonic()
        operational_news = _ross_news_contexts_from_news_intelligence_result(operational_result)
        operational_result.diagnostics.diagnostics["ross_policy_context_seconds"] = time.monotonic() - policy_started
        diagnostic = _news_diagnostics_from_news_intelligence_result(operational_result, operational_news)
        diagnostic.news_intelligence_diagnostics["rss_cleanup"] = cleanup
        return operational_news, diagnostic

    fast_result = service.get_news(
        candidates,
        request,
        _ross_retrieval_policy(
            refresh_mode="bounded_refresh",
            network_allowed=True,
            refresh_symbols=unresolved_symbols,
            source_groups=("FAST_TRADING",),
            tier_budgets={"fast": _fast_only_tier_budget()},
        ),
    )
    fast_news_by_symbol = _ross_news_contexts_from_news_intelligence_result(fast_result)
    fast_diagnostics = _news_diagnostics_from_news_intelligence_result(fast_result, fast_news_by_symbol)
    fast_unresolved_symbols = _unresolved_ross_news_symbols([candidate.normalized_symbol for candidate in candidates], fast_news_by_symbol)
    if (
        not fast_unresolved_symbols
        or fast_diagnostics.provider_status in {"provider_unavailable", "provider_request_failure"}
    ):
        return fast_news_by_symbol, fast_diagnostics
    elapsed_after_fast = max(0.0, float(fast_diagnostics.news_elapsed_seconds or 0.0))
    extended_budget_remaining = min(
        _extended_only_tier_budget(),
        max(0.0, _news_stage_budget_seconds() - elapsed_after_fast),
    )
    if fast_diagnostics.news_budget_exhausted or extended_budget_remaining <= 0.0:
        return fast_news_by_symbol, _with_extended_budget_skip(fast_diagnostics, fast_unresolved_symbols, fast_news_by_symbol)

    extended_result = service.get_news(
        candidates,
        request,
        _ross_retrieval_policy(
            refresh_mode="bounded_refresh",
            network_allowed=True,
            refresh_symbols=fast_unresolved_symbols,
            source_groups=("PREP_EXTENDED",),
            tier_budgets={"extended": extended_budget_remaining},
            total_budget_seconds=extended_budget_remaining,
        ),
    )
    news_by_symbol = _ross_news_contexts_from_news_intelligence_result(extended_result)
    extended_diagnostics = _news_diagnostics_from_news_intelligence_result(extended_result, news_by_symbol)
    return news_by_symbol, _merge_news_diagnostics(fast_diagnostics, extended_diagnostics, news_by_symbol)

def _rank_candidates(contexts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    strategy = _STRATEGY_REGISTRY.get("ross_momentum")
    if strategy is None or not hasattr(strategy, "rank_candidates"):
        print("[SCANNER][RANKING_SOURCE] source=PASS_THROUGH strategy=UNAVAILABLE")
        return list(contexts)
    print("[SCANNER][RANKING_SOURCE] source=STRATEGY strategy=ross_momentum")
    return list(strategy.rank_candidates(list(contexts)))


def _build_fast_rows(
    contexts: List[Dict[str, Any]],
    news_by_symbol: Dict[str, Dict[str, Any]],
) -> List[FastViewRow]:
    rows: List[FastViewRow] = []
    for rank, context in enumerate(contexts, start=1):
        symbol = context["symbol"]
        news_context = news_by_symbol.get(symbol, {})
        rows.append(
            FastViewRow(
                symbol=symbol,
                session=context.get("session", ""),
                last_price=context.get("last_price"),
                pct_change=context.get("pct_change"),
                volume=context.get("volume"),
                dollar_volume=context.get("dollar_volume"),
                bid=context.get("bid"),
                ask=context.get("ask"),
                spread=context.get("spread"),
                spread_pct=context.get("spread_pct"),
                rvol=context.get("rvol"),
                float_shares=context.get("float_shares"),
                scanner_rank=rank,
                scanner_score=context.get("scanner_score"),
                drop_reason=None,
                data_quality_flags=context.get("data_quality_flags", []),
                news_present=bool(news_context.get("news_present")),
                catalyst_type=news_context.get("catalyst_type"),
                dilution_flag=bool(news_context.get("dilution_flag")),
                news_age_minutes=news_context.get("news_age_minutes"),
                velocity_5m=news_context.get("velocity_5m"),
                velocity_10m=news_context.get("velocity_10m"),
                velocity_30m=news_context.get("velocity_30m"),
                attention_tier=news_context.get("attention_tier"),
                gam_ea_eligible=news_context.get("gam_ea_eligible"),
            )
        )
    return rows


def _build_deep_rows(
    contexts: List[Dict[str, Any]],
    news_by_symbol: Dict[str, Dict[str, Any]],
) -> List[DeepViewRow]:
    rows: List[DeepViewRow] = []
    for rank, context in enumerate(contexts, start=1):
        symbol = context["symbol"]
        news_context = news_by_symbol.get(symbol, {})
        catalyst = news_context.get("catalyst_type") or "Unknown catalyst"
        age = news_context.get("news_age_minutes")
        if age is not None:
            catalyst_rationale = f"{catalyst} news within {age}m"
        else:
            catalyst_rationale = f"{catalyst} news (age unknown)"
        focus_reason = (
            "Ranked high by pct_change, rvol, and dollar_volume "
            f"(score={context.get('scanner_score')})"
        )
        rows.append(
            DeepViewRow(
                symbol=symbol,
                focus_rank=rank,
                links=news_context.get("top_links", []),
                catalyst_rationale=catalyst_rationale,
                focus_reason=focus_reason,
            )
        )
    return rows


def _format_value(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return "NA"
    return f"{value:.{digits}f}"


def _format_int(value: Optional[int]) -> str:
    if value is None:
        return "NA"
    return str(value)


def _format_float_millions(value: Optional[float]) -> str:
    if value is None:
        return "NA"
    return f"{value:.2f}M"


def _classify_pct_change_for_rationale(
    pct_change: Optional[float],
    session: str,
    thresholds: GateThresholds,
    *,
    focus_stage: bool,
) -> tuple[str, float]:
    threshold = thresholds.focus_pct_change_min if focus_stage else thresholds.min_pct_change
    if pct_change is None:
        return "MISSING", threshold
    value = float(pct_change)
    if thresholds.max_pct_change is not None and value > thresholds.max_pct_change:
        return "ABOVE_MAX", threshold
    if value < threshold:
        return "BELOW_FOCUS" if focus_stage else "BELOW_DISCOVERY", threshold
    if value >= thresholds.live_quality_pct_change_min:
        return "LIVE_QUALITY", threshold
    normalized = normalize_session_label(session)
    if normalized in {"PRE", "OVN", "AH"}:
        return "SESSION_ADAPTATION", threshold
    return "DISCOVERY", threshold


def _classify_rvol_for_rationale(
    rvol: Optional[float],
    thresholds: GateThresholds,
    *,
    focus_stage: bool,
) -> tuple[str, float]:
    threshold = thresholds.focus_rvol_min if focus_stage else thresholds.watchlist_rvol_min
    if rvol is None:
        return "MISSING", threshold
    value = float(rvol)
    if value < threshold:
        return "BELOW_THRESHOLD", threshold
    if value >= 5.0:
        return "LIVE_QUALITY", threshold
    return "SESSION_FOCUS_ACCEPTABLE" if focus_stage else "WATCHLIST_ACCEPTABLE", threshold


def _candidate_selection_rationale(
    candidate: CandidateMetrics,
    thresholds: GateThresholds,
    *,
    focus_stage: bool,
) -> dict[str, object]:
    session = normalize_session_label(candidate.session_label or "")
    price_decision = PricePolicy(
        minimum=float(thresholds.min_price),
        maximum=float(thresholds.max_price),
        live_quality_min=float(thresholds.live_quality_min_price),
        preferred_min=float(thresholds.preferred_price_min),
        preferred_max=float(thresholds.preferred_price_max),
    ).assess(candidate.last_price)
    pct_value = (
        candidate.pct_change_resolved
        if candidate.pct_change_resolved is not None
        else candidate.pct_change
    )
    pct_quality, pct_threshold = _classify_pct_change_for_rationale(
        pct_value,
        session,
        thresholds,
        focus_stage=focus_stage,
    )
    if focus_stage and thresholds.ross_daily_volume:
        rvol_value = candidate.rvol_20d
        rvol_source = "rvol_20d"
    else:
        rvol_value = (
            candidate.rvol_phase
            if focus_stage and candidate.rvol_phase is not None
            else candidate.rvol_discovery
            if candidate.rvol_discovery is not None
            else candidate.rvol
        )
        rvol_source = "phase_or_discovery"
    rvol_quality, rvol_threshold = _classify_rvol_for_rationale(
        rvol_value,
        thresholds,
        focus_stage=focus_stage,
    )
    float_decision = FloatPolicy(
        max_millions=float(thresholds.max_float) / 1_000_000.0,
        data_sources=(),
        cache_policy="scanner_runtime_thresholds",
    ).assess(candidate.float_shares)
    gates = candidate.gate_checks or {}
    failed_gates = [name for name, passed in gates.items() if not passed]
    hard_reject = bool(candidate.drop_reasons or failed_gates)
    degraded = bool(
        candidate.degraded_reference
        or candidate.degraded_pct_change
        or candidate.degraded_rvol
        or candidate.degraded_adv20
        or candidate.degraded_focus_eligibility
        or pct_quality in {"DISCOVERY", "SESSION_ADAPTATION"}
        or rvol_quality in {"WATCHLIST_ACCEPTABLE", "SESSION_FOCUS_ACCEPTABLE"}
        or not price_decision.live_quality
        or not float_decision.live_quality
    )
    final_decision = "REJECT" if hard_reject else "DEGRADED" if degraded else "ACCEPT"
    spread_ok = gates.get("focus_spread", True)
    liquidity_ok = gates.get("focus_dollar_volume", True)
    return {
        "stage": "FOCUS" if focus_stage else "WATCHLIST",
        "session": session,
        "price": price_decision.quality.value,
        "price_reason": price_decision.reason,
        "pct_change": pct_quality,
        "pct_change_value": pct_value,
        "pct_change_threshold": pct_threshold,
        "pct_change_source": candidate.pct_source or candidate.reference_source or "UNKNOWN",
        "rvol": rvol_quality,
        "rvol_value": rvol_value,
        "rvol_source": rvol_source,
        "rvol_reason": candidate.rvol_20d_reason if focus_stage and thresholds.ross_daily_volume else None,
        "rvol_threshold": rvol_threshold,
        "rvol_session_tier": session,
        "float": float_decision.quality.value,
        "float_reason": float_decision.reason,
        "catalyst": "PRESENT" if candidate.catalyst_present else "UNKNOWN",
        "spread_liquidity": "OK" if spread_ok and liquidity_ok else "FAIL",
        "final_decision": final_decision,
        "failed_gates": failed_gates,
        "drop_reasons": list(candidate.drop_reasons or []),
    }


def _format_rationale_for_log(rationale: dict[str, object] | None) -> str:
    return json.dumps(rationale or {}, sort_keys=True, separators=(",", ":"), default=str)


def _candidate_from_context(
    context: Dict[str, Any],
    news_context: Dict[str, Any],
    thresholds: GateThresholds,
    *,
    drop_reason: Optional[str],
    timestamp_utc: str,
    catalyst_present_override: Optional[bool] = None,
    session_label_override: Optional[str] = None,
) -> CandidateMetrics:
    float_shares = context.get("float_shares")
    float_millions = (
        round(float_shares / 1_000_000.0, 2) if float_shares is not None else None
    )
    session_value = session_label_override if session_label_override is not None else context.get("session")
    session = (session_value or "").upper()
    volume = context.get("volume")
    discovery = context.get("readonly_rvol")
    premarket_volume = volume if session in {"PRE", "OVN"} else None
    if discovery is not None and discovery["phase"] != "PRE":
        premarket_volume = None
    catalyst_present = bool(news_context.get("ross_catalyst_valid"))
    if catalyst_present_override is not None:
        catalyst_present = catalyst_present_override
    catalyst_type = news_context.get("catalyst_type")
    news_age = news_context.get("news_age_minutes")
    news_count = int(news_context.get("news_count") or (1 if news_context.get("news_present") else 0))
    fresh_news_count = int(news_context.get("fresh_news_count") or (1 if news_age is not None and news_age <= 6 * 60 else 0))
    stale_news_count = int(news_context.get("stale_news_count") or max(news_count - fresh_news_count, 0))
    top_news_title = news_context.get("top_news_title")
    top_news_age_hours = news_context.get("top_news_age_hours")
    top_news_catalyst_tag = news_context.get("top_news_catalyst_tag") or catalyst_type
    news_source_mode = news_context.get("news_source_mode")
    news_asof = news_context.get("news_asof")
    catalyst_summary = None
    if catalyst_present and catalyst_type:
        catalyst_summary = (
            f"{catalyst_type} age={news_age}m"
            if news_age is not None
            else f"{catalyst_type} age=NA"
        )
    gate_checks = _gate_checks(
        context,
        thresholds,
        catalyst_present=catalyst_present,
    )
    data_quality_flags = list(context.get("data_quality_flags", []) or [])
    quote_contract = context.get("quote_contract") or _compute_quote_validity_contract(context)
    context["quote_contract"] = quote_contract
    _emit_scanner_reference_trace("watchlist_print_payload", context)
    candidate = CandidateMetrics(
        symbol=context.get("symbol"),
        con_id=context.get("con_id"),
        exchange=context.get("exchange"),
        session_label=session_value,
        session_phase=context.get("session_phase"),
        last_price=context.get("last_price"),
        prev_close=context.get("prev_close"),
        ref_close_rth=context.get("ref_close_rth"),
        reference_price=context.get("reference_price"),
        reference_label=context.get("reference_label"),
        reference_source=context.get("reference_source"),
        reference_quality_tier=context.get("reference_quality_tier"),
        reference_resolved=context.get("reference_resolved"),
        gap_pct=context.get("pct_change"),
        pct_change=context.get("pct_change"),
        pct_change_resolved=context.get("pct_change_resolved", context.get("pct_change")),
        pct_change_qualification_usable=context.get("pct_change_qualification_usable"),
        pct_change_execution_usable=context.get("pct_change_execution_usable"),
        pct_change_source_quality=context.get("pct_change_source_quality"),
        pct_change_degraded=context.get("pct_change_degraded"),
        pct_change_synthetic=context.get("pct_change_synthetic"),
        pct_change_failure_reason=context.get("pct_change_failure_reason"),
        gap_pct_resolved=context.get("gap_pct_resolved", context.get("open_relative_pct_change")),
        gap_source=context.get("gap_source"),
        context_status=context.get("context_status"),
        execution_ready=context.get("execution_ready"),
        prep_only=context.get("prep_only"),
        live_rvol_deferred=bool(context.get("live_rvol_deferred", False)),
        prep_seeded=bool(context.get("prep_seeded", False)),
        live_confirmation_pending=bool(context.get("live_confirmation_pending", False)),
        watchlist_source=context.get("watchlist_source"),
        promotion_reason=context.get("promotion_reason"),
        ibkr_change_pct=context.get("ibkr_change_pct"),
        pct_source=context.get("pct_source"),
        open_relative_pct_change=context.get("open_relative_pct_change"),
        hod_pct=context.get("hod_pct"),
        rvol=context.get("rvol"),
        readonly_rvol=discovery,
        rvol_discovery=context.get("rvol_discovery"),
        rvol_phase=context.get("rvol_phase"),
        rvol_20d=context.get("rvol_20d"),
        rvol_20d_reason=context.get("rvol_20d_reason"),
        phase_volume_ratio=context.get("phase_volume_ratio"),
        relative_volume=context.get("relative_volume"),
        avg_volume_20d=context.get("avg_volume_20d"),
        adv20_resolved=context.get("adv20_resolved"),
        degraded_adv20=context.get("degraded_adv20"),
        adv20_source=context.get("adv20_source"),
        rvol_status=context.get("rvol_status"),
        rvol_failure_reason=context.get("rvol_failure_reason"),
        rvol_degraded=context.get("degraded_rvol"),
        rvol_qualification_usable=context.get("rvol_status") == "RESOLVED" or bool(context.get("degraded_rvol_gate_bypass")),
        rvol_execution_usable=discovery is None and context.get("rvol_status") == "RESOLVED" and bool(context.get("execution_eligible")),
        degraded_rvol_gate_bypass=context.get("degraded_rvol_gate_bypass"),
        float_shares=float_shares,
        float_source=context.get("float_source"),
        float_asof=context.get("float_asof"),
        float_cache_hit=context.get("float_cache_hit"),
        float_millions=float_millions,
        volume=volume,
        volume_evidence=(
            {**context["volume_evidence"], "adv20_volume_basis": context.get("adv20_volume_basis")}
            if isinstance(context.get("volume_evidence"), dict) else None
        ),
        premarket_volume=premarket_volume,
        dollar_volume=context.get("dollar_volume"),
        bid=context.get("bid"),
        ask=context.get("ask"),
        spread=context.get("spread"),
        spread_pct=context.get("spread_pct"),
        halted=context.get("halted"),
        ssr=context.get("ssr"),
        catalyst_present=catalyst_present,
        catalyst_summary=catalyst_summary,
        news_count=news_count,
        fresh_news_count=fresh_news_count,
        stale_news_count=stale_news_count,
        top_news_title=top_news_title,
        top_news_age_hours=top_news_age_hours,
        top_news_catalyst_tag=top_news_catalyst_tag,
        news_source_mode=news_source_mode,
        news_asof=news_asof,
        catalyst_evidence=news_context.get("catalyst_evidence"),
        catalyst_qualification_reason=news_context.get("qualification_reason"),
        news_acquisition_health=news_context.get("acquisition_health"),
        news_acquisition_reason=news_context.get("acquisition_reason"),
        data_quality_ok=not data_quality_flags,
        quote_integrity_state=context.get("quote_integrity_state") or quote_contract.get("integrity_state"),
        quote_usability_state=context.get("quote_usability_state"),
        degraded_data_profile=context.get("degraded_data_profile"),
        degraded_reference=context.get("degraded_reference"),
        degraded_pct_change=context.get("degraded_pct_change"),
        degraded_rvol=context.get("degraded_rvol"),
        reference_synthetic=context.get("reference_synthetic"),
        degraded_focus_eligibility=context.get("degraded_focus_eligibility"),
        degraded_execution_eligibility=context.get("degraded_execution_eligibility"),
        watchlist_eligible=context.get("watchlist_eligible"),
        focus_eligible=context.get("focus_eligible"),
        execution_eligible=context.get("execution_eligible"),
        eligibility_reason_codes=list(context.get("eligibility_reason_codes", []) or []),
        data_integrity_flags=quote_contract.get("integrity_flags", []),
        data_quality_flags=data_quality_flags,
        drop_reasons=[drop_reason] if drop_reason else [],
        rank_score=context.get("scanner_score"),
        rank_components=context.get("scanner_score_components"),
        timestamp_utc=timestamp_utc,
        quote_evidence=quote_evidence(context.get("quote_timestamp_utc"), context.get("quote_timestamp_source"), data_quality_flags),
        gate_checks=gate_checks,
    )
    return replace(
        candidate,
        selection_rationale=_candidate_selection_rationale(
            candidate,
            thresholds,
            focus_stage=False,
        ),
    )


def _scanner_candidate_from_context(
    context: Dict[str, Any],
    *,
    drop_reason: Optional[str],
) -> ScannerCandidate:
    float_shares = context.get("float_shares")
    float_millions = (
        round(float_shares / 1_000_000.0, 2) if float_shares is not None else None
    )
    data_quality_flags = list(context.get("data_quality_flags", []) or [])
    quote_contract = context.get("quote_contract") or _compute_quote_validity_contract(context)
    context["quote_contract"] = quote_contract
    if drop_reason:
        data_quality_flags.append(drop_reason)
    return ScannerCandidate(
        symbol=context.get("symbol"),
        price=context.get("last_price"),
        gap_percent=context.get("pct_change"),
        rvol=context.get("rvol"),
        float_millions=float_millions,
        rationale="scanner_runner candidate",
        session=context.get("session"),
        bid=context.get("bid"),
        ask=context.get("ask"),
        spread=context.get("spread"),
        volume=context.get("volume"),
        data_quality_flags=data_quality_flags,
    )


def _format_watchlist_line(candidate: CandidateMetrics) -> str:
    dq = "OK" if candidate.data_quality_ok else "BAD"
    catalyst = "YES" if candidate.catalyst_present else "NO"
    summary = candidate.catalyst_summary or "NA"
    if len(summary) > 80:
        summary = summary[:77] + "..."
    session_label = normalize_session_label(candidate.session_label or "")
    reference_price = (
        candidate.reference_price
        if candidate.reference_price is not None
        else candidate.ref_close_rth
        if candidate.ref_close_rth is not None
        else candidate.prev_close
    )
    reference_label = candidate.reference_label or "REF"
    return (
        f"{candidate.symbol} session={session_label} price=${_format_value(candidate.last_price)} "
        f"gap={_format_value(getattr(candidate, 'gap_pct_resolved', candidate.gap_pct))}% "
        f"{reference_label}={_format_value(reference_price)} "
        f"ibkr_pct={_format_value(candidate.ibkr_change_pct)}% "
        f"pct_change_resolved={_format_value(getattr(candidate, 'pct_change_resolved', candidate.pct_change))}% "
        f"pct_source={candidate.pct_source or 'NA'} "
        f"gap_pct_resolved={_format_value(getattr(candidate, 'gap_pct_resolved', candidate.gap_pct))}% "
        f"gap_source={getattr(candidate, 'gap_source', 'NA')} "
        f"reference_label={candidate.reference_label or 'NA'} "
        f"context_status={getattr(candidate, 'context_status', 'NA')} "
        f"rvol={_format_value(candidate.rvol)} rvol_discovery={_format_value(getattr(candidate, 'rvol_discovery', candidate.rvol))} "
        f"rvol_phase={_format_value(getattr(candidate, 'rvol_phase', candidate.rvol))} "
        f"phase_volume_ratio={_format_value(getattr(candidate, 'phase_volume_ratio', None), 4)} "
        f"float={_format_float_millions(candidate.float_millions)} "
        f"vol={_format_int(candidate.volume)} pm={_format_int(candidate.premarket_volume)} "
        f"spread={_format_value(candidate.spread_pct, 4)}% news_flag={catalyst} "
        f"news_count={getattr(candidate, 'news_count', 0)} news_fresh_count={getattr(candidate, 'fresh_news_count', 0)} "
        f"float_source={candidate.float_source or 'NA'} float_asof={candidate.float_asof or 'NA'} "
        f"execution_ready={getattr(candidate, 'execution_ready', False)} prep_only={getattr(candidate, 'prep_only', False)} "
        f"live_rvol_deferred={getattr(candidate, 'live_rvol_deferred', False)} "
        f"prep_seeded={getattr(candidate, 'prep_seeded', False)} "
        f"live_confirmation_pending={getattr(candidate, 'live_confirmation_pending', False)} "
        f"promotion_reason={getattr(candidate, 'promotion_reason', 'NA') or 'NA'} "
        f"watchlist_source={getattr(candidate, 'watchlist_source', 'LIVE_SCAN')} "
        f"source_of_candidate={'PREP_SEED' if getattr(candidate, 'prep_seeded', False) else 'LIVE_RTH'} "
        f"adv20={_format_int(getattr(candidate, 'avg_volume_20d', None))} "
        f"adv20_source={getattr(candidate, 'adv20_source', 'NA')} "
        f"adv20_resolved={getattr(candidate, 'adv20_resolved', False)} "
        f"rvol_status={getattr(candidate, 'rvol_status', 'NA')} "
        f"reference_source={getattr(candidate, 'reference_source', 'NA')} "
        f"reference_quality={getattr(candidate, 'reference_quality_tier', 'NA')} "
        f"reference_resolved={getattr(candidate, 'reference_resolved', 'NA')} "
        f"summary={summary} "
        f"halted={candidate.halted if candidate.halted is not None else 'NA'} "
        f"ssr={candidate.ssr if candidate.ssr is not None else 'NA'} dq={dq} "
        f"score={_format_value(candidate.rank_score)}"
    )


def _format_focus_line(candidate: CandidateMetrics) -> str:
    gates = candidate.gate_checks or {}
    gate_summary = " ".join(
        f"{name}={'OK' if passed else 'FAIL'}" for name, passed in gates.items()
    )
    components = candidate.rank_components or {}
    comp_summary = ",".join(f"{key}={value:.1f}" for key, value in components.items())
    return (
        f"{_format_watchlist_line(candidate)} "
        f"components={comp_summary or 'NA'} gates={gate_summary or 'NA'} "
        f"why={candidate.catalyst_summary or 'NA'}"
    )


def _print_watchlist_and_focus(
    watchlist: list[CandidateMetrics],
    focus: list[CandidateMetrics],
    *,
    session_label: str,
) -> None:
    session_display = normalize_session_label(session_label)
    print(f"[SCANNER][WATCHLIST] session={session_display} count={len(watchlist)}")
    for candidate in watchlist:
        print(_format_watchlist_line(candidate))
    print(f"[SCANNER][FOCUS] session={session_display} count={len(focus)}")
    for candidate in focus:
        print(_format_focus_line(candidate))


def _score_context(context: Dict[str, Any]) -> tuple[float, dict[str, float]]:
    pct = _safe_float(context.get("pct_change"), 0.0) or 0.0
    rvol = _safe_float(context.get("rvol"), 0.0) or 0.0
    dvol = _safe_float(context.get("dollar_volume"), 0.0) or 0.0
    pct_n = min(max(pct / 20.0, 0.0), 2.0)
    rvol_n = min(max(rvol / 5.0, 0.0), 2.0)
    dvol_n = min(max(dvol / 1_000_000.0, 0.0), 2.0)
    float_class = str(context.get("float_class") or "").upper()
    priority_boost = 0.0
    if priority_boost:
        print(f"[ROSS][PRIORITY][DISPLAY_ONLY] symbol={context.get('symbol')} float_class={float_class} boost={int(priority_boost)} decision_weight=disabled")
    priority_boost = 0.0
    components = {
        "pct_change": round(0.45 * pct_n * 100.0, 2),
        "rvol": round(0.35 * rvol_n * 100.0, 2),
        "dollar_volume": round(0.20 * dvol_n * 100.0, 2),
        "float_priority_boost": round(priority_boost, 2),
    }
    score = (components["pct_change"] + components["rvol"] + components["dollar_volume"]) / 100.0
    score += priority_boost
    penalty = 0.0
    if str(context.get("rvol_status") or "").upper() == "UNKNOWN":
        penalty += 15.0
        components["unknown_rvol_penalty"] = -15.0
    ref_penalty = _reference_quality_penalty(context)
    if ref_penalty:
        penalty += ref_penalty
        components["reference_quality_penalty"] = -ref_penalty
    if bool(context.get("degraded_pct_change")) and bool(context.get("degraded_rvol")):
        penalty += 12.0
        components["multi_factor_degraded_penalty"] = -12.0
    if str(context.get("degraded_data_profile") or "").upper() == "UNQUALIFIED_CONTINUITY_ONLY":
        penalty += 30.0
        components["continuity_only_penalty"] = -30.0
    final_score = max(0.0, round(min(score, 1.0) * 100.0 - penalty, 2))
    return final_score, components


def _supplied_issuer_context(scan_detail):
    """Pure handoff of supplied identity; never obtain a replacement reference."""
    return {
        **{key: scan_detail[key] for key in (
            "aliases", "alias", "company_aliases", "issuer_aliases", "isin", "figi", "cik", "lei",
        ) if key in scan_detail},
        "company_name": scan_detail.get("company_name") or scan_detail.get("companyName"),
        "issuer_name": scan_detail.get("issuer_name") or scan_detail.get("issuerName"),
        "security_name": scan_detail.get("security_name") or scan_detail.get("securityName"),
        "long_name": scan_detail.get("long_name") or scan_detail.get("longName"),
        "short_name": scan_detail.get("short_name") or scan_detail.get("shortName"),
        "contract_description": scan_detail.get("contract_description") or scan_detail.get("contractDescription"),
        "description": scan_detail.get("description"),
    }


def _rvol_baseline_trace(symbol, context):
    """Report the selected model separately from elapsed-session telemetry."""
    return (
        "[RVOL][BASELINE] "
        f"symbol={symbol} avg_volume_20d={context.get('avg_volume_20d')} "
        f"expected_phase_volume={context.get('expected_phase_volume')} "
        f"source={context.get('scanner_rvol_source') or 'UNKNOWN'} "
        f"found={context.get('avg_volume_20d') is not None} "
        f"expected_source={context.get('expected_volume_source') or 'UNKNOWN'} "
        f"scanner_rvol={context.get('scanner_rvol')} "
        f"telemetry_method={context.get('rvol_method') or 'UNKNOWN'} "
        f"telemetry_rvol={context.get('time_normalized_rvol')} "
        f"telemetry_baseline={context.get('rvol_baseline') or 'UNKNOWN'}"
    )


@history_enrichment
def _build_symbol_context(
    provider: ScannerDataProvider,
    symbol: str,
    session_label: str,
    session_contract: Optional[Dict[str, Any]] = None,
    float_cache: Optional[Dict[str, Dict[str, Any]]] = None,
    *,
    universe_rank: Optional[int] = None,
    include_pct_change: bool = True,
    quote_override=None,
) -> Optional[Dict[str, Any]]:
    is_session_contract = isinstance(session_contract, dict) and (
        "canonical_session" in session_contract
        or "detected_session" in session_contract
        or "session_decision_source" in session_contract
    )
    if float_cache is None and isinstance(session_contract, dict) and not is_session_contract:
        float_cache = session_contract
        session_contract = None

    if session_contract is None:
        session_contract = build_canonical_session_contract(
            detected_session=session_label,
            session_decision_source="BACKWARD_COMPATIBILITY",
        )

    if float_cache is None:
        float_cache = {}
    calendar_session = resolve_calendar_session(datetime.now(timezone.utc))
    try:
        quote = quote_override if quote_override is not None else provider.get_quote(symbol)
    except Exception as exc:
        if _is_unsubscribed_market_data_error(exc):
            return {
                "symbol": symbol,
                "session": session_label,
                "data_quality_flags": ["UNSUBSCRIBED_MARKET_DATA"],
                "snapshot_error": "UNSUBSCRIBED_MARKET_DATA",
            }
        return None

    data_quality_flags = list(getattr(quote, "data_quality_flags", []) or [])
    if any("10197" in str(flag) for flag in data_quality_flags):
        if "MD_CONFLICT_10197" not in data_quality_flags:
            data_quality_flags.append("MD_CONFLICT_10197")
        return {
            "symbol": symbol,
            "session": session_label,
            "data_quality_flags": list(dict.fromkeys(data_quality_flags)),
            "snapshot_error": "MD_CONFLICT",
            **_quote_market_data_provenance(quote),
        }
    last_price = _resolve_price(quote)
    spread, spread_pct = _spread_values(quote)
    snapshot_timeout = any(flag in data_quality_flags for flag in ("MD_TIMEOUT", "SNAPSHOT_TIMEOUT"))
    if snapshot_timeout:
        details = _provider_symbol_scan_details(provider)
        detail = details.get(symbol, {}) if isinstance(details, dict) else {}
        # The caller already drops timeouts unconditionally. Do not acquire
        # another quote via intraday/reference enrichment or spend history work
        # on a candidate that cannot pass that existing gate. Failed snapshots
        # remain uncached, so a later cycle can obtain genuinely new evidence.
        context = {
            "symbol": symbol, "session": session_label,
            "con_id": detail.get("conId"), "con_id_is_synthetic": False,
            "exchange": detail.get("exchange") or detail.get("primaryExchange"),
            "primary_exchange": detail.get("primaryExchange"),
            "trading_class": detail.get("tradingClass"),
            "local_symbol": detail.get("localSymbol") or symbol,
            "currency": detail.get("currency") or "USD",
            "instrument_type": detail.get("secType") or "STK",
            **_supplied_issuer_context(detail),
            "last_price": last_price, "bid": getattr(quote, "bid", None),
            "ask": getattr(quote, "ask", None), "close": getattr(quote, "close", None),
            "volume": getattr(quote, "volume", None),
            "data_quality_flags": data_quality_flags, "snapshot_timeout": True,
            "enrichment_skipped_reason": "SNAPSHOT_TIMEOUT",
            "universe_rank": universe_rank,
            **_quote_market_data_provenance(quote),
        }
        attach_session_contract(context, session_contract)
        print(f"[SCANNER][ENRICHMENT_SKIPPED] symbol={symbol} reason=SNAPSHOT_TIMEOUT")
        return context
    if get_config("DEBUG_MARKET_DATA"):
        print(
            "[SCANNER][MD][DEBUG] ticks "
            f"symbol={symbol} bid={quote.bid} ask={quote.ask} last={quote.last} "
            f"close={quote.close} volume={quote.volume} vwap={quote.vwap}"
        )

    scan_details = _provider_symbol_scan_details(provider)
    scan_detail = scan_details.get(symbol, {}) if isinstance(scan_details, dict) else {}
    if _should_trace_scanner_symbol(symbol):
        print(
            "[SCANNER][TRACE] "
            f"stage=scanner_row_intake symbol={symbol} conId={scan_detail.get('conId')} "
            f"exchange={scan_detail.get('exchange')} primaryExchange={scan_detail.get('primaryExchange')} "
            f"tradingClass={scan_detail.get('tradingClass')} localSymbol={scan_detail.get('localSymbol')}"
        )
    intraday = None
    try:
        # Avoid a second quote lookup (and possibly a second request) when
        # constructing volume metrics for the already selected snapshot.
        if callable(getattr(type(provider), "intraday_stats_from_quote", None)):
            if getattr(quote, "symbol", None) != symbol:
                return None
            intraday = provider.intraday_stats_from_quote(symbol, quote)
        else:
            intraday = provider.get_intraday_stats(symbol)
    except Exception:
        intraday = None

    volume_evidence = getattr(quote, "volume_evidence", None)
    if volume_evidence is not None:
        # Quote, unit and request identity are one observation. A second snapshot
        # from intraday stats cannot replace its volume.
        volume = verified_volume_shares(volume_evidence)
        if volume is None:
            data_quality_flags.append("VOLUME_UNIT_UNVERIFIED")
            if get_run_mode() == RunMode.READ_ONLY:
                raw_units = volume_evidence.get("raw_value") if isinstance(volume_evidence, Mapping) else None
                if _valid_raw_volume(raw_units):
                    # Retain the preexisting diagnostic ranking/progression as
                    # an uncalibrated metric. No execution eligibility follows.
                    volume = float(raw_units)
                    data_quality_flags.append(READ_ONLY_VOLUME_DIAGNOSTIC)
    else:
        quote_volume = _safe_float(getattr(quote, "volume", None), None)
        volume = intraday.current_intraday_volume if intraday and intraday.current_intraday_volume is not None else quote_volume
    avg_volume_20d = intraday.average_daily_volume_20d if intraday else None
    avg_volume_window_days = intraday.average_daily_volume_window_days if intraday else None
    intraday_history_end_received = getattr(intraday, "historical_end_received", None)
    if getattr(provider, "source_name", "") == "IBKR" and intraday_history_end_received is not True:
        avg_volume_20d, avg_volume_window_days = None, None
    day_high = _safe_float(getattr(intraday, "day_high", None), None) if intraday else None
    persisted_rvol = _safe_float(getattr(quote, "persisted_rvol", None), None)
    if intraday is None:
        data_quality_flags.append("VOLUME_UNKNOWN")
    if volume is None:
        data_quality_flags.append("MISSING_VOLUME")

    session_open = _safe_float(getattr(quote, "open", None), None)
    session_close = _safe_float(getattr(quote, "close", None), None)
    ibkr_change_pct = _safe_float(getattr(quote, "change_percent", None), None)
    reference_snapshot = _resolve_reference_snapshot(
        provider=provider,
        symbol=symbol,
        session_label=session_label,
        scan_detail=scan_detail,
        last_price=last_price,
        current_volume=volume,
        intraday_avg_volume_20d=avg_volume_20d,
        intraday_history_end_received=intraday_history_end_received,
        intraday_average_daily_volume_window_days=avg_volume_window_days,
        rth_open_price=session_open,
        rth_close_price=session_close,
        ibkr_change_pct=ibkr_change_pct,
        persisted_pct_change=_safe_float(getattr(quote, "persisted_pct_change", None), None),
    )
    saved_pct = _safe_float(getattr(quote, "persisted_pct_change", None), None)
    # OVN is its own observed session: compare its current last with the last
    # completed RTH close.  Only truly closed calendar preparation may replace
    # that observation with a completed close-to-close metric.
    if (
        reference_snapshot.get("completed_date")
        and str(session_label).upper() in {"CLOSED", "WEEKEND", "HOLIDAY"}
    ):
        saved_pct = reference_snapshot.get("completed_pct")
        persisted_rvol = reference_snapshot.get("completed_rvol")
    prev_close = session_close if session_close is not None else reference_snapshot.get("prev_close")
    avg_volume_20d = avg_volume_20d if avg_volume_20d is not None else reference_snapshot.get("average_daily_volume_20d")
    avg_volume_window_days = avg_volume_window_days if avg_volume_window_days is not None else reference_snapshot.get("average_daily_volume_window_days")

    history_attempted = bool(reference_snapshot.get("history_attempted"))
    if include_pct_change and prev_close is None and not history_attempted and not _allow_history_enrichment(provider):
        data_quality_flags.append("HISTORY_DISABLED")
    if include_pct_change and prev_close is None:
        data_quality_flags.append("HISTORY_UNKNOWN")

    float_entry = float_cache.get(symbol) or {}
    float_shares = float_entry.get("float_value") if isinstance(float_entry, dict) else None

    metrics_context = build_market_metrics_context(
        symbol=symbol,
        session_label=session_label,
        last_price=last_price,
        bid=_safe_float(getattr(quote, "bid", None), None),
        ask=_safe_float(getattr(quote, "ask", None), None),
        spread_abs=spread,
        spread_pct=spread_pct,
        current_volume=volume,
        avg_volume_20d=avg_volume_20d,
        last_rth_close=prev_close,
        rth_open_price=session_open,
        rth_close_price=session_close,
        ibkr_change_pct=ibkr_change_pct,
        persisted_pct_change=saved_pct,
        persisted_rvol=persisted_rvol,
        float_shares=_safe_float(float_shares, None),
        reference_source=str(reference_snapshot.get("reference_source") or "UNRESOLVED"),
    )
    if metrics_context.rvol is None:
        data_quality_flags.append("RVOL_UNKNOWN")

    pct_change = metrics_context.pct_change if include_pct_change else None
    pct_source = metrics_context.pct_source if include_pct_change else None
    reference_price = metrics_context.last_rth_close if include_pct_change else None
    reference_label = "LAST_RTH_CLOSE" if include_pct_change else None
    open_relative_pct_change = metrics_context.open_relative_pct_change if include_pct_change else None
    rvol_discovery = metrics_context.rvol
    rvol_phase = metrics_context.rvol
    scanner_rvol = metrics_context.rvol
    pct_change_qualification_usable = metrics_context.session_phase not in {"OVN", "HOLIDAY", "WEEKEND"} and bool(reference_snapshot.get("qualification_usable_reference")) and pct_change is not None
    pct_change_source_quality = str(reference_snapshot.get("reference_quality_tier") or "NONE")
    pct_change_degraded = pct_change is not None and pct_change_source_quality in {"SECONDARY", "WEAK"}
    print(
        "[REFERENCE][MERGE] "
        f"symbol={symbol} identity_key={reference_snapshot.get('identity_key')} merge_target_found=True reference_label=LAST_RTH_CLOSE value={metrics_context.last_rth_close}"
    )
    log_market_metrics_context(metrics_context)
    bundle = resolve_reference_bundle(
        session_label=session_label,
        reference_price=reference_price,
        reference_label=reference_label,
        pct_change=pct_change,
        pct_source=pct_source,
        gap_pct=open_relative_pct_change,
        gap_source=None,
    )
    reference_price = bundle.reference_price
    reference_label = bundle.reference_label
    pct_change = bundle.pct_change_resolved
    pct_source = bundle.pct_source
    gap_pct_resolved = bundle.gap_pct_resolved
    gap_source = bundle.gap_source
    context_status = bundle.context_status
    execution_ready = bundle.execution_ready
    prep_only = bundle.prep_only
    hod_pct = None
    if last_price is not None and day_high is not None and day_high != 0:
        hod_pct = round(((last_price - day_high) / day_high) * 100, 2)

    dollar_volume = None
    if last_price is not None and volume is not None and READ_ONLY_VOLUME_DIAGNOSTIC not in data_quality_flags:
        dollar_volume = round(last_price * volume, 2)

    float_entry = float_cache.get(symbol) or {}
    float_shares = float_entry.get("float_value") if isinstance(float_entry, dict) else None
    float_source = (
        float_entry.get("float_source") if isinstance(float_entry, dict) else None
    ) or _FLOAT_SOURCE_BY_SYMBOL.get(symbol, "missing")
    float_asof = float_entry.get("float_asof") if isinstance(float_entry, dict) else None
    float_cache_hit = symbol in _FLOAT_CACHE_HIT_SYMBOLS and float_shares is not None
    if float_shares is None:
        data_quality_flags.append("FLOAT_UNKNOWN")
        print(f"[FLOAT][MISSING_CRITICAL] symbol={symbol}")
        print(f"[FLOAT][REQUIRED] symbol={symbol} status=FAILED")
    else:
        print(f"[FLOAT][REQUIRED] symbol={symbol} status=RECOVERED")
    print(
        "[FLOAT][PROVENANCE] "
        f"symbol={symbol} value={float_shares} source={float_source} asof={float_asof} cache_hit={float_cache_hit}"
    )

    if spread is None:
        data_quality_flags.append("SPREAD_UNKNOWN")
    if last_price is None:
        data_quality_flags.append("MISSING_LAST")
    if _safe_float(getattr(quote, "close", None), None) is None:
        data_quality_flags.append("MISSING_CLOSE_TICK")
    if include_pct_change and prev_close is None:
        data_quality_flags.append("MISSING_REF_CLOSE_RTH")
    if include_pct_change and pct_change is None:
        data_quality_flags.append("MISSING_PCT_CHANGE")
    if get_config("DEBUG_MARKET_DATA"):
        print(
            "[SCANNER][MD][DEBUG] snapshot "
            f"symbol={symbol} last={last_price} close={quote.close} "
            f"ref_close={prev_close} volume={volume} pct_change={pct_change} "
            f"source={pct_source}"
        )
    if _should_trace_scanner_symbol(symbol):
        print(
            "[SCANNER][TRACE] "
            f"stage=snapshot_merge symbol={symbol} last={last_price} bid={quote.bid} ask={quote.ask} "
            f"close={quote.close} volume={volume} ibkr_change_pct={ibkr_change_pct}"
        )

    qualified_identity = reference_snapshot.get("qualified_identity") or reference_snapshot.get("identity")
    con_id = getattr(qualified_identity, "con_id", None) or scan_detail.get("conId")
    con_id_is_synthetic = con_id in {None, 0, "0"} and getattr(provider, "source_name", "") != "IBKR"
    if con_id_is_synthetic:
        con_id = abs(hash(symbol)) % 10_000_000 + 1
    exchange = getattr(qualified_identity, "exchange", None) or scan_detail.get("exchange") or scan_detail.get("primaryExchange")
    primary_exchange = getattr(qualified_identity, "primary_exchange", None) or scan_detail.get("primaryExchange")
    trading_class = getattr(qualified_identity, "trading_class", None) or scan_detail.get("tradingClass")
    local_symbol = getattr(qualified_identity, "local_symbol", None) or scan_detail.get("localSymbol") or symbol
    context = {
        "symbol": symbol,
        "session": session_label,
        "calendar_session": calendar_session,
        "con_id": con_id,
        "con_id_is_synthetic": con_id_is_synthetic,
        "exchange": exchange,
        "primary_exchange": primary_exchange,
        "trading_class": trading_class,
        "local_symbol": local_symbol,
        **_supplied_issuer_context(scan_detail),
        "currency": getattr(qualified_identity, "currency", None) or scan_detail.get("currency") or "USD",
        "instrument_type": getattr(qualified_identity, "sec_type", None) or scan_detail.get("secType") or "STK",
        "last_price": last_price,
        "close": quote.close,
        "prev_close": prev_close,
        "ref_close_rth": prev_close,
        "rth_open_price": session_open,
        "rth_close_price": session_close,
        "reference_price": reference_price,
        "reference_label": reference_label,
        "reference_quality_tier": reference_snapshot.get("reference_quality_tier"),
        "pct_change": pct_change,
        "pct_change_resolved": pct_change,
        "pct_change_qualification_usable": pct_change_qualification_usable,
        "pct_change_execution_usable": metrics_context.session_phase not in {"OVN", "HOLIDAY", "WEEKEND"} and bool(reference_snapshot.get("execution_usable_reference")) and pct_change is not None,
        "pct_change_source_quality": pct_change_source_quality,
        "pct_change_degraded": pct_change_degraded,
        "pct_change_synthetic": bool(reference_snapshot.get("reference_synthetic")) and pct_change is not None,
        "pct_change_failure_reason": None if pct_change is not None else reference_snapshot.get("reference_failure_reason"),
        "pct_source": pct_source,
        "open_relative_pct_change": open_relative_pct_change,
        "gap_pct_resolved": gap_pct_resolved,
        "gap_source": gap_source,
        "context_status": context_status,
        "execution_ready": execution_ready,
        "prep_only": prep_only,
        "hod_pct": hod_pct,
        "persisted_pct_change": saved_pct,
        "completed_date": reference_snapshot.get("completed_date"),
        "persisted_rvol": persisted_rvol,
        "ibkr_change_pct": ibkr_change_pct,
        "volume": volume,
        "volume_evidence": volume_evidence,
        "adv20_volume_basis": (
            getattr(intraday, "adv20_volume_basis", None)
            if intraday_history_end_received is True and intraday.average_daily_volume_20d is not None else None
        ),
        "_enrichment_reference_snapshot": reference_snapshot,
        "avg_volume_20d": avg_volume_20d,
        "average_daily_volume_window_days": avg_volume_window_days,
        "intraday_history_end_received": intraday_history_end_received,
        "historical_outcome": reference_snapshot.get("historical_outcome"),
        "historical_end_received": reference_snapshot.get("historical_end_received"),
        "reference_source": reference_snapshot.get("reference_source"),
        "reference_resolved": reference_snapshot.get("reference_resolved"),
        "continuity_usable_reference": reference_snapshot.get("continuity_usable_reference"),
        "qualification_usable_reference": reference_snapshot.get("qualification_usable_reference"),
        "reference_asof_trading_date": reference_snapshot.get("reference_asof_trading_date"),
        "reference_semantics": reference_snapshot.get("reference_semantics"),
        "reference_trading_date": reference_snapshot.get("reference_trading_date"),
        "reference_is_previous_completed_session": reference_snapshot.get("reference_is_previous_completed_session"),
        "adv20_source": reference_snapshot.get("adv20_source"),
        "adv20_resolved": reference_snapshot.get("adv20_resolved"),
        "identity_key": getattr(qualified_identity, "key", None) or reference_snapshot.get("identity_key"),
        "history_lookup_key_used": reference_snapshot.get("lookup_key"),
        "reference_failure_reason": reference_snapshot.get("reference_failure_reason"),
        "rvol_failure_reason": reference_snapshot.get("rvol_failure_reason"),
        "reference_degraded": reference_snapshot.get("reference_degraded"),
        "reference_synthetic": reference_snapshot.get("reference_synthetic"),
        "dollar_volume": dollar_volume,
        "bid": quote.bid,
        "ask": quote.ask,
        "spread": spread,
        "spread_pct": spread_pct,
        "high": _safe_float(getattr(quote, "high", None), None),
        "low": _safe_float(getattr(quote, "low", None), None),
        "vwap": _safe_float(getattr(quote, "vwap", None), None),
        "scanner_rvol": scanner_rvol,
        "rvol_discovery": rvol_discovery,
        "rvol_phase": rvol_phase,
        "rvol_status": "RESOLVED" if scanner_rvol is not None else "UNKNOWN",
        "degraded_rvol_gate_bypass": False,
        "phase_volume_ratio": None,
        "expected_phase_volume": metrics_context.expected_volume,
        "time_normalized_rvol": metrics_context.time_normalized_rvol,
        "rvol": scanner_rvol,
        "relative_volume": metrics_context.time_normalized_rvol,
        "rvol_baseline": metrics_context.rvol_baseline,
        "rvol_method": metrics_context.rvol_method,
        "scanner_rvol_source": metrics_context.rvol_source,
        "expected_volume_source": metrics_context.expected_volume_source,
        "float_shares": float_shares,
        "float_source": float_source,
        "float_asof": float_asof,
        "float_cache_hit": float_cache_hit,
        "halted": None,
        "ssr": None,
        "eligibility_reason_codes": [],
        "data_quality_flags": list(dict.fromkeys(data_quality_flags)),
        "snapshot_timeout": snapshot_timeout,
        **_quote_market_data_provenance(quote),
        "universe_rank": universe_rank,
    }
    context["rvol_20d"], context["rvol_20d_reason"] = _strict_ross_rvol_20d(context)
    if get_run_mode() == RunMode.READ_ONLY and getattr(provider, "source_name", "") == "IBKR":
        ross_readonly_rvol.project(context, read_only=True)
    attach_session_contract(context, session_contract)
    # Provisional rows intentionally omit their pct-change projection.
    # Calculate eligibility once that projection has been populated.
    if include_pct_change:
        _apply_degraded_contract(context)
    quote_contract = context.get("quote_contract") or _compute_quote_validity_contract(context)
    context["quote_contract"] = quote_contract
    _emit_scanner_reference_trace("final_context_build", context)
    return context
    

def _shortlist_selection_deadline(contexts, thresholds):
    """Reserve up to five seconds of genuine leaders' lifetime for selection.

    This limits optional acquisition, never freshness authority. The owning-thread
    provider already clamps pacing, waits and retries to acquisition_deadline.
    No extra refresh rounds or transport threads are introduced.
    """
    now = datetime.now(timezone.utc)
    monotonic_now = time.monotonic()
    max_age = int(get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS"))
    reserve = min(5.0, max_age / 3.0)
    deadlines = []
    for context in contexts:
        if (_evaluate_price_gate(context, thresholds)
                or _evaluate_watchlist_gates(context, thresholds)
                or _evaluate_float_gate(context, thresholds)):
            continue
        try:
            stamp = datetime.fromisoformat(context["quote_timestamp_utc"].replace("Z", "+00:00"))
            if stamp.tzinfo is None or context.get("quote_timestamp_source") != "LAST_TRADE":
                continue
            remaining = max_age - (now - stamp).total_seconds()
            deadlines.append(monotonic_now + max(0.0, remaining - reserve))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return min(deadlines) if deadlines else None


def _quote_timestamp_origin(evidence, request_id):
    """Selected existing attempt only; preserve bounds even on refresh rejection."""
    if not isinstance(evidence, dict) or type(request_id) is not int or request_id < 0:
        return None
    attempts = evidence.get('snapshot_attempts', ())
    if not isinstance(attempts, (list, tuple)):
        return None
    for attempt in attempts[:3]:
        if isinstance(attempt, dict) and attempt.get('request_id') == request_id:
            return {key: attempt.get(key) for key in ('timestamp_input', 'timestamp_assessment',
                'first_time_rejection', 'time_rejections')}
    return None


def _quote_assessment_delay(context, assessed_at):
    """Elapsed acquisition-to-assessment only, never a market-time substitute."""
    try:
        raw = (context.get('snapshot_evidence') or {}).get('request_completed_at_utc')
        stamp = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        end = datetime.fromisoformat(assessed_at)
        if stamp.tzinfo is None or stamp.utcoffset() is None or end.tzinfo is None:
            return None
        return round((end - stamp).total_seconds(), 6)
    except (TypeError, AttributeError, ValueError, OverflowError):
        return None


def _refresh_provisional_shortlist(candidates, provider, session_label, float_cache,
                                   limit, thresholds, drop_ledger, runtime_bound_reached=None, deadline_s=None, ross_books=False):
    # Rank with the existing authority and bound acquisition to K. Later slow
    # rows cannot consume the remaining freshness lifetime of eligible leaders.
    if not callable(getattr(provider, "refresh_quote", None)):
        return candidates
    ranked = _rank_candidates(candidates)[:max(0, limit)]
    selection_deadline = None
    for index, context in enumerate(ranked):
        checkpoint()
        if runtime_bound_reached is not None and runtime_bound_reached("shortlist_refresh"):
            break
        if selection_deadline is not None and time.monotonic() >= selection_deadline:
            print(f"[SCANNER][SHORTLIST_SCHEDULE] reason=LEADER_FRESHNESS_RESERVE "
                  f"deferred_symbols={[row['symbol'] for row in ranked[index:]]}")
            break
        effective_deadline = deadline_s
        if selection_deadline is not None:
            effective_deadline = (min(deadline_s, selection_deadline)
                                  if deadline_s is not None else selection_deadline)
        _refresh_shortlisted_quote(context, provider, session_label, float_cache,
                                    deadline_s=effective_deadline, ross_book=ross_books and index < 5)
        next_deadline = _shortlist_selection_deadline(ranked[:index + 1], thresholds)
        if next_deadline is not None:
            selection_deadline = (min(selection_deadline, next_deadline)
                                  if selection_deadline is not None else next_deadline)
    survivors = []
    for context in candidates:
        checkpoint()
        reason = (_evaluate_price_gate(context, thresholds)
                  or _evaluate_watchlist_gates(context, thresholds)
                  or _evaluate_float_gate(context, thresholds))
        assessed_at = datetime.now(timezone.utc).isoformat()
        print(f"[SCANNER][SHORTLIST_ASSESSMENT] symbol={context['symbol']} "
              f"assessed_at={assessed_at} market_timestamp={context.get('quote_timestamp_utc')} "
              f"request_id={context.get('quote_request_id')} reason={reason or 'PASS'} "
              f"current_time_rejection={quote_time_rejection(context.get('quote_timestamp_utc'), context.get('quote_timestamp_source'), now=datetime.fromisoformat(assessed_at))} "
              f"retained_time_rejections={sorted(set(context.get('data_quality_flags') or ()) & {'MD_TIMESTAMP_FUTURE', 'MD_STALE', 'MD_TIMESTAMP_UNKNOWN'})} "
              f"acquisition_to_assessment_seconds={_quote_assessment_delay(context, assessed_at)} "
              f"first_consumer_time_rejections={context.get('quote_time_assessments', {})} "
              f"timestamp_origin={_quote_timestamp_origin(context.get('snapshot_evidence'), context.get('quote_request_id'))}")
        if reason:
            drop_ledger[context["symbol"]] = reason
            print(f"[SCANNER][DROP] symbol={context['symbol']} reason={reason} boundary=shortlist_refresh")
        else:
            context["scanner_score"], context["scanner_score_components"] = _score_context(context)
            survivors.append(context)
    return survivors


def _ross_side_refresh_reason(context):
    # Only inspect genuine snapshot field clocks. Preserve discovery-only sources.
    from src.market_data.ross_book_clock import book_rejection
    evidence = context.get("snapshot_evidence")
    fields = evidence.get("field_received_at_utc") if isinstance(evidence, dict) else None
    if not isinstance(fields, dict) or not ("bid" in fields or "ask" in fields):
        return None
    return book_rejection(fields.get("bid"), fields.get("ask"), datetime.now(timezone.utc))


def _refresh_shortlisted_quote(context, provider, session_label, float_cache, *, deadline_s=None, ross_book=False):
    """Refresh only aged shortlisted quotes, once, through the existing provider.

    Rebuild derived metrics with the same reference/identity/history caches.
    Failed refreshes retain the original stale rejection. Cancellation escapes.
    """
    checkpoint()
    trade_drop = _stale_market_data_drop(context)
    if trade_drop != "DROP_STALE_MARKET_DATA":
        if trade_drop or not ross_book or not _ross_side_refresh_reason(context):
            return
        # Use the same single, deadline-bounded rebuild as a stale trade.
        context["ross_side_refresh"] = "REQUESTED"
    refresh = getattr(provider, "refresh_quote", None)
    if not callable(refresh):
        return
    symbol = str(context.get("symbol") or "")
    before_stamp = context.get("quote_timestamp_utc")
    before_request = context.get("quote_request_id")
    stage = "REFRESH_ACQUISITION"
    quote = None
    try:
        with acquisition_deadline(deadline_s):
            quote = refresh(symbol)
            checkpoint()
            stage = "REFRESH_SYMBOL"
            if str(getattr(quote, "symbol", "")).upper() != symbol.upper():
                raise ValueError("refresh symbol mismatch")
            stage = "REFRESH_TIMESTAMP_PARSE"
            trade_stamp = quote.timestamp_utc
            stamp = datetime.fromisoformat(trade_stamp.replace("Z", "+00:00"))
            stage = "REFRESH_TIMESTAMP_AUTHORITY"
            if stamp.tzinfo is None or getattr(quote, "timestamp_source", "UNKNOWN") != "LAST_TRADE":
                raise ValueError("refresh lacks broker market timestamp")
            stage = "REFRESH_UNAVAILABLE_FLAGS"
            if any(flag in (getattr(quote, "data_quality_flags", ()) or ()) for flag in
                   ("MD_TIMEOUT", "SNAPSHOT_TIMEOUT", "MD_EMPTY", "MD_TIMESTAMP_UNKNOWN", "MD_TIMESTAMP_FUTURE")):
                raise ValueError("refresh unavailable")
            stage = "REFRESH_FUTURE_TIMESTAMP"
            if quote_time_rejection(quote.timestamp_utc, quote.timestamp_source, now=datetime.now(timezone.utc)) == "MD_TIMESTAMP_FUTURE":
                raise ValueError("refresh has future broker timestamp")
            # A fresh timestamp cannot rehabilitate a retired request. Legacy
            # sources without request IDs may remain anonymous on both sides.
            stage = "REFRESH_REQUEST"
            request_id = getattr(quote, "request_id", None)
            if before_request is not None or request_id is not None or getattr(provider, "source_name", None) == "IBKR":
                if type(request_id) is not int or request_id < 0 or request_id == before_request:
                    raise ValueError("refresh request missing, invalid or reused")
            stage = "REFRESH_REBUILD"
            rebuilt = _build_symbol_context(
                provider, symbol, session_label, float_cache=float_cache,
                universe_rank=context.get("universe_rank"), quote_override=quote,
            )
            stage = "REFRESH_IDENTITY"
            if rebuilt is None or _context_identity(rebuilt).key != _context_identity(context).key:
                raise ValueError("refresh identity mismatch or unavailable")
            stage = "REFRESH_REBUILT_REQUEST"
            rebuilt_id = rebuilt.get("quote_request_id")
            if type(rebuilt_id) is not type(request_id) or rebuilt_id != request_id:
                raise ValueError("refresh request changed during rebuild")
            stage = "REFRESH_REBUILT_TIMESTAMP"
            if (rebuilt.get("quote_timestamp_utc") != trade_stamp
                    or rebuilt.get("quote_timestamp_source") != "LAST_TRADE"):
                raise ValueError("refresh trade time changed during rebuild")
            checkpoint()
        # Replace the old quote-derived contract, including stale eligibility.
        # Do not retain supplemental prices with unknown timestamp authority.
        context.pop("snapshot_supplemented_fields", None)
        # An old request's first rejection cannot describe its replacement.
        context.pop("quote_time_assessments", None)
        context.pop("readonly_rvol", None)
        context.update(rebuilt)
        time_drop = _stale_market_data_drop(context)
        if ross_book and context.get("ross_side_refresh"):
            fields = (rebuilt.get("snapshot_evidence") or {}).get("field_received_at_utc") or {}
            from src.market_data.ross_book_clock import book_rejection
            context["ross_side_refresh"] = book_rejection(
                fields.get("bid"), fields.get("ask"), datetime.now(timezone.utc)) or "FRESH_SIDES"
        print(f"[SCANNER][SHORTLIST_REFRESH] symbol={symbol} status=completed "
              f"previous_request_id={before_request} request_id={context.get('quote_request_id')} "
              f"previous_market_timestamp={before_stamp} market_timestamp={context.get('quote_timestamp_utc')} "
              f"received_at={context.get('quote_received_at_utc')} "
              f"assessed_at={datetime.now(timezone.utc).isoformat()} "
              f"time_drop={time_drop or 'NONE'} flags={context.get('data_quality_flags')}")
    except Exception as exc:
        if ross_book and context.get("ross_side_refresh"):
            context["ross_side_refresh"] = "FAILED"
        print(f"[SCANNER][SHORTLIST_REFRESH] symbol={symbol} status=failed error={type(exc).__name__} "
              f"stage={stage} request_id={getattr(quote, 'request_id', None)} "
              f"market_timestamp={getattr(quote, 'timestamp_utc', None)} "
              f"timestamp_source={getattr(quote, 'timestamp_source', None)} "
              f"flags={getattr(quote, 'data_quality_flags', ())} "
              f"timestamp_origin={_quote_timestamp_origin(getattr(quote, 'snapshot_evidence', None), getattr(quote, 'request_id', None))}")


def _quote_market_data_provenance(quote) -> dict[str, Any]:
    """Keep broker-confirmed type and market time separate from request/receipt."""
    returned = str(getattr(quote, "returned_market_data_type", "UNKNOWN")).upper()
    confirmed = getattr(quote, "market_data_type_confirmed", False) is True
    confirmed = confirmed and returned in {"LIVE", "FROZEN", "DELAYED", "DELAYED_FROZEN"}
    return {
        "requested_market_data_type": str(getattr(quote, "requested_market_data_type", "UNKNOWN")).upper(),
        "returned_market_data_type": returned if confirmed else "UNKNOWN",
        "market_data_type_confirmed": confirmed,
        "quote_timestamp_utc": getattr(quote, "timestamp_utc", None),
        "quote_timestamp_source": str(getattr(quote, "timestamp_source", "UNKNOWN")),
        "quote_received_at_utc": getattr(quote, "received_at_utc", None),
        "market_data_type_received_at_utc": getattr(quote, "market_data_type_received_at_utc", None),
        "quote_request_id": getattr(quote, "request_id", None),
        "snapshot_complete": getattr(quote, "snapshot_complete", False) is True,
        "snapshot_evidence": dict(getattr(quote, "snapshot_evidence", {})),
    }


def _observed_market_data_summary(contexts) -> dict[str, Any]:
    """Summarize evaluated quotes, including rejected/unknown data, without inferring type."""
    counts: dict[str, int] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    valid = {"LIVE", "FROZEN", "DELAYED", "DELAYED_FROZEN"}
    unconfirmed_supplement_count = 0
    for context in contexts:
        returned = str(context.get("returned_market_data_type", "UNKNOWN"))
        if context.get("market_data_type_confirmed") is not True or returned not in valid:
            returned = "UNKNOWN"
        counts[returned] = counts.get(returned, 0) + 1
        supplements = context.get("snapshot_supplemented_fields", {})
        unconfirmed_supplement_count += bool(supplements)
        by_symbol[str(context.get("symbol", ""))] = {
            "requested": context.get("requested_market_data_type", "UNKNOWN"),
            "returned": returned,
            "confirmed": returned != "UNKNOWN",
            "type_received_at_utc": context.get("market_data_type_received_at_utc"),
            "request_id": context.get("quote_request_id"),
            "snapshot_complete": context.get("snapshot_complete", False),
            "quote_timestamp_utc": context.get("quote_timestamp_utc"),
            "quote_timestamp_source": context.get("quote_timestamp_source", "UNKNOWN"),
            "quote_received_at_utc": context.get("quote_received_at_utc"),
            "snapshot_evidence": context.get("snapshot_evidence", {}),
            "data_quality_flags": list(context.get("data_quality_flags") or []),
            "supplemented_fields": supplements,
            "combined_data_type": "UNKNOWN" if supplements else returned,
        }
    mode = "UNKNOWN"
    if counts and "UNKNOWN" not in counts and not unconfirmed_supplement_count:
        mode = next(iter(counts)) if len(counts) == 1 else "MIXED"
    return {"mode": mode, "returned_type_counts": counts, "by_symbol": by_symbol,
            "unconfirmed_supplement_count": unconfirmed_supplement_count}


def _merge_snapshot_fields(context, snapshot_data):
    """Preserve existing supplementation, recording its distinct unknown authority."""
    if not isinstance(snapshot_data, dict):
        return
    for name in ("last_price", "bid", "ask", "volume", "close"):
        context["snapshot_" + name] = snapshot_data.get(name)
        if (context.get(name) is None and snapshot_data.get(name) is not None
                and not (name == "volume" and context.get("volume_evidence") is not None)):
            context[name] = snapshot_data[name]
            context.setdefault("snapshot_supplemented_fields", {})[name] = {
                "source": "MarketSnapshotEnricher", "returned_market_data_type": "UNKNOWN",
                "market_data_type_confirmed": False, "timestamp_utc": None,
            }


def _resolve_universe_symbols(
    *,
    provider: ScannerDataProvider,
    request: ScannerRequest,
    limits: Dict[str, Any],
    diagnostics: Dict[str, Any],
    allow_mock_fallback: bool,
) -> List[str]:
    ibkr_location_code = "STK.US.MAJOR"
    diagnostics["universe_request"] = {
        "source": request.universe_source.value,
        "scan_code": request.ibkr_scan_code,
        "requested_top_n": request.requested_top_n,
        "region": request.region,
        "instrument": request.instrument,
        "location_code": ibkr_location_code if request.universe_source == UniverseSource.IBKR_TOP_GAINERS else request.location_code,
        "above_price": request.above_price,
        "below_price": request.below_price,
        "exchanges": list(request.exchanges or []),
    }
    if request.universe_source == UniverseSource.IBKR_TOP_GAINERS:
        primary_request = replace(
            request,
            instrument="STK",
            location_code=ibkr_location_code,
            ibkr_scan_code="TOP_PERC_GAIN",
        )
        symbols = provider.get_top_gainers(
            limits["resolved_symbol_limit"],
            request=primary_request,
        )
        provider_scan_details = getattr(provider, "last_scan_details", {}) or {}
        effective_location_code = provider_scan_details.get(
            "selected_location_code",
            provider_scan_details.get("requested_location_code", primary_request.location_code),
        )
        effective_scan_code = provider_scan_details.get(
            "selected_scan_code",
            provider_scan_details.get("requested_scan_code", primary_request.ibkr_scan_code),
        )
        retry_attempts = int(provider_scan_details.get("retry_attempts", 0) or 0)
        retry_exhausted = bool(provider_scan_details.get("retry_exhausted", False))
        returned_rows = int(provider_scan_details.get("returned_rows", len(symbols)) or 0)
        print(
            f"[SCANNER][RAW_RESULT] broker_symbols={returned_rows} "
            f"provider_symbols={len(symbols)}"
        )
        if (
            not symbols
            and effective_location_code == primary_request.location_code
            and retry_attempts == 0
        ):
            print("[SCANNER][INVARIANT_WARNING] provider fallback did not execute in live path")

        ibkr_returned_count = returned_rows
        requested_top_n = int(request.requested_top_n)
        truncation = ibkr_returned_count != requested_top_n
        reasons: list[str] = []
        if limits.get("reductions"):
            reasons.extend(limits["reductions"])
        if ibkr_returned_count < limits["resolved_symbol_limit"]:
            reasons.append("ibkr_returned_fewer_than_requested")
        diagnostics["ibkr_universe"] = {
            "ibkr_returned_count": ibkr_returned_count,
            "requested_top_n": requested_top_n,
            "truncation": truncation,
            "reasons": reasons,
            "effective_location_code": effective_location_code,
            "effective_scan_code": effective_scan_code,
            "retry_attempts": retry_attempts,
            "retry_exhausted": retry_exhausted,
            "returned_rows": returned_rows,
        }
        print(
            "[SCANNER][IBKR] universe_return "
            f"ibkr_returned_count={ibkr_returned_count} "
            f"requested_top_n={requested_top_n} "
            f"truncation={truncation} "
            f"reasons={reasons or ['none']}"
        )
        print(
            "[SCANNER][IBKR][ATTRIBUTION] "
            f"raw_zero={ibkr_returned_count == 0} "
            f"reason={'broker_returned_zero_candidates' if ibkr_returned_count == 0 else 'broker_returned_candidates'} "
            f"effective_location={effective_location_code} effective_scanCode={effective_scan_code}"
        )
        if truncation and not reasons:
            print(
                "[SCANNER][WARN] IBKR universe mismatch without explicit reason "
                f"requested_top_n={requested_top_n} ibkr_returned_count={ibkr_returned_count}"
            )
        return symbols

    if request.universe_source == UniverseSource.CONFIG_SYMBOLS:
        symbols = list(request.optional_symbols_override or [])
        if not symbols:
            symbols = list(get_config("SCANNER_SYMBOLS") or [])
        if not symbols:
            print(
                "[SCANNER][WARN] CONFIG_SYMBOLS requested but no symbols provided; "
                "falling back to SCANNER_DEFAULT_SYMBOLS"
            )
            diagnostics["symbol_fallback"] = "SCANNER_DEFAULT_SYMBOLS"
            symbols = list(get_config("SCANNER_DEFAULT_SYMBOLS") or [])
        if not symbols:
            if not allow_mock_fallback:
                print(
                    "[SCANNER][WARN] CONFIG_SYMBOLS requested but no symbols provided; "
                    "MOCK fallback disabled in this run mode"
                )
                diagnostics["symbol_fallback"] = "EMPTY_UNIVERSE"
                return []
            print(
                "[SCANNER][WARN] CONFIG_SYMBOLS requested but no symbols provided; "
                "falling back to MOCK_UNIVERSE"
            )
            diagnostics["symbol_fallback"] = "MOCK_UNIVERSE"
            fallback_provider = MockScannerProvider()
            symbols = fallback_provider.get_top_gainers(limits["resolved_symbol_limit"])
        return symbols

    print(
        "[SCANNER][ERROR] Unknown universe source "
        f"{request.universe_source}; falling back to TEACHING static watchlist"
    )
    diagnostics["symbol_fallback"] = "TEACHING_STATIC"
    symbols = list(get_config("SCANNER_DEFAULT_SYMBOLS") or [])
    if not symbols:
        symbols = ["AAPL", "TSLA", "NVDA", "AMD", "SPY"]
    return symbols


def _provider_symbol_scan_details(provider: ScannerDataProvider | None) -> Dict[str, Dict[str, Any]]:
    if provider is None:
        return {}
    scan_details = getattr(provider, "last_scan_details", {}) or {}
    if not isinstance(scan_details, dict):
        return {}
    symbol_details = scan_details.get("symbol_details")
    if isinstance(symbol_details, dict):
        return symbol_details
    return scan_details


def _configure_provider_adv20_lookback(
    provider: ScannerDataProvider | None,
    *,
    policy_name: str,
) -> None:
    """Keep the wider calendar horizon scoped to a Ross scanner cycle."""
    if provider is None or getattr(provider, "source_name", None) != "IBKR":
        return
    configure = getattr(provider, "set_adv20_lookback_days", None)
    if callable(configure):
        configure(35 if policy_name == "ROSS_MOMENTUM" else 20)


def _provider_contract_details_by_symbol(provider: ScannerDataProvider | None) -> Dict[str, Dict[str, Any]]:
    details = _provider_symbol_scan_details(provider)
    if not isinstance(details, dict):
        return {}
    payload: Dict[str, Dict[str, Any]] = {}
    for symbol, meta in details.items():
        if not isinstance(meta, dict):
            continue
        normalized = str(symbol or "").upper().strip()
        if not normalized:
            continue
        payload[normalized] = {
            "symbol": normalized,
            "secType": meta.get("secType") or "STK",
            "conId": meta.get("conId"),
            "primaryExchange": meta.get("primaryExchange"),
            "tradingClass": meta.get("tradingClass"),
            "localSymbol": meta.get("localSymbol") or normalized,
            "exchange": meta.get("exchange") or "SMART",
            "currency": meta.get("currency") or "USD",
        }
    return payload


def _build_universe_entries(symbols: list[str], provider: ScannerDataProvider | None = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    scan_details = _provider_symbol_scan_details(provider)
    for rank, symbol in enumerate(symbols, start=1):
        details = scan_details.get(symbol, {}) if isinstance(scan_details, dict) else {}
        entries.append(
            {
                "symbol": symbol,
                "conId": details.get("conId"),
                "exchange": details.get("primaryExchange"),
                "rank": rank,
            }
        )
    return entries


def _apply_non_tradable_universe_gate(
    symbols: list[str],
    provider: ScannerDataProvider | None,
    drop_ledger: Dict[str, str],
    event_collector: EventCollector | None = None,
) -> list[str]:
    blocked_trading_classes = {"EXPERT", "OTCID", "LIMITED"}
    scan_details = _provider_symbol_scan_details(provider)
    filtered: list[str] = []
    for symbol in symbols:
        details = scan_details.get(symbol, {})
        trading_class = details.get("tradingClass")
        primary_exchange = details.get("primaryExchange")
        trading_class_upper = (
            trading_class.upper() if isinstance(trading_class, str) else None
        )
        primary_exchange_upper = (
            primary_exchange.upper() if isinstance(primary_exchange, str) else None
        )
        if trading_class_upper in blocked_trading_classes or primary_exchange_upper == "PINK":
            drop_ledger.setdefault(symbol, "DROP_NON_TRADABLE_UNIVERSE")
            print(
                "[SCANNER][DROP] "
                f"symbol={symbol} reason=DROP_NON_TRADABLE_UNIVERSE"
            )
            if event_collector is not None:
                event_collector.emit(
                    event_type="SCANNER_SYMBOL_DROPPED",
                    source="Scanner",
                    payload={
                        "symbol": symbol,
                        "drop_reason": "DROP_NON_TRADABLE_UNIVERSE",
                        "metric_value": trading_class_upper or primary_exchange_upper,
                        "threshold": "MAJOR_US_LISTING_ONLY",
                    },
                )
            continue
        filtered.append(symbol)
    return filtered


def _classify_float(float_shares: Optional[int] | Dict[str, Any]) -> Optional[str]:
    if isinstance(float_shares, dict):
        candidate = float_shares.get("float_value")
        if isinstance(candidate, (int, float)):
            float_shares = int(candidate)
        else:
            float_shares = None
    if float_shares is None or float_shares <= 0:
        return None
    if float_shares < 1_000_000:
        return "ULTRA_LOW_FLOAT"
    if float_shares < 10_000_000:
        return "LOW_FLOAT"
    if float_shares <= 20_000_000:
        return "ROSS_SWEET_SPOT"
    return "HIGH_FLOAT"


def _ross_reason_from_drop(drop_reason: str) -> str:
    mapping = {
        "DROP_MISSING_RVOL": "RVOL_FAIL",
        "DROP_RVOL_DISCOVERY": "RVOL_FAIL",
        "DROP_RVOL_FOCUS": "RVOL_FAIL",
        "DROP_PCT_CHANGE": "GAP_FAIL",
        "DROP_PCT_CHANGE_MAX": "GAP_FAIL",
        "DROP_MISSING_PCT_CHANGE": "GAP_FAIL",
        "DROP_FLOAT_MAX": "FLOAT_FAIL",
        "DROP_FLOAT_MISSING": "FLOAT_FAIL",
        "DROP_SPREAD": "SPREAD_FAIL",
        "DROP_MISSING_SPREAD": "SPREAD_FAIL",
        "DROP_DOLLAR_VOLUME": "LIQUIDITY_FAIL",
        "DROP_MISSING_DOLLAR_VOLUME": "LIQUIDITY_FAIL",
        "DROP_MISSING_BID_ASK": "DATA_QUALITY_FAIL",
        "DROP_MISSING_VOLUME": "LIQUIDITY_FAIL",
        "DROP_PREMARKET_VOLUME": "LIQUIDITY_FAIL",
        "DROP_QUOTE_UNAVAILABLE": "DATA_QUALITY_FAIL",
        "DROP_MD_CONFLICT": "DATA_QUALITY_FAIL",
        "DROP_FUTURE_MARKET_DATA": "DATA_QUALITY_FAIL",
        "DROP_UNKNOWN_MARKET_TIMESTAMP": "DATA_QUALITY_FAIL",
        "DROP_UNSUBSCRIBED_MARKET_DATA": "DATA_QUALITY_FAIL",
        "DROP_SNAPSHOT_TIMEOUT": "DATA_QUALITY_FAIL",
    }
    return mapping.get(drop_reason, "DATA_QUALITY_FAIL")


def _resolve_trading_day(now: datetime, session_label: str) -> str:
    normalized = normalize_session_label(session_label or "PRE")
    day = now.date()
    if normalized in {"OVN", "AH", "WEEKEND"}:
        return day.isoformat()
    return day.isoformat()


def _get_ross_daily_state(now: datetime, session_label: str) -> RossDailyState:
    global _ROSS_DAILY_STATE
    trading_day = _resolve_trading_day(now, session_label)
    if _ROSS_DAILY_STATE is None or _ROSS_DAILY_STATE.trading_day != trading_day:
        _ROSS_DAILY_STATE = RossDailyState(trading_day=trading_day)
        print(f"[ROSS][STATE] reset trading_day={trading_day} session={session_label}")
    return _ROSS_DAILY_STATE


def _is_material_rank_move(prev_rank: Optional[int], current_rank: Optional[int]) -> bool:
    if prev_rank is None or current_rank is None:
        return False
    if abs(prev_rank - current_rank) >= 8:
        return True
    thresholds = [10, 20, 30, 50, 100]
    return any(prev_rank > t >= current_rank for t in thresholds)


def _edge_rank(rank: Optional[int], universe_size: int) -> bool:
    if rank is None or universe_size <= 0:
        return False
    return rank >= max(universe_size - 2, 1)


def _should_recheck_symbol(
    symbol_state: RossSymbolState,
    *,
    current_rank: int,
    cycle: int,
    session_label: str,
    universe_size: int,
) -> bool:
    normalized = normalize_session_label(session_label or "PRE")
    if symbol_state.last_evaluated_cycle == 0:
        return True
    if symbol_state.last_session != normalized:
        return True
    if _is_material_rank_move(symbol_state.last_rank, current_rank):
        return True
    if symbol_state.evaluation_stale_after_cycle and cycle >= symbol_state.evaluation_stale_after_cycle:
        return True
    if symbol_state.rejection_reason and cycle >= symbol_state.rejection_stale_after_cycle:
        return True
    if _edge_rank(current_rank, universe_size) and symbol_state.last_rank == current_rank:
        return False
    return False


def _update_top_universe_state(
    daily_state: RossDailyState,
    symbols: list[str],
    *,
    now_iso: str,
    session_label: str,
    cycle: int,
) -> Tuple[Set[str], Set[str], Set[str], Set[str]]:
    incoming = set(symbols)
    existing = set(daily_state.top_universe.keys())
    new_symbols = incoming - existing
    exited_symbols = existing - incoming
    unchanged: Set[str] = set()
    escalated: Set[str] = set()

    for rank, symbol in enumerate(symbols, start=1):
        state = daily_state.top_universe.get(symbol)
        if state is None:
            daily_state.top_universe[symbol] = RossSymbolState(
                symbol=symbol,
                current_rank=rank,
                last_rank=rank,
                first_seen_utc=now_iso,
                last_seen_utc=now_iso,
                last_session=session_label,
                evaluation_stale_after_cycle=cycle + 5,
            )
            continue
        prior_rank = state.current_rank
        state.last_rank = prior_rank
        state.current_rank = rank
        state.last_seen_utc = now_iso
        state.last_session = session_label
        if _is_material_rank_move(prior_rank, rank):
            escalated.add(symbol)
        else:
            unchanged.add(symbol)

    for symbol in exited_symbols:
        daily_state.top_universe.pop(symbol, None)

    return new_symbols, exited_symbols, unchanged, escalated


def _log_ross_lists(daily_state: RossDailyState) -> None:
    print(f"[ROSS][LIST] TOP_UNIVERSE size={len(daily_state.top_universe)}")
    print(f"[ROSS][LIST] WATCHLIST_K size={len(daily_state.watchlist_k)}")
    print(f"[ROSS][LIST] FOCUS_M size={len(daily_state.focus_m)}")
    print(f"[ROSS][LIST] REJECTED_TRACKED size={len(daily_state.rejected_tracked)}")


def _scanner_request_reject_payload(
    *,
    utc_now: datetime,
    diagnostics: Dict[str, Any],
) -> Dict[str, Any]:
    empty_result = ScannerResult(
        top_n_symbols=[],
        candidates=[],
        watchlist_k=[],
        focus_m=[],
        drops_by_reason={},
        new_symbols=[],
        continuing_symbols=[],
        dropped_symbols=[],
    )
    float_discovery_proof = _empty_float_discovery_proof()
    diagnostics["float_discovery"] = dict(float_discovery_proof)
    diagnostics["float_focus_diagnostics"] = {
        "symbols_with_usable_market_data": [],
        "missing_market_data_symbols": [],
        "usable_market_data_but_unknown_float_symbols": [],
        "usable_market_data_but_over_float_symbols": [],
        "usable_market_data_but_rvol_failure_symbols": [],
        "usable_market_data_but_catalyst_news_failure_symbols": [],
        "focus_empty_explanation": "NO_SCANNER_CANDIDATES",
        "focus_drop_reason_counts": {},
    }
    _LAST_SCANNER_PAYLOAD = {
        "scanner_version": SCANNER_VERSION,
        "scanner_git_sha": SCANNER_GIT_SHA,
        "timestamp_utc": utc_now.isoformat(),
        "universe_top_n": [],
        "symbols": [],
        "watchlist": [],
        "watchlist_rows": [],
        "focus_rows": [],
        "drop_ledger": {},
        "watchlist_k": [],
        "focus_m": [],
        "watchlist_k_symbols": [],
        "focus_m_symbols": [],
        "candidates": [],
        "candidate_metrics": [],
        "scanner_result": empty_result,
        "topn_count": 0,
        "survivors_count": 0,
        "new_symbols": [],
        "continuing_symbols": [],
        "dropped_symbols": [],
        "drop_reason_summary": {},
        "data_quality_by_symbol": {},
        "data_quality_counts": {},
        "diagnostics": diagnostics,
        "float_discovery": dict(float_discovery_proof),
        "float_focus_diagnostics": dict(diagnostics["float_focus_diagnostics"]),
        **float_discovery_proof,
        "cacheable": False,
    }
    return dict(_LAST_SCANNER_PAYLOAD)


def _payload_indicates_broker_empty(payload: Dict[str, Any]) -> bool:
    diagnostics = payload.get("diagnostics", {}) if isinstance(payload, dict) else {}
    raw_zero = diagnostics.get("raw_zero_attribution", {}) if isinstance(diagnostics, dict) else {}
    raw_broker_count = payload.get("raw_broker_count")
    if raw_broker_count is None:
        raw_broker_count = raw_zero.get("raw_broker_count")
    watchlist_count = payload.get("watchlist_count")
    if watchlist_count is None:
        watchlist_count = raw_zero.get("watchlist_count")
    if watchlist_count is None:
        watchlist_count = len(payload.get("watchlist_k_symbols", payload.get("watchlist", [])))
    broker_zero = payload.get("broker_returned_zero")
    if broker_zero is None:
        broker_zero = raw_zero.get("broker_returned_zero")
    try:
        raw_broker_count_int = int(raw_broker_count)
    except Exception:
        raw_broker_count_int = -1
    return bool(broker_zero) or raw_broker_count_int == 0 or (
        watchlist_count == 0 and raw_broker_count_int == 0
    )


def _is_payload_cacheable(payload: Dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    explicit_cacheable = payload.get("cacheable")
    if explicit_cacheable is False:
        return False
    if _payload_indicates_broker_empty(payload):
        return False
    return True


def _shortlist_request_cache(client, symbols):
    """Retain successful identity qualification, never prior-attempt history."""
    wanted = set(symbols)
    return deepcopy({key: value for key, value in (cycle_cache() or {}).items()
                     if isinstance(key, tuple) and len(key) >= 3
                     and key[0] == "qualified" and key[1] == id(client)
                     and isinstance(key[2], tuple) and len(key[2]) > 1 and key[2][1] in wanted
                     and value})


@acquisition_cycle
def reassess_ross_watchlist(payload, symbols, *, news_maintenance, market_data_client,
                            forced_session_label=None, forced_session_source=None, deadline_s=None, policy=None):
    """Reconsider the genuine shortlist at Focus cadence, without a new scan/HTTP.

    Only verified-positive candidates need broker quote acquisition. Monitoring
    rows may age; they never become Focus using an old price or a cached flag.
    Caller must require fresh TopN/list authority. Missing legacy context returns
    None; incompatible current context rejects rather than reusing old Focus.
    """
    with acquisition_deadline(deadline_s):
        return _reassess_ross_watchlist(payload, symbols, news_maintenance=news_maintenance,
            market_data_client=market_data_client, forced_session_label=forced_session_label,
            forced_session_source=forced_session_source, deadline_s=deadline_s, policy=policy)


def _reassess_ross_watchlist(payload, symbols, *, news_maintenance, market_data_client,
                             forced_session_label, forced_session_source, deadline_s, policy):
    bundle = payload.get("ross_watchlist_reassessment")
    if not isinstance(bundle, dict) or bundle.get("schema") != "ross_scan_shortlist_v1":
        return None
    now = _utc_now()
    session = resolve_session_diagnostics(now, forced_session_label=forced_session_label,
                                         forced_session_source=forced_session_source).resolved_session
    provider = _PERSISTENT_PROVIDER
    native_adv20_authority = callable(
        getattr(provider, "set_adv20_lookback_days", None)
    )
    if (not bool(get_config("NEWS_ENABLED")) or policy is None
            or policy != bundle.get("policy")
            or _gate_thresholds(
                policy,
                _resolve_runtime_thresholds(policy, session),
                native_adv20_authority=native_adv20_authority,
            ) != bundle["thresholds"]):
        print("[ROSS][REASSESS] reason=CURRENT_POLICY_INCOMPATIBLE focus_count=0")
        return []
    if (bundle["date"] != now.date().isoformat() or bundle["session"] != session
            or market_data_client is None or provider is None or provider.source_name != "IBKR"
            or getattr(provider, "market_data_client", None) is not market_data_client):
        print("[ROSS][REASSESS] reason=INCOMPATIBLE_SCAN_CONTEXT focus_count=0")
        return []
    _configure_provider_adv20_lookback(provider, policy_name="ROSS_MOMENTUM")
    cache = cycle_cache()
    if cache is not None:
        # Only successful same-client identity qualification from this TopN
        # snapshot. History outcomes belong to one enrichment attempt only.
        cache.update(deepcopy(bundle.get("request_cache", {})))
    contexts = deepcopy([row for row in bundle["contexts"] if row["symbol"] in set(symbols)])
    candidates = _news_candidates_for_symbols([row["symbol"] for row in contexts],
                                              _news_symbol_metadata_for_contexts(contexts))
    request = _ross_news_request()
    result = news_maintenance.read(candidates, request,
                                  _ross_retrieval_policy(refresh_mode="bounded_refresh", network_allowed=True))
    news = _ross_news_contexts_from_news_intelligence_result(result)
    for row in contexts:
        context = news.get(row["symbol"], {})
        print(f"[ROSS][REASSESS][NEWS] symbol={row['symbol']} "
              f"utc={datetime.now(timezone.utc).isoformat()} "
              f"qualification_reason={context.get('qualification_reason', 'no_valid_canonical_event')} "
              f"acquisition_health={context.get('acquisition_health', 'unknown')} "
              f"acquisition_reason={context.get('acquisition_reason', 'acquisition_not_verified')}")
    eligible = [row for row in contexts if news.get(row["symbol"], {}).get("ross_catalyst_valid")]
    thresholds = bundle["thresholds"]
    # Leave bounded local selection time inside the caller's absolute deadline;
    # a slow tail must not make the outer scope discard still-fresh leaders.
    refresh_deadline = deadline_s
    if deadline_s is not None:
        remaining = max(0., deadline_s - time.monotonic())
        refresh_deadline = deadline_s - min(1., remaining / 3.)
    eligible = _refresh_provisional_shortlist(
        eligible, provider, session, deepcopy(bundle["float_cache"]), len(contexts),
        thresholds, {}, deadline_s=refresh_deadline, ross_books=True,
    )
    symbol_contexts = {row["symbol"]: build_symbol_context(
        row["symbol"], session_label=session, base_context=row,
        news_context=news.get(row["symbol"], {})) for row in eligible}
    focus = _select_ross_focus_contexts(
        eligible, news, thresholds, run_mode=get_run_mode(), news_enabled=True,
        validation_override_active=False, catalyst_decision=None, session_label=session,
        symbol_contexts=symbol_contexts, focus_limit=bundle["focus_limit"],
    )
    checkpoint()
    rows = [_candidate_from_context(row, news.get(row["symbol"], {}), thresholds,
                                   drop_reason=None, timestamp_utc=now.isoformat()) for row in focus]
    print(f"[ROSS][REASSESS] source=CANONICAL_CACHE broker_scan=false "
          f"watchlist_count={len(contexts)} positive_count={len(eligible)} focus_count={len(rows)}")
    return rows


def _select_ross_focus_contexts(watchlist_contexts, news_by_symbol, thresholds, *,
                                run_mode, news_enabled, validation_override_active,
                                catalyst_decision, session_label, symbol_contexts, focus_limit):
    """One gate/ranking authority for scans and between-scan reconsideration."""
    focus_candidates: list[Dict[str, Any]] = []
    volume_soft_fail_candidates: list[Dict[str, Any]] = []
    for context in watchlist_contexts:
        symbol = str(context.get("symbol") or "")
        news_context = news_by_symbol.get(symbol, {})
        for key in (
            "news_present",
            "news_available",
            "news_count",
            "fresh_news_count",
            "stale_news_count",
            "top_news_title",
            "top_news_age_hours",
            "top_news_catalyst_tag",
            "news_source_mode",
            "news_asof",
            "news_provider_status",
            "news_diagnostic_status",
        ):
            if key in news_context:
                context[key] = news_context.get(key)
        if catalyst_decision is not None:
            context["catalyst_status"] = catalyst_decision.status.value
            context["catalyst_present"] = bool(catalyst_decision.satisfied)
            context["catalyst_policy_reason"] = catalyst_decision.reason
        else:
            catalyst_confirmed = bool(
                news_context.get("ross_catalyst_valid")
            )
            news_available = bool(news_context.get("news_available"))
            catalyst_status_decision = assess_catalyst(
                mode=run_mode,
                news_enabled=news_enabled,
                news_available=news_available,
                confirmed=True if catalyst_confirmed else (False if news_available else None),
                validation_bypass_requested=validation_override_active,
            )
            context["catalyst_status"] = catalyst_status_decision.status.value
            context["catalyst_present"] = bool(catalyst_status_decision.satisfied)
            context["catalyst_policy_reason"] = catalyst_status_decision.reason
        print(
            "[ROSS][FOCUS][EVAL] "
            f"symbol={symbol} session={context.get('session') or session_label} "
            f"pct_change={context.get('pct_change')} rvol_phase={context.get('rvol_phase')} "
            f"price={context.get('last_price')} float={context.get('float_shares')} "
            f"catalyst_status={context.get('catalyst_status') or 'UNKNOWN'} "
            f"catalyst_reason={context.get('catalyst_policy_reason') or 'UNKNOWN'} "
            f"qualification_reason={news_context.get('qualification_reason', 'no_valid_canonical_event')} "
            f"acquisition_health={news_context.get('acquisition_health', 'unknown')} "
            f"acquisition_reason={news_context.get('acquisition_reason', 'acquisition_not_verified')}"
        )
        focus_drop = _evaluate_focus_gates(context, thresholds)
        if focus_drop:
            context["focus_drop_reason"] = focus_drop
            if focus_drop == "SOFT_FAIL_VOLUME":
                print(
                    "[ROSS][FOCUS][ACCEPT] "
                    f"symbol={context.get('symbol')} decision=DEGRADED reason={focus_drop}"
                )
                volume_soft_fail_candidates.append(context)
                focus_candidates.append(context)
                continue
            print(
                "[ROSS][FOCUS][REJECT] "
                f"symbol={context.get('symbol')} reason={focus_drop}"
            )
            print(
                "[SCANNER][FOCUS_DROP] symbol="
                f"{context.get('symbol')} reason={focus_drop}"
            )
            continue
        print(
            "[ROSS][FOCUS][ACCEPT] "
            f"symbol={context.get('symbol')} decision=ACCEPT reason=FOCUS_GATES_PASS"
        )
        focus_candidates.append(context)
    if not focus_candidates and volume_soft_fail_candidates:
        focus_candidates = _bounded_pass_focus_candidates(
            volume_soft_fail_candidates,
            thresholds=thresholds,
            focus_limit=focus_limit,
        )
        for context in focus_candidates:
            context["focus_admission_reason"] = "BOUNDED_PASS_VOLUME_WEAK"
            print(
                "[FOCUS][ADMIT][BOUNDED_PASS] "
                f"symbol={context.get('symbol')} reason=volume_weak_but_top_candidate"
            )
    focus_contexts = _rank_candidates(focus_candidates)
    focus_contexts = sorted(
        focus_contexts,
        key=lambda item: -(
            symbol_contexts.get(item.get("symbol", "")).focus_rank_score
            if symbol_contexts.get(item.get("symbol", ""))
            else 0.0
        ),
    )[:focus_limit]
    if normalize_session_label(session_label) in {"PRE", "PREMARKET"}:
        if not focus_contexts and watchlist_contexts:
            eligible = [
                context
                for context in watchlist_contexts
                if _forced_premarket_focus_eligible(
                    context,
                    thresholds,
                    session_label=session_label,
                )
            ]
            focus_contexts = eligible[: min(5, len(eligible))]
            print(f"[FOCUS][FORCED_PROMOTION_PREMARKET] count={len(focus_contexts)}")
    for context in list(focus_contexts):
        if _stale_market_data_drop(context):
            context["focus_drop_reason"] = "DROP_STALE_MARKET_DATA"
            focus_contexts.remove(context)
            print(f"[SCANNER][FOCUS_DROP] symbol={context.get('symbol')} reason=DROP_STALE_MARKET_DATA boundary=publish")
    return focus_contexts


@acquisition_cycle
def run_scanner_cycle(
    mode: str = "integrated",
    policy: StockSelectionPolicy | None = None,
    scanner_request: ScannerRequest | None = None,
    event_collector: EventCollector | None = None,
    provider: ScannerDataProvider | None = None,
    disconnect_provider: bool | None = None,
    market_data_client: object | None = None,
    forced_session_label: str | None = None,
    forced_session_source: str | None = None,
    runtime_deadline_s: float | None = None,
    runtime_news_reserve_s: float | None = None,
    news_maintenance=None,
) -> Dict[str, Any]:
    global _SCAN_CYCLE_COUNT, _WATCHLIST_HASH, _LAST_SESSION_LABEL, _LAST_PRINT_CYCLE, _PERSISTENT_PROVIDER, _PERSISTENT_PROVIDER_SOURCE, _LAST_BROKER_SCAN_TS, _LAST_SCANNER_PAYLOAD
    _SCAN_CYCLE_COUNT += 1
    _REFERENCE_RESOLVER.reset_cycle()
    runtime_started_s = time.monotonic()
    utc_now = _utc_now()
    session_ctx = _market_session_context_utc(utc_now)
    session_diag = resolve_session_diagnostics(
        utc_now,
        forced_session_label=forced_session_label,
        forced_session_source=forced_session_source,
    )
    session_label = session_diag.resolved_session
    session_phase = session_diag.resolved_session
    daily_state = _get_ross_daily_state(utc_now, session_label)
    diagnostics: Dict[str, Any] = {"mode": mode, "ross_trading_day": daily_state.trading_day, "session_phase": session_phase}
    runtime_deadline_value: float | None = None
    if runtime_deadline_s is not None:
        try:
            runtime_deadline_value = float(runtime_deadline_s)
        except (TypeError, ValueError):
            runtime_deadline_value = None
    runtime_news_reserve_value = 0.0
    if runtime_news_reserve_s is not None:
        try:
            runtime_news_reserve_value = max(0.0, float(runtime_news_reserve_s))
        except (TypeError, ValueError):
            runtime_news_reserve_value = 0.0
    scanner_runtime_bound: Dict[str, Any] = {
        "active": runtime_deadline_value is not None,
        "budget_seconds": round(max(0.0, runtime_deadline_value - runtime_started_s), 3) if runtime_deadline_value is not None else None,
        "news_reserve_seconds": round(runtime_news_reserve_value, 3) if runtime_deadline_value is not None else 0.0,
        "upstream_budget_seconds": (
            round(max(0.0, runtime_deadline_value - runtime_started_s - runtime_news_reserve_value), 3)
            if runtime_deadline_value is not None
            else None
        ),
        "stopped": False,
        "stop_stage": None,
        "stop_reason": None,
        "elapsed_seconds": 0.0,
        "completed_returned_payload": False,
    }

    def _runtime_remaining_seconds(*, reserve_news: bool = False) -> float | None:
        if runtime_deadline_value is None:
            return None
        effective_deadline = runtime_deadline_value
        if reserve_news and runtime_news_reserve_value > 0.0:
            effective_deadline -= runtime_news_reserve_value
        return max(0.0, effective_deadline - time.monotonic())

    def _mark_runtime_bound(stage: str, reason: str = "RUNTIME_DEADLINE_REACHED") -> None:
        if scanner_runtime_bound["stopped"]:
            if (
                scanner_runtime_bound.get("stop_reason") == "RUNTIME_NEWS_RESERVE_REACHED"
                and reason == "RUNTIME_DEADLINE_REACHED"
            ):
                scanner_runtime_bound["stop_stage"] = stage
                scanner_runtime_bound["stop_reason"] = reason
                scanner_runtime_bound["elapsed_seconds"] = round(time.monotonic() - runtime_started_s, 3)
                diagnostics["scanner_runtime_bound"] = dict(scanner_runtime_bound)
            return
        scanner_runtime_bound["stopped"] = True
        scanner_runtime_bound["stop_stage"] = stage
        scanner_runtime_bound["stop_reason"] = reason
        scanner_runtime_bound["elapsed_seconds"] = round(time.monotonic() - runtime_started_s, 3)
        diagnostics["scanner_runtime_bound"] = dict(scanner_runtime_bound)
        print(
            "[SCANNER][BOUNDED_STOP] "
            f"stage={stage} elapsed_seconds={scanner_runtime_bound['elapsed_seconds']} "
            f"budget_seconds={scanner_runtime_bound['budget_seconds']} reason={reason}"
        )

    def _runtime_bound_reached(stage: str, *, reserve_news: bool = False) -> bool:
        checkpoint()
        remaining = _runtime_remaining_seconds(reserve_news=reserve_news)
        if remaining is None:
            return False
        if scanner_runtime_bound["stopped"]:
            if scanner_runtime_bound.get("stop_reason") == "RUNTIME_NEWS_RESERVE_REACHED" and not reserve_news:
                actual_remaining = _runtime_remaining_seconds(reserve_news=False)
                if actual_remaining is not None and actual_remaining <= 0:
                    _mark_runtime_bound(stage, "RUNTIME_DEADLINE_REACHED")
                    return True
                return False
            return True
        if remaining <= 0:
            reason = "RUNTIME_NEWS_RESERVE_REACHED" if reserve_news and runtime_news_reserve_value > 0.0 else "RUNTIME_DEADLINE_REACHED"
            _mark_runtime_bound(stage, reason)
            return True
        return False

    def _runtime_stage_timeout(default_seconds: float, *, reserve_news: bool = False) -> float:
        remaining = _runtime_remaining_seconds(reserve_news=reserve_news)
        if remaining is None:
            return float(default_seconds)
        if remaining <= 0:
            return 0.0
        return min(float(default_seconds), max(0.1, remaining))

    def _finalize_runtime_bound() -> None:
        if not scanner_runtime_bound["active"]:
            return
        scanner_runtime_bound["elapsed_seconds"] = round(time.monotonic() - runtime_started_s, 3)
        scanner_runtime_bound["completed_returned_payload"] = True
        diagnostics["scanner_runtime_bound"] = dict(scanner_runtime_bound)

    if scanner_runtime_bound["active"]:
        diagnostics["scanner_runtime_bound"] = dict(scanner_runtime_bound)
    drop_ledger: Dict[str, str] = {}
    universe_top_n: list[dict[str, Any]] = []
    print(f"[SCANNER] MODE={mode} SESSION={session_label}")
    print(
        "[SESSION][MODE] "
        f"utc={session_diag.utc_time} ny={session_diag.ny_time} resolved={session_diag.resolved_session} "
        f"canonical={session_diag.canonical_session} reason={session_diag.reason} "
        f"forced={session_diag.resolved_session if session_diag.override_source != 'NONE' else 'NONE'} forced_source={session_diag.override_source} "
        f"reference_trading_date={session_diag.reference_trading_date} "
        f"previous_valid_market_session_date={session_diag.previous_valid_market_session_date}"
    )
    print("[WATCHLIST][BUILD_START]")
    print("candidates_incoming=0")
    market_data_type = str(get_ibkr_market_data_type() or "UNKNOWN").upper()
    data_quality_mode = "UNKNOWN"
    print(f"[DATA_QUALITY] requested={market_data_type} mode=UNKNOWN source=AWAITING_BROKER_CALLBACKS")
    diagnostics["requested_market_data_type"] = market_data_type
    diagnostics["data_quality_mode"] = data_quality_mode
    diagnostics["strategy_policy_hook"] = {"data_quality_mode": data_quality_mode}
    scanner_mode = get_scanner_mode()
    policy_source = "STRATEGY" if policy is not None else "CONFIG_DEFAULTS"
    resolved_policy = policy or policy_from_config()
    runtime_thresholds = _resolve_runtime_thresholds(resolved_policy, session_label)
    execution_allowlist = [normalize_session_label(value) for value in getattr(resolved_policy, "execution_permitted_sessions", ())]
    execution_allowed = normalize_session_label(session_label) in set(execution_allowlist)
    print(
        "[SESSION][RVOL_POLICY] "
        f"session={normalize_session_label(session_label)} watchlist_rvol_min={runtime_thresholds.watchlist_rvol_min}({runtime_thresholds.watchlist_rvol_source}) "
        f"focus_rvol_min={runtime_thresholds.focus_rvol_min}({runtime_thresholds.focus_rvol_source})"
    )
    print(
        f"[CONFIG][ROSS_DEBUG_THRESHOLDS] pct_min={float(get_config('ROSS_PCT_CHANGE_MIN') or resolved_policy.gap_min_pct)} rvol_min={runtime_thresholds.watchlist_rvol_min} source=pct:{get_config_record('ROSS_PCT_CHANGE_MIN').source}|rvol:{runtime_thresholds.watchlist_rvol_source}"
    )
    print(
        "[SESSION][PCT_REFERENCE] "
        f"session={normalize_session_label(session_label)} pct_reference=LAST_RTH_CLOSE "
        "gap_reference=SESSION_OPEN_VS_LAST_RTH_CLOSE closed_prep_reference=LAST_SESSION_REFERENCE"
    )
    prep_mode_seed_enabled = normalize_session_label(session_label) == "PRE"
    print(
        "[PREP][MODE] "
        f"session={normalize_session_label(session_label)} prep_watchlist_enabled=True "
        f"seed_enabled={prep_mode_seed_enabled} seed_semantics=PRE_ONLY execution_allowed={execution_allowed}"
    )
    print(
        "[PREP][REFERENCE] "
        f"session={normalize_session_label(session_label)} pct_reference=LAST_RTH_CLOSE "
        f"gap_reference=SESSION_OPEN_VS_LAST_RTH_CLOSE reference_date={session_diag.reference_trading_date}"
    )
    print(
        "[SESSION][EXECUTION_WINDOW] "
        f"session={normalize_session_label(session_label)} execution_allowed={execution_allowed} "
        f"execution_allowlist={execution_allowlist} prep_or_closed_mode={canonical_session_label(session_label) == 'CLOSED'}"
    )
    refresh_cycle_seconds = int(get_config("FOCUS_REFRESH_SECONDS") or 0)
    last_refresh_utc = utc_now.isoformat()
    next_refresh_due_utc = (utc_now + timedelta(seconds=max(refresh_cycle_seconds, 0))).isoformat()
    print("[SCANNER][REFRESH]")
    print(f"cycle_seconds={refresh_cycle_seconds}")
    print("scanner_refresh_active=True")
    print(f"last_refresh_utc={last_refresh_utc}")
    print(f"next_refresh_due_utc={next_refresh_due_utc}")
    diagnostics["scanner_refresh"] = {
        "cycle_seconds": refresh_cycle_seconds,
        "scanner_refresh_active": True,
        "last_refresh_utc": last_refresh_utc,
        "next_refresh_due_utc": next_refresh_due_utc,
    }
    print(
        "[SCANNER][POLICY] source={source} policy_name={policy_name} price={price_min}-{price_max} "
        "gap_min={gap_min} watchlist_rvol_min={watchlist_rvol_min}({watchlist_src}) focus_rvol_min={focus_rvol_min}({focus_src}) float_max_millions={float_max} "
        "spread_max_pct={spread_max_pct}({spread_src}) allow_unknown_float={allow_unknown_float}({allow_unknown_float_src}) watchlist_k={watchlist_k} focus_m={focus_m}".format(
            source=policy_source,
            policy_name=resolved_policy.policy_name,
            price_min=resolved_policy.price_min,
            price_max=resolved_policy.price_max,
            gap_min=resolved_policy.gap_min_pct,
            watchlist_rvol_min=runtime_thresholds.watchlist_rvol_min,
            watchlist_src=runtime_thresholds.watchlist_rvol_source,
            focus_rvol_min=runtime_thresholds.focus_rvol_min,
            focus_src=runtime_thresholds.focus_rvol_source,
            float_max=resolved_policy.float_max_millions,
            spread_max_pct=runtime_thresholds.spread_max_pct,
            spread_src=runtime_thresholds.spread_max_pct_source,
            allow_unknown_float=runtime_thresholds.allow_unknown_float,
            allow_unknown_float_src=runtime_thresholds.allow_unknown_float_source,
            watchlist_k=resolved_policy.watchlist_limit_k,
            focus_m=resolved_policy.focus_limit_m,
        )
    )
    # Authority chain audit note:
    # strategy policy (StockSelectionSpec.universe) -> scanner_request_from_policy -> ScannerRequest
    # -> _resolve_universe_symbols / provider.get_top_gainers -> broker subscription.
    # Adapter defaults are generic safety defaults only and must not silently narrow strategy intent.
    request = scanner_request or scanner_request_from_policy(resolved_policy)
    print(
        "[SCANNER][ENTRY] "
        f"strategy={resolved_policy.policy_name} strategy_policy_version=v1 "
        f"requested_top_n={request.requested_top_n} "
        f"watchlist_k={resolved_policy.watchlist_limit_k} "
        f"focus_m={resolved_policy.focus_limit_m} "
        f"universe={request.universe_source.value} universe_source=scanner_request "
        f"scan_code={request.ibkr_scan_code} scan_code_source=scanner_request "
        f"instrument={request.instrument} instrument_source=scanner_request "
        f"location={request.location_code} location_source=scanner_request "
        f"above_price={request.above_price} "
        f"below_price={request.below_price}"
    )
    diagnostics["selection_spec"] = {
        "strategy": resolved_policy.policy_name,
        "requested_top_n": request.requested_top_n,
        "watchlist_k": resolved_policy.watchlist_limit_k,
        "focus_m": resolved_policy.focus_limit_m,
        "universe": request.universe_source.value,
        "scan_code": request.ibkr_scan_code,
        "instrument": request.instrument,
        "location_code": request.location_code,
        "above_price": request.above_price,
        "below_price": request.below_price,
        "ranking_intent": request.ranking_intent,
        "session_phase": request.session_phase,
    }

    validation_errors = validate_scanner_request(request)
    if validation_errors:
        diagnostics["scanner_request_valid"] = False
        diagnostics["scanner_request_errors"] = validation_errors
        print("[SCANNER][ERROR] Invalid scanner request — aborting scan.")
        for error in validation_errors:
            print(f"[SCANNER][ERROR] {error}")
        _emit_watchlist_pipeline_exit("INVALID_SCANNER_REQUEST")
        return _scanner_request_reject_payload(
            utc_now=utc_now,
            diagnostics=diagnostics,
        )
    diagnostics["scanner_request_valid"] = True

    logger = logging.getLogger(__name__)
    if _LAST_BROKER_SCAN_TS is not None and _LAST_SCANNER_PAYLOAD is not None:
        time_since_last_scan = time.time() - _LAST_BROKER_SCAN_TS
        payload_is_broker_empty = _payload_indicates_broker_empty(_LAST_SCANNER_PAYLOAD)
        in_live_mode = get_run_mode() == RunMode.LIVE
        if in_live_mode and payload_is_broker_empty:
            print("[SCANNER][REFRESH_BYPASS] previous payload empty from broker; forcing fresh rescan")
            diagnostics["scanner_refresh_window_protection"] = {
                "applied": False,
                "time_since_last_scan": round(time_since_last_scan, 3),
                "bypassed_for_broker_empty": True,
            }
        elif time_since_last_scan < 15:
            if not _is_payload_cacheable(_LAST_SCANNER_PAYLOAD):
                print("[SCANNER][REFRESH_BYPASS] previous payload empty from broker; forcing fresh rescan")
                diagnostics["scanner_refresh_window_protection"] = {
                    "applied": False,
                    "time_since_last_scan": round(time_since_last_scan, 3),
                    "bypassed_for_non_cacheable": True,
                }
            else:
                logger.debug(
                    "[SCANNER] skipping scan — IBKR refresh window protection"
                )
                diagnostics["scanner_refresh_window_protection"] = {
                    "applied": True,
                    "time_since_last_scan": round(time_since_last_scan, 3),
                }
                _emit_watchlist_pipeline_exit("REFRESH_WINDOW_CACHE_HIT")
                return dict(_LAST_SCANNER_PAYLOAD)

    run_mode = get_run_mode()
    validation_override_requested = bool(get_config("ROSS_VALIDATION_OVERRIDE_ENABLED"))
    validation_override_active = validation_override_allowed(
        run_mode,
        validation_override_requested,
    )
    if validation_override_requested:
        if validation_override_active:
            log_validation_override_active(run_mode, "scanner_validation_mode")
        else:
            log_validation_override_blocked(run_mode)
    fallback_enabled = bool(get_config("IBKR_FALLBACK_ENABLED"))
    explicit_mock = _is_mock_scanner_mode()
    allow_mock_fallback = run_mode in {RunMode.SIM, RunMode.PAPER} or explicit_mock
    allow_symbol_fallback = allow_mock_fallback
    using_external_provider = provider is not None
    provider_error: Optional[str] = None
    provider_fallback: Optional[dict[str, str | None]] = None
    provider_source = "IBKR"
    try:
        if provider is None:
            if market_data_client is None:
                provider = build_provider()
            else:
                provider = build_provider(market_data_client=market_data_client)
        _ensure_provider_connection(provider)
        _PERSISTENT_PROVIDER = provider
        _PERSISTENT_PROVIDER_SOURCE = provider.source_name
        print(f"[IBKR][MD] persistent connection active provider={_PERSISTENT_PROVIDER_SOURCE}")
    except ProviderConnectionError as exc:
        diagnostics["provider_error"] = str(exc)
        logger.error("[SCANNER][CONNECTIVITY_FAILURE] %s", str(exc))
        print("STATE=DEGRADED")
        raise
    if provider is not None:
        provider_source = provider.source_name
        _configure_provider_adv20_lookback(
            provider,
            policy_name=resolved_policy.policy_name,
        )
    if run_mode == RunMode.LIVE and provider_source == "MOCK":
        print("[CRITICAL] LIVE mode requires real broker")
        print("[CRITICAL] Scanner provider MOCK is not permitted")
        print("[CRITICAL] Shutting down trading loop")
        raise RuntimeError("LIVE mode requires IBKR scanner provider; MOCK is not permitted")
    fallback_reason = (
        provider_error
        if provider_error
        else provider_fallback["reason"]
        if provider_fallback
        else "SCANNER_DATA_SOURCE=MOCK"
        if explicit_mock and provider_source == "MOCK"
        else None
    )
    provider_trace_source = (
        "fallback"
        if provider_fallback
        else "live_broker"
        if provider_source == "IBKR"
        else "scanner_request"
    )
    print(
        "[SCANNER][PROVIDER] "
        f"provider={provider_source}"
    )
    print(f"[SCANNER][PROVIDER] source={provider_trace_source}")
    diagnostics["provider_trace_source"] = provider_trace_source
    if fallback_reason:
        print(f"[SCANNER][PROVIDER] fallback_reason={fallback_reason}")
    limits = _print_symbol_limits(
        scanner_mode,
        provider_source,
        resolved_policy,
        requested_top_n=request.requested_top_n,
    )
    # --- HARD INVARIANT: scanner limits must always be valid ---
    if limits is None:
        limits = {}

    resolved_symbol_limit = limits.get("resolved_symbol_limit")

    if resolved_symbol_limit is None:
        # canonical Ross Momentum scanner limit fallback
        resolved_symbol_limit = 50
        limits["resolved_symbol_limit"] = resolved_symbol_limit

    if limits.get("watchlist_limit") is None:
        limits["watchlist_limit"] = 15

    if limits.get("focus_limit") is None:
        limits["focus_limit"] = 5

    if limits.get("reductions") is None:
        limits["reductions"] = []

    # additional safety guard
    if "resolved_symbol_limit" not in limits:
        raise RuntimeError(
            "[SCANNER][INVARIANT] resolved_symbol_limit missing from limits structure"
        )

    diagnostics["symbol_limits"] = limits
    print("[SCANNER][STAGE] bootstrap")

    try:
        _LAST_BROKER_SCAN_TS = time.time()
        try:
            if provider is None:
                symbols = []
                diagnostics["symbol_fallback"] = "EMPTY_UNIVERSE"
            else:
                symbols = _resolve_universe_symbols(
                    provider=provider,
                    request=request,
                    limits=limits,
                    diagnostics=diagnostics,
                    allow_mock_fallback=allow_mock_fallback,
                )
        except ProviderConnectionError as exc:
            diagnostics["provider_error"] = str(exc)
            logger.error("[SCANNER][CONNECTIVITY_FAILURE] %s", str(exc))
            print("STATE=DEGRADED")
            raise

        diagnostics["provider_source"] = provider_source
        diagnostics["symbol_count"] = len(symbols)
        if not symbols and allow_symbol_fallback:
            symbols = list(get_config("SCANNER_DEFAULT_SYMBOLS"))
            diagnostics["symbol_fallback"] = "SCANNER_DEFAULT_SYMBOLS"
        if not symbols and allow_symbol_fallback:
            fallback_provider = MockScannerProvider()
            symbols = fallback_provider.get_top_gainers(
                limits["resolved_symbol_limit"]
            )
            diagnostics["symbol_fallback"] = "MOCK_UNIVERSE"
        raw_symbols = list(symbols)
        upper_symbols = [symbol.upper() for symbol in raw_symbols]
        translation_applied = any(before != after for before, after in zip(raw_symbols, upper_symbols))
        truncation_applied = len(upper_symbols) > limits["resolved_symbol_limit"]
        symbols = upper_symbols[: limits["resolved_symbol_limit"]]
        requested_top_n = int(request.requested_top_n or len(symbols))
        ibkr_universe_diag = diagnostics.get("ibkr_universe", {})
        diagnostics["scanner_flow"] = {
            "requested_top_n": requested_top_n,
            "broker_rows_requested": int(limits["resolved_symbol_limit"]),
            "effective_internal_processing_limit": int(limits["resolved_symbol_limit"]),
            "instrument": request.instrument,
            "location": ibkr_universe_diag.get("effective_location_code", request.location_code),
            "scanCode": ibkr_universe_diag.get("effective_scan_code", request.ibkr_scan_code),
            "effective_location_code": ibkr_universe_diag.get("effective_location_code", request.location_code),
            "effective_scan_code": ibkr_universe_diag.get("effective_scan_code", request.ibkr_scan_code),
            "retry_attempts": int(ibkr_universe_diag.get("retry_attempts", 0) or 0),
            "retry_exhausted": bool(ibkr_universe_diag.get("retry_exhausted", False)),
            "returned_rows": int(ibkr_universe_diag.get("returned_rows", len(raw_symbols)) or 0),
            "provider": provider_source,
            "translation_applied": translation_applied,
            "truncation_applied": truncation_applied,
            "raw_broker_count": int(ibkr_universe_diag.get("returned_rows", len(raw_symbols)) or 0),
        }
        if len(symbols) == 0:
            logger.error(
                "[SCANNER][BROKER_EMPTY] IBKR returned zero symbols "
                f"(scanCode={diagnostics['scanner_flow'].get('effective_scan_code', request.ibkr_scan_code)}, "
                f"location={diagnostics['scanner_flow'].get('effective_location_code', request.location_code)}, "
                f"price_range={request.above_price}-{request.below_price})"
            )
        print(f"SCANNER_RAW_N={requested_top_n} returned {len(symbols)} symbols")
        if event_collector is not None:
            event_payload = {
                "symbols": list(symbols),
                "requested_rows": requested_top_n,
                "returned_rows": len(symbols),
                "session": session_label,
                "timestamp": utc_now.isoformat(),
            }
            event_collector.emit(
                event_type="SCANNER_UNIVERSE_SNAPSHOT",
                source="Scanner",
                payload=event_payload,
            )
            event_collector.emit(
                event_type="RAW_SCAN_SYMBOLS",
                source="Scanner",
                payload=event_payload,
            )

        symbols = _apply_non_tradable_universe_gate(
            symbols, provider, drop_ledger, event_collector=event_collector
        )
        universe_top_n = _build_universe_entries(symbols, provider)

        new_symbols_delta, exited_symbols_delta, unchanged_symbols_delta, escalated_symbols_delta = _update_top_universe_state(
            daily_state,
            symbols,
            now_iso=utc_now.isoformat(),
            session_label=normalize_session_label(session_label),
            cycle=_SCAN_CYCLE_COUNT,
        )
        print(
            "[ROSS][DELTA] "
            f"new={len(new_symbols_delta)} exited={len(exited_symbols_delta)} "
            f"unchanged={len(unchanged_symbols_delta)} escalated={len(escalated_symbols_delta)}"
        )

        snapshot_runtime_skipped = _runtime_bound_reached("pre_market_snapshot_enrichment", reserve_news=True)
        snapshot_batch_timeout_seconds = 0.0
        if snapshot_runtime_skipped:
            market_snapshots = {}
            snapshot_diag = {}
        else:
            snapshot_batch_timeout_seconds = _runtime_stage_timeout(5.0, reserve_news=True)
            snapshot_enricher = MarketSnapshotEnricher(
                connection_manager=getattr(provider, "connection_manager", None),
                batch_timeout_seconds=snapshot_batch_timeout_seconds,
            )
            contract_details_by_symbol = _provider_contract_details_by_symbol(provider)
            market_snapshots = snapshot_enricher.fetch_snapshots(
                symbols,
                contract_details_by_symbol=contract_details_by_symbol,
            )
            snapshot_diag = getattr(snapshot_enricher, "last_fetch_diagnostics", {}) or {}
        diagnostics["market_snapshot_enrichment"] = {
            "input_symbols": len(symbols),
            "requested_symbols": 0 if snapshot_runtime_skipped else len(symbols),
            "snapshots_returned": len(market_snapshots),
            "batch_timeout_seconds": snapshot_batch_timeout_seconds,
            "skipped_due_to_runtime_bound": bool(snapshot_runtime_skipped),
            "snapshot_success_count": sum(1 for d in snapshot_diag.values() if d.get("snapshot_received")),
            "snapshot_failure_count": sum(1 for d in snapshot_diag.values() if not d.get("snapshot_received")),
            "symbols_with_last_price": sum(1 for d in snapshot_diag.values() if d.get("last_price") is not None),
            "symbols_with_bid_ask": sum(1 for d in snapshot_diag.values() if d.get("bid") is not None and d.get("ask") is not None),
            "symbols_with_volume": sum(1 for d in snapshot_diag.values() if d.get("volume") is not None),
        }

        float_cache_path = _resolve_float_cache_path()
        if _runtime_bound_reached("pre_float_cache", reserve_news=True):
            float_cache = {}
            float_discovery_proof = _empty_float_discovery_proof()
            float_discovery_proof["float_discovery_pending_count"] = len(symbols)
            float_discovery_proof["symbols_pending_same_cycle_float_discovery"] = list(symbols)
        else:
            float_cache = _bootstrap_float_cache(symbols, provider)
            float_discovery_proof = _empty_float_discovery_proof()
            float_discovery_proof["float_discovery_cache_hit_count"] = len(_FLOAT_CACHE_HIT_SYMBOLS)
        thresholds = _gate_thresholds(
            resolved_policy,
            runtime_thresholds,
            native_adv20_authority=callable(
                getattr(provider, "set_adv20_lookback_days", None)
            ),
        )
        if explicit_mock and validation_override_active:
            thresholds = replace(
                thresholds,
                min_pct_change=min(0.0, float(thresholds.min_pct_change)),
                watchlist_rvol_min=min(0.0, float(thresholds.watchlist_rvol_min)),
                focus_rvol_min=min(0.0, float(thresholds.focus_rvol_min)),
                require_catalyst=False,
                allow_unknown_float=True,
            )
            print("[E29][MOCK_OVERRIDE] relaxed scanner gates for verification mode")
        elif explicit_mock:
            print(
                "[E29][MOCK_OVERRIDE][BLOCKED] "
                f"mode={run_mode.value} reason=explicit_validation_flag_required"
            )
        print(f"[GATE][THRESHOLDS] pct_min={thresholds.min_pct_change} rvol_min={thresholds.watchlist_rvol_min}")
        candidates: List[Dict[str, Any]] = []
        evaluated_contexts: List[Dict[str, Any]] = []
        pct_gate_considered = 0
        pct_gate_passed = 0
        pct_gate_failed = 0

        print("[SCANNER][STAGE] market_snapshot_enrichment")
        print("[SCANNER][STAGE] gates")
        for rank, symbol in enumerate(symbols, start=1):
            if _runtime_bound_reached("gates", reserve_news=True):
                break
            symbol_state = daily_state.top_universe.get(symbol)
            should_recheck = True
            if symbol_state is not None:
                should_recheck = _should_recheck_symbol(
                    symbol_state,
                    current_rank=rank,
                    cycle=_SCAN_CYCLE_COUNT,
                    session_label=session_label,
                    universe_size=len(symbols),
                )
            if provider_source != "MOCK" and not should_recheck and symbol in daily_state.rejected_tracked:
                continue
            context = _build_symbol_context(
                provider=provider,
                symbol=symbol,
                session_label=session_label,
                float_cache=float_cache,
                universe_rank=rank,
                include_pct_change=False,
            )
            if context is None:
                drop_ledger.setdefault(symbol, "DROP_QUOTE_UNAVAILABLE")
                print(f"[SCANNER][DROP] symbol={symbol} reason=DROP_QUOTE_UNAVAILABLE")
                if event_collector is not None:
                    event_collector.emit(
                        event_type="SCANNER_SYMBOL_DROPPED",
                        source="Scanner",
                        payload={
                            "symbol": symbol,
                            "drop_reason": "DROP_QUOTE_UNAVAILABLE",
                            "metric_value": None,
                            "threshold": None,
                        },
                    )
                evaluated_contexts.append(
                    {
                        "symbol": symbol,
                        "session": session_label,
                        "data_quality_flags": ["QUOTE_UNAVAILABLE"],
                    }
                )
                continue
            if context.get("snapshot_error") == "MD_CONFLICT":
                drop_ledger.setdefault(symbol, "DROP_MD_CONFLICT")
                flags = context.setdefault("data_quality_flags", [])
                if "DROP_MD_CONFLICT" not in flags:
                    flags.append("DROP_MD_CONFLICT")
                print("[SCANNER][DROP] " f"symbol={symbol} reason=DROP_MD_CONFLICT")
                evaluated_contexts.append(context)
                continue
            if context.get("snapshot_error") == "UNSUBSCRIBED_MARKET_DATA":
                drop_ledger.setdefault(symbol, "DROP_UNSUBSCRIBED_MARKET_DATA")
                print(
                    "[SCANNER][DROP] "
                    f"symbol={symbol} reason=DROP_UNSUBSCRIBED_MARKET_DATA"
                )
                if event_collector is not None:
                    event_collector.emit(
                        event_type="SCANNER_SYMBOL_DROPPED",
                        source="Scanner",
                        payload={
                            "symbol": symbol,
                            "drop_reason": "DROP_UNSUBSCRIBED_MARKET_DATA",
                            "metric_value": None,
                            "threshold": None,
                        },
                    )
                evaluated_contexts.append(context)
                continue
            snapshot_data = market_snapshots.get(symbol, {}) if isinstance(market_snapshots, dict) else {}
            context["snapshot_fetch_attempted"] = True
            _merge_snapshot_fields(context, snapshot_data)
            identity = _context_identity(context)
            merge_target_found = isinstance(snapshot_data, dict) and any(snapshot_data.get(key) is not None for key in ("last_price", "bid", "ask", "volume", "close"))
            context["identity_key"] = identity.key
            context["identity_merge_failed"] = bool(context.get("snapshot_fetch_attempted") and not merge_target_found and symbol in market_snapshots)
            print(
                "[ENRICH][SNAPSHOT_MERGE] "
                f"symbol={symbol} conId={identity.con_id} last={context.get('last_price')} bid={context.get('bid')} ask={context.get('ask')} volume={context.get('volume')} merge_target_found={merge_target_found}"
            )
            snapshot_failed = all(context.get(key) is None for key in ("last_price", "bid", "ask", "volume", "close"))
            context["snapshot_fetch_failed"] = snapshot_failed
            if snapshot_failed:
                print(f"[SCANNER][DROP] symbol={symbol} reason=DATA_QUALITY_FAIL_SNAPSHOT")
                context.setdefault("data_quality_flags", []).append("DATA_QUALITY_FAIL_SNAPSHOT")

            if context.get("snapshot_timeout"):
                drop_ledger.setdefault(symbol, "DROP_SNAPSHOT_TIMEOUT")
                print(f"[SCANNER][DROP] symbol={symbol} reason=DROP_SNAPSHOT_TIMEOUT")
                if event_collector is not None:
                    event_collector.emit(
                        event_type="SCANNER_SYMBOL_DROPPED",
                        source="Scanner",
                        payload={
                            "symbol": symbol,
                            "drop_reason": "DROP_SNAPSHOT_TIMEOUT",
                            "metric_value": None,
                            "threshold": None,
                        },
                    )
                evaluated_contexts.append(context)
                continue

            float_class = _classify_float(context.get("float_shares"))
            context["float_class"] = float_class
            if context.get("float_shares") is not None:
                if context.get("float_source") == "cache":
                    print(f"[FLOAT] cache hit symbol={symbol}")
                else:
                    print(
                        f"[FLOAT] symbol={symbol} class={float_class or 'UNKNOWN'} "
                        f"shares={context.get('float_shares')}"
                    )

            _populate_pct_change(context, provider)
            print(
                "[PCT] "
                f"symbol={symbol} session={normalize_session_label(session_label)} "
                f"baseline={context.get('reference_label') or 'NA'} value={context.get('pct_change')}"
            )
            print(
                "[PCT_DEBUG] "
                f"symbol={symbol} session={normalize_session_label(session_label)} "
                f"reference={context.get('reference_label') or 'NA'} "
                f"last_price={context.get('last_price')} reference_price={context.get('reference_price')} "
                f"pct_change={context.get('pct_change')}"
            )
            if context.get("reference_label"):
                print(
                    "[GAP] "
                    f"symbol={symbol} source=prep reference={context.get('reference_label')} "
                    f"value={context.get('pct_change')}"
                )
            print(
                "[RVOL][REQUEST] "
                f"symbol={symbol} conId={identity.con_id} session={normalize_session_label(session_label)} source=intraday_stats"
            )
            print(_rvol_baseline_trace(symbol, context))
            print(
                "[RVOL][MERGE] "
                f"symbol={symbol} merge_target_found=True rvol_discovery={context.get('rvol_discovery')} rvol_phase={context.get('rvol_phase')}"
            )
            orchestrator_session = normalize_session_label(
                str((request.session_phase if request is not None else None) or session_label)
            )
            scanner_session = normalize_session_label(str(context.get("session") or ""))
            policy_session = normalize_session_label(session_label)
            pattern_input_session = normalize_session_label(
                str(context.get("pattern_input_session") or context.get("session") or "")
            )
            resolved_session = normalize_session_label(
                orchestrator_session or policy_session or scanner_session or pattern_input_session
            )
            scanner_session = resolved_session
            policy_session = resolved_session
            pattern_input_session = resolved_session
            context["session"] = resolved_session
            context["orchestrator_session"] = orchestrator_session
            context["scanner_session"] = scanner_session
            context["policy_session"] = policy_session
            context["pattern_input_session"] = pattern_input_session
            print(f"[SESSION][FINAL] resolved_session={resolved_session}")
            print("[ROSS][SESSION_CONTRACT]")
            print(f"symbol={symbol}")
            print(f"orchestrator_session={orchestrator_session}")
            print(f"scanner_session={scanner_session}")
            print(f"policy_session={policy_session}")
            print(f"pattern_input_session={pattern_input_session}")

            price_gate_reason = _evaluate_price_gate(context, thresholds)
            if price_gate_reason:
                drop_ledger.setdefault(symbol, price_gate_reason)
                print(f"[SCANNER][DROP] symbol={symbol} reason={price_gate_reason}")
                if event_collector is not None:
                    event_collector.emit(
                        event_type="SCANNER_SYMBOL_DROPPED",
                        source="Scanner",
                        payload={
                            "symbol": symbol,
                            "drop_reason": price_gate_reason,
                            "metric_value": context.get("last_price"),
                            "threshold": {
                                "min_price": thresholds.min_price,
                                "max_price": thresholds.max_price,
                            },
                        },
                    )
                if get_config("DEBUG_SCANNER"):
                    missingness = _missingness_map(price_gate_reason, context)
                    print(
                        "[SCANNER][DEBUG] "
                        f"symbol={symbol} reason={price_gate_reason} missing={missingness}"
                    )
                evaluated_contexts.append(context)
                continue
            _populate_pct_change(context, provider)
            if _is_etf_context(context):
                drop_reason = "DROP_ETF_EXCLUDED"
                drop_ledger.setdefault(symbol, drop_reason)
                print(f"[SCANNER][DROP] symbol={symbol} reason={drop_reason}")
                evaluated_contexts.append(context)
                continue
            if run_mode == RunMode.READ_ONLY and provider_source != "MOCK":
                _consume_same_cycle_float_cache_update(
                    context,
                    float_cache=float_cache,
                    cache_path=float_cache_path,
                    proof=float_discovery_proof,
                    cycle_started_at_utc=utc_now,
                    runtime_bound_reached=lambda stage: _runtime_bound_reached(stage, reserve_news=True),
                )
                if context.get("float_shares") is None and not _runtime_bound_reached(
                    "same_cycle_float_discovery",
                    reserve_news=True,
                ):
                    _attempt_same_cycle_float_discovery(
                        context,
                        float_cache=float_cache,
                        cache_path=float_cache_path,
                        proof=float_discovery_proof,
                    )
                    _consume_same_cycle_float_cache_update(
                        context,
                        float_cache=float_cache,
                        cache_path=float_cache_path,
                        proof=float_discovery_proof,
                        cycle_started_at_utc=utc_now,
                        runtime_bound_reached=lambda stage: _runtime_bound_reached(stage, reserve_news=True),
                    )
            pct_gate_considered += 1
            drop_reason = _evaluate_watchlist_gates(
                context, thresholds,
                provisional=callable(getattr(provider, "refresh_quote", None)),
            )
            if drop_reason:
                pct_gate_failed += 1
                drop_ledger.setdefault(symbol, drop_reason)
                print(f"[SCANNER][DROP] symbol={symbol} reason={drop_reason}")
                if event_collector is not None:
                    event_collector.emit(
                        event_type="SCANNER_SYMBOL_DROPPED",
                        source="Scanner",
                        payload={
                            "symbol": symbol,
                            "drop_reason": drop_reason,
                            "metric_value": {
                                "last_price": context.get("last_price"),
                                "pct_change": context.get("pct_change"),
                                "rvol": context.get("rvol"),
                                "volume": context.get("volume"),
                                "float_shares": context.get("float_shares"),
                                "spread_pct": context.get("spread_pct"),
                            },
                            "threshold": {
                                "min_pct_change": thresholds.min_pct_change,
                                "max_pct_change": thresholds.max_pct_change,
                                "watchlist_rvol_min": thresholds.watchlist_rvol_min,
                                "focus_rvol_min": thresholds.focus_rvol_min,
                                "min_volume": thresholds.min_volume,
                                "min_premarket_volume": thresholds.min_premarket_volume,
                                "max_float": thresholds.max_float,
                                "spread_max_pct": thresholds.spread_max_pct,
                            },
                        },
                    )
                if get_config("DEBUG_SCANNER"):
                    missingness = _missingness_map(drop_reason, context)
                    print(
                        "[SCANNER][DEBUG] "
                        f"symbol={symbol} reason={drop_reason} missing={missingness}"
                    )
                evaluated_contexts.append(context)
                continue
            drop_reason = _evaluate_float_gate(context, thresholds)
            if drop_reason:
                drop_ledger.setdefault(symbol, drop_reason)
                print(f"[SCANNER][DROP] symbol={symbol} reason={drop_reason}")
                evaluated_contexts.append(context)
                continue
            score, components = _score_context(context)
            context["scanner_score"] = score
            context["scanner_score_components"] = components
            candidates.append(context)
            pct_gate_passed += 1
            keep_parts = [
                f"[SCANNER][KEEP] symbol={symbol}",
                "stage=PROVISIONAL_ACQUISITION" if callable(getattr(provider, "refresh_quote", None)) else "stage=DISCOVERY",
                f"last={_format_value(context.get('last_price'))}",
                f"final_pct={_format_value(context.get('pct_change'))}",
                f"pct_source={context.get('pct_source') or 'NA'}",
                f"vol={_format_int(context.get('volume'))}",
            ]
            bid = context.get("bid")
            ask = context.get("ask")
            spread = context.get("spread")
            if bid is not None:
                keep_parts.append(f"bid={_format_value(bid)}")
            if ask is not None:
                keep_parts.append(f"ask={_format_value(ask)}")
            if spread is not None:
                keep_parts.append(f"spread={_format_value(spread, 4)}")
            print(" ".join(keep_parts))
            evaluated_contexts.append(context)

        print(f"[GATE][PCT][SUMMARY] considered={pct_gate_considered} passed={pct_gate_passed} failed={pct_gate_failed}")
        missing_pct = sum(1 for context in evaluated_contexts if context.get("pct_change") is None)
        if evaluated_contexts and missing_pct >= max(1, len(evaluated_contexts) // 2):
            print(
                "[SCANNER][WARN] Percent change missing for many symbols "
                f"missing={missing_pct} total={len(evaluated_contexts)}"
            )
        ranking_intent = request.ranking_intent or resolved_policy.ranking_intent
        selector = resolve_watchlist_selector(ranking_intent)
        watchlist_limit = limits["watchlist_limit"]
        news_enabled = bool(get_config("NEWS_ENABLED"))
        news_skip_status: str | None = None
        # This PAPER cache enrollment is bounded to the existing P01 selection
        # identity. Other strategies keep their previous PAPER news exclusion.
        paper_news_allowed = (run_mode != RunMode.PAPER or (
            resolved_policy.policy_name == request.policy_name == "ROSS_MOMENTUM"
            and resolved_policy.ranking_intent == request.ranking_intent == "ROSS_MOMENTUM_STOCK_SELECTION"
            and str(request.strategy_name).strip().lower() == "ross_momentum"))
        allow_news = news_enabled and run_mode != RunMode.LIVE and paper_news_allowed
        if explicit_mock:
            allow_news = False
        if allow_news and _runtime_bound_reached("pre_news"):
            news_skip_status = "news_skipped_runtime_deadline"
            allow_news = False
        catalyst_override = None
        catalyst_decision = None
        if not allow_news:
            catalyst_decision = assess_catalyst(
                mode=run_mode,
                news_enabled=news_enabled,
                news_available=False,
                confirmed=None,
                validation_bypass_requested=validation_override_active,
            )
            catalyst_override = catalyst_decision.satisfied
        session_override = "" if session_label == "WEEKEND" and run_mode != RunMode.LIVE else None
        context_by_symbol = {
            context.get("symbol"): context for context in evaluated_contexts
        }
        candidate_symbols = [
            symbol for symbol in context_by_symbol.keys() if symbol
        ]
        normalized_session = normalize_session_label(session_label)
        prep_mode_seed_enabled = normalized_session == "PRE"
        can_seed_prep = prep_mode_seed_enabled and not provider_error and bool(symbols)
        prep_seed_blockers = []
        if provider_error:
            prep_seed_blockers.append("provider_error")
        if not symbols:
            prep_seed_blockers.append("empty_universe")
        prep_candidates = _load_premarket_prep_candidates() if can_seed_prep else {}
        if catalyst_decision is not None and candidate_symbols:
            if catalyst_decision.status == CatalystStatus.DISABLED_FOR_VALIDATION:
                log_catalyst_validation_bypass(run_mode, catalyst_decision.reason)
            else:
                for symbol in candidate_symbols:
                    log_catalyst_unavailable(symbol, catalyst_decision.reason)
                    if run_mode == RunMode.LIVE:
                        log_catalyst_live_not_satisfied(symbol, catalyst_decision.reason)
        prep_news_by_symbol: Dict[str, Dict[str, Any]] = {}
        news_by_symbol: Dict[str, Dict[str, Any]] = {}
        news_diag = (
            _disabled_news_diagnostics(
                news_enabled=news_enabled,
                run_mode=run_mode,
                explicit_mock=explicit_mock,
                symbols=candidate_symbols,
                status_override=news_skip_status,
            )
            if not allow_news
            else NewsDiagnostics(False, False, None, 0, 0, {}, provider_status="not_requested")
        )
        news_symbols_to_fetch = list(candidate_symbols)
        if news_maintenance is not None:
            news_maintenance.set_universe(candidate_symbols)
        if selector is not None and allow_news and news_symbols_to_fetch:
            news_symbol_metadata = _news_symbol_metadata_for_contexts(_news_acquisition_order(evaluated_contexts, candidates))
            fetched_news, news_diag = _enrich_news_context(
                news_symbols_to_fetch,
                provider_source,
                symbol_metadata_by_symbol=news_symbol_metadata,
                **({"news_maintenance": news_maintenance} if news_maintenance is not None else {}),
                **({"cache_only": True} if run_mode == RunMode.PAPER else {}),
            )
            news_by_symbol = _merge_news_contexts(fetched_news, prep_news_by_symbol)
            news_diag = _with_news_status_index(news_diag, news_by_symbol)
        elif allow_news:
            news_diag = _with_news_status_index(news_diag, news_by_symbol)
        discovery_survivor_symbols = {row["symbol"] for row in candidates}
        candidates = _refresh_provisional_shortlist(
            candidates, provider, session_label, float_cache, watchlist_limit,
            thresholds, drop_ledger, runtime_bound_reached=_runtime_bound_reached,
            deadline_s=runtime_deadline_value, ross_books=resolved_policy.policy_name == "ROSS_MOMENTUM",
        )
        refresh_rejected_symbols = discovery_survivor_symbols - {row["symbol"] for row in candidates}
        candidate_metrics_for_ranking: List[CandidateMetrics] = []
        for context in evaluated_contexts:
            symbol = context.get("symbol")
            if not symbol:
                continue
            candidate_metrics_for_ranking.append(
                _candidate_from_context(
                    context,
                    news_by_symbol.get(symbol, {}),
                    thresholds,
                    drop_reason=drop_ledger.get(symbol),
                    timestamp_utc=utc_now.isoformat(),
                    catalyst_present_override=catalyst_override,
                    session_label_override=session_override,
                )
            )
        ranking_metric_by_symbol = {
            metric.symbol: metric
            for metric in candidate_metrics_for_ranking
            if metric.symbol
        }
        after_gates_symbols = [context["symbol"] for context in candidates]
        print(
            f"AFTER_GATES_SYMBOLS (N={len(after_gates_symbols)}): {after_gates_symbols}"
        )
        if event_collector is not None:
            event_collector.emit(
                event_type="AFTER_GATES_SYMBOLS",
                source="Scanner",
                payload={
                    "symbols": after_gates_symbols,
                    "count": len(after_gates_symbols),
                    "session": session_label,
                    "timestamp": utc_now.isoformat(),
                },
        )

        print("[SCANNER][STAGE] rank")
        ranked = _rank_candidates(candidates)
        # Watchlist gate is created here from the raw scanner universe (cheap metrics only).
        print("[SCANNER][STAGE] watchlist")
        print("[WATCHLIST][BUILD_START]")
        print(f"candidates_incoming={len(ranked)}")
        print(
            "[WATCHLIST][INPUT] "
            f"session={normalize_session_label(session_label)} gated_survivors={len(ranked)} k={watchlist_limit}"
        )
        if selector is not None:
            # Keep stale rows in diagnostic metrics, but never offer them to selection.
            selection_metrics = [
                metric for metric in candidate_metrics_for_ranking
                if metric.symbol not in refresh_rejected_symbols
                and drop_ledger.get(metric.symbol) != "DROP_STALE_MARKET_DATA"
                and _stale_market_data_drop(context_by_symbol.get(metric.symbol, {})) is None
            ]
            if session_label == "WEEKEND" and run_mode != RunMode.LIVE:
                selection_metrics = [
                    replace(metric, session_label=None)
                    for metric in selection_metrics
                ]
            selected_metrics = selector(selection_metrics, resolved_policy)
            selected_symbols = [metric.symbol for metric in selected_metrics]
            if watchlist_limit > 0:
                selected_symbols = selected_symbols[:watchlist_limit]
            watchlist_contexts = [
                context_by_symbol[symbol]
                for symbol in selected_symbols
                if symbol in context_by_symbol
            ]
        else:
            watchlist_contexts = ranked[:watchlist_limit] if watchlist_limit > 0 else []
        if ranked:
            ordered_symbols = [context["symbol"] for context in ranked]
            print(
                "[WATCHLIST][ORDER] "
                f"symbols={ordered_symbols} ranking_basis=strategy:ross_momentum"
            )
        if selector is None and watchlist_limit > 0 and len(ranked) <= watchlist_limit:
            print(
                "[WATCHLIST][PASS] "
                f"survivor_count={len(ranked)} <= k={watchlist_limit}; all survivors expected unless explicitly rejected"
            )
            watchlist_contexts = ranked[:]
        elif selector is None and watchlist_limit > 0 and len(watchlist_contexts) < watchlist_limit:
            selected_symbols = {context["symbol"] for context in watchlist_contexts}
            for context in ranked:
                symbol = context["symbol"]
                if symbol in selected_symbols:
                    continue
                watchlist_contexts.append(context)
                selected_symbols.add(symbol)
                if len(watchlist_contexts) >= watchlist_limit:
                    break

        print(
            "[SCANNER][SESSION_AWARE] "
            f"session={normalized_session} prep_mode_seed_enabled={prep_mode_seed_enabled} "
            f"prep_seed_enabled={can_seed_prep} prep_seed_blockers={prep_seed_blockers or ['none']}"
        )
        if selector is None and can_seed_prep and len(watchlist_contexts) < 10:
            selected_symbols = {context["symbol"] for context in watchlist_contexts}
            topn_gap_sorted = sorted(
                [
                    context
                    for context in evaluated_contexts
                    if context.get("symbol")
                    and context.get("pct_change") is not None
                    and not _is_etf_context(context)
                    and drop_ledger.get(context["symbol"]) != "DROP_STALE_MARKET_DATA"
                    and _stale_market_data_drop(context) is None
                ],
                key=lambda row: (_safe_float(row.get("pct_change"), 0.0) or 0.0),
                reverse=True,
            )
            target_size = max(10, min(15, watchlist_limit or 15))
            for context in topn_gap_sorted:
                symbol = context["symbol"]
                if symbol in selected_symbols:
                    continue
                watchlist_contexts.append(context)
                selected_symbols.add(symbol)
                if len(watchlist_contexts) >= target_size:
                    break
        enrich_summary = _enrichment_audit_summary(evaluated_contexts)
        diagnostics["enrichment_summary"] = enrich_summary
        print(
            "[ENRICH][SUMMARY] "
            f"candidates={enrich_summary['candidates']} snapshot_ok={enrich_summary['snapshot_ok']} reference_ok={enrich_summary['reference_ok']} "
            f"pct_ready={enrich_summary['pct_ready']} gap_ready={enrich_summary['gap_ready']} rvol_ready={enrich_summary['rvol_ready']} "
            f"float_ready={enrich_summary['float_ready']} identity_merge_failures={enrich_summary['identity_merge_failures']}"
        )

        discovery_stats = {
            "pct_change_pass": sum(1 for c in evaluated_contexts if _safe_float(c.get("pct_change"), None) is not None and _safe_float(c.get("pct_change"), None) >= _resolve_pct_change_min_for_session(str(c.get("session") or ""), thresholds)),
            "price_pass": sum(1 for c in evaluated_contexts if _evaluate_price_gate(c, thresholds) is None),
            "float_pass": sum(1 for c in candidates if _evaluate_float_gate(dict(c), thresholds) is None),
            "watchlist_final": len(watchlist_contexts),
        }
        print(
            "[DISCOVERY_STATS] "
            f"pct_change_pass={discovery_stats['pct_change_pass']} "
            f"price_pass={discovery_stats['price_pass']} "
            f"float_pass={discovery_stats['float_pass']} "
            f"watchlist_final={discovery_stats['watchlist_final']}"
        )
        if watchlist_limit > 0 and ranked and not watchlist_contexts:
            watchlist_contexts = ranked[:watchlist_limit]
            print(
                "[WATCHLIST][FALLBACK] "
                "selector_underflow=True reason=EMPTY_SELECTION_WITH_SURVIVORS"
            )
        if explicit_mock and not watchlist_contexts:
            fallback_source = [context for context in (ranked or evaluated_contexts)
                               if _stale_market_data_drop(context) is None]
            fallback_size = watchlist_limit if watchlist_limit > 0 else min(5, len(fallback_source))
            watchlist_contexts = list(fallback_source[:fallback_size])
            print(
                "[WATCHLIST][FALLBACK] "
                f"mock_mode=True reason=EMPTY_WATCHLIST source_count={len(fallback_source)} selected={len(watchlist_contexts)}"
            )

        watchlist_set = {context["symbol"] for context in watchlist_contexts}
        watchlist_rejection_counter: Counter[str] = Counter()
        watchlist_passed = 0
        for context in ranked:
            symbol = context["symbol"]
            metric = ranking_metric_by_symbol.get(symbol)
            rationale_log = _format_rationale_for_log(
                metric.selection_rationale if metric is not None else {}
            )
            if symbol in watchlist_set:
                watchlist_passed += 1
                print(
                    "[ROSS][WATCHLIST][EVAL] "
                    f"symbol={symbol} decision=ACCEPT rationale={rationale_log}"
                )
                print(
                    "[WATCHLIST][EVAL] "
                    f"symbol={symbol} passed=true reasons=['SELECTED_FOR_WATCHLIST']"
                )
                continue

            reject_reasons: list[str] = []
            if watchlist_limit > 0 and len(ranked) > watchlist_limit:
                reject_reasons.append("RANK_BELOW_WATCHLIST_LIMIT")
            else:
                reject_reasons.append("SELECTOR_REJECTED")
            watchlist_rejection_counter.update(reject_reasons)
            print(
                "[ROSS][WATCHLIST][EVAL] "
                f"symbol={symbol} decision=REJECT reasons={reject_reasons} rationale={rationale_log}"
            )
            print(
                "[ROSS][WATCHLIST][REJECT] "
                f"symbol={symbol} reasons={reject_reasons} rationale={rationale_log}"
            )
            print(
                "[WATCHLIST][EVAL] "
                f"symbol={symbol} passed=false reasons={reject_reasons}"
            )
            print(
                "[WATCHLIST][REJECT] "
                f"symbol={symbol} reasons={reject_reasons}"
            )

            drop_ledger.setdefault(context["symbol"], "DROP_RANK_BELOW_WATCHLIST")
            rank_value = next((idx for idx, row in enumerate(ranked, start=1) if row["symbol"] == context["symbol"]), None)
            print(
                "[WATCHLIST][DROP] "
                f"symbol={context['symbol']} reason=DROP_RANK_BELOW_WATCHLIST rank={rank_value} threshold={watchlist_limit}"
            )
            print(
                "[SCANNER][DROP] symbol="
                f"{context['symbol']} reason=DROP_RANK_BELOW_WATCHLIST"
            )
            if event_collector is not None:
                event_collector.emit(
                    event_type="SCANNER_SYMBOL_DROPPED",
                    source="Scanner",
                    payload={
                        "symbol": context["symbol"],
                        "drop_reason": "DROP_RANK_BELOW_WATCHLIST",
                        "metric_value": context.get("scanner_rank"),
                        "threshold": watchlist_limit,
                    },
                )
        watchlist_rejected = len(ranked) - watchlist_passed
        print("[WATCHLIST][SUMMARY]")
        print(f"total_incoming={len(ranked)}")
        print(f"total_passed={watchlist_passed}")
        print(f"total_rejected={watchlist_rejected}")
        print(f"dominant_rejection_reasons={dict(watchlist_rejection_counter.most_common(5))}")
        if len(ranked) > 0 and len(watchlist_contexts) == 0:
            print("[WATCHLIST][CRITICAL_FAILURE] reason=ALL_SYMBOLS_REJECTED_POST_SCANNER action_required=true")
        print(
            "[WATCHLIST][SELECT] "
            f"selected={len(watchlist_contexts)} selected_symbols={[context['symbol'] for context in watchlist_contexts]}"
        )
        print(f"[WATCHLIST] size={len(watchlist_contexts)} symbols={[context['symbol'] for context in watchlist_contexts]}")
        for context in watchlist_contexts:
            print(
                "[WATCHLIST][DETAIL] "
                f"symbol={context.get('symbol')} pct_change={context.get('pct_change')} rvol={context.get('rvol') or context.get('rvol_discovery') or context.get('rvol_phase')} "
                f"float={context.get('float_shares')} catalyst={context.get('catalyst_summary') or context.get('catalyst_present')} spread={context.get('spread_pct')}"
            )
        if watchlist_limit > 0 and len(watchlist_contexts) < watchlist_limit:
            ranked_all = _rank_candidates(evaluated_contexts)
            existing = {context["symbol"] for context in watchlist_contexts}
            for context in ranked_all:
                symbol = context.get("symbol")
                if not symbol or symbol in existing:
                    continue
                stale_reason = _stale_market_data_drop(context)
                if stale_reason:
                    first_reason = drop_ledger.get(symbol)
                    # Missing-data rows can otherwise enter optional backfill;
                    # make their later hard stale block explicit. Preserve prior
                    # hard float/RVOL/percentage rejection causes.
                    if first_reason is None or first_reason.startswith("DROP_MISSING_"):
                        drop_ledger[symbol] = stale_reason
                    continue
                drop_reason = drop_ledger.get(symbol)
                if drop_reason and not drop_reason.startswith("DROP_MISSING_"):
                    continue
                flags = context.setdefault("data_quality_flags", [])
                if "BACKFILL_OPTIONAL_DATA" not in flags:
                    flags.append("BACKFILL_OPTIONAL_DATA")
                context["promotion_reason"] = "PREP_CONTEXT_BACKFILL"
                if drop_reason:
                    drop_ledger.pop(symbol, None)
                watchlist_contexts.append(context)
                existing.add(symbol)
                print(
                    "[SCANNER][BACKFILL] symbol="
                    f"{symbol} reason={drop_reason or 'OPTIONAL_DATA'}"
                )
                if len(watchlist_contexts) >= watchlist_limit:
                    break

        print("[PREP][ARTIFACT]")
        print(f"session={normalized_session}")
        print(f"prep_mode_active={prep_mode_seed_enabled}")
        print(f"prep_seed_enabled={can_seed_prep}")
        if not prep_mode_seed_enabled:
            print("status=SKIPPED reason=session_not_pre")
        elif not can_seed_prep and provider_error:
            print("status=SKIPPED reason=provider_error")
        elif not can_seed_prep and not symbols:
            print("status=SKIPPED reason=empty_raw_universe")
        elif prep_candidates:
            print(f"status=LOADED symbols={len(prep_candidates)}")
        else:
            print("status=NOT_FOUND symbols=0")
        watchlist_contexts, prep_seeded_count, prep_invalidated_count = _seed_watchlist_from_prep(
            session_label=session_label,
            watchlist_contexts=watchlist_contexts,
            context_by_symbol=context_by_symbol,
            candidates=candidates,
            drop_ledger=drop_ledger,
            watchlist_limit=watchlist_limit,
            prep_candidates=prep_candidates,
        )
        if prep_candidates:
            print(
                "[PREP][SEED] "
                f"session={session_label} prep_symbols={len(prep_candidates)} seeded={prep_seeded_count} "
                f"invalidated={prep_invalidated_count}"
            )
            if prep_seeded_count == 0:
                print("[PREP][SEED] status=NO_SEED reason=prep_candidates_invalidated_or_unusable")
        elif prep_mode_seed_enabled:
            if not symbols:
                print("[PREP][SEED] status=NO_SEED reason=raw_scanner_universe_empty")
            else:
                print("[PREP][SEED] status=NO_SEED reason=no_prep_artifacts")
        if not watchlist_contexts and prep_candidates:
            print(
                "[PREP][HARD_FAIL] PRE watchlist empty after prep seeding "
                f"prep_symbols={len(prep_candidates)} invalidated={prep_invalidated_count}"
            )

        for context in watchlist_contexts:
            context.setdefault("prep_seeded", False)
            context.setdefault("live_confirmation_pending", False)
            context.setdefault("promotion_reason", "LIVE_SCAN")
            context.setdefault("watchlist_source", "LIVE_SCAN")
            context.setdefault("rvol_discovery", context.get("scanner_rvol"))
            context.setdefault("rvol_phase", context.get("scanner_rvol"))
            context.setdefault("phase_volume_ratio", None)

        if selector is None:
            watchlist_contexts = _rank_candidates(watchlist_contexts)

        print("[SCANNER][STAGE] enrich")
        watchlist_symbols = [context["symbol"] for context in watchlist_contexts]
        print(
            f"WATCHLIST_K_SELECTED (K={len(watchlist_symbols)}): {watchlist_symbols}"
        )
        for context in watchlist_contexts:
            symbol = str(context.get("symbol") or "")
            metric = ranking_metric_by_symbol.get(symbol)
            rationale_log = _format_rationale_for_log(
                metric.selection_rationale if metric is not None else {}
            )
            print(
                "[ROSS][WATCHLIST][ACCEPT] "
                f"symbol={symbol} reason={context.get('promotion_reason') or 'LIVE_SCAN'} rationale={rationale_log}"
            )
        if event_collector is not None:
            event_collector.emit(
                event_type="WATCHLIST_K_SELECTED",
                source="Scanner",
                payload={
                    "watchlist_k": watchlist_symbols,
                    "K": watchlist_limit,
                    "policy_name": resolved_policy.policy_name,
                },
            )
            event_collector.emit(
                event_type="SCANNER_WATCHLIST_K_READY",
                source="Scanner",
                payload={
                    "watchlist_k": watchlist_symbols,
                    "K": watchlist_limit,
                    "policy_name": resolved_policy.policy_name,
                },
            )
        missing_watchlist_news_symbols = [symbol for symbol in watchlist_symbols if symbol not in news_by_symbol]
        news_symbol_metadata = _news_symbol_metadata_for_contexts(watchlist_contexts)
        if missing_watchlist_news_symbols and allow_news and _runtime_bound_reached("pre_watchlist_news"):
            news_skip_status = "news_skipped_runtime_deadline"
            allow_news = False
        if missing_watchlist_news_symbols and allow_news:
            fetched_news, news_diag = _enrich_news_context(
                missing_watchlist_news_symbols,
                provider_source,
                symbol_metadata_by_symbol=news_symbol_metadata,
                **({"news_maintenance": news_maintenance} if news_maintenance is not None else {}),
                **({"cache_only": True} if run_mode == RunMode.PAPER else {}),
            )
            news_by_symbol = _merge_news_contexts(fetched_news, news_by_symbol)
            news_diag = _with_news_status_index(news_diag, news_by_symbol)
        elif not allow_news:
            news_by_symbol = {}
            news_diag = _disabled_news_diagnostics(
                news_enabled=news_enabled,
                run_mode=run_mode,
                explicit_mock=explicit_mock,
                symbols=watchlist_symbols,
                status_override=news_skip_status,
            )
        else:
            news_diag = _with_news_status_index(news_diag, news_by_symbol)
        diagnostics["news"] = {
            "news_degraded": news_diag.news_degraded,
            "news_gate_bypassed": news_diag.news_gate_bypassed,
            "rss_sources": news_diag.rss_sources,
            "rss_failures": news_diag.rss_failures,
            "rss_failure_summary": news_diag.rss_failure_summary,
            "rss_failure_reason": news_diag.failure_reason,
            "news_skipped": not allow_news,
            "provider_status": news_diag.provider_status,
            "result_status_counts": dict(news_diag.result_status_counts),
            "symbols_by_status": dict(news_diag.symbols_by_status),
            "provider_disabled": news_diag.provider_status == "provider_disabled",
            "provider_unavailable": news_diag.provider_status == "provider_unavailable",
            "provider_request_failure": news_diag.provider_status == "provider_request_failure",
            "no_recent_news_count": int(news_diag.result_status_counts.get("no_recent_news", 0)),
            "news_present_non_qualifying_count": int(news_diag.result_status_counts.get("news_present_non_qualifying", 0)),
            "confirmed_catalyst_count": int(news_diag.result_status_counts.get("catalyst_confirmed", 0)),
            "queried_source_tiers": dict(news_diag.tier_source_counts),
            "queried_source_count": sum(int(count) for count in news_diag.tier_source_counts.values()),
            "fast_tier_source_count": int(news_diag.tier_source_counts.get("fast", 0)),
            "extended_tier_source_count": int(news_diag.tier_source_counts.get("extended", 0)),
            "fast_tier_match_count": int(news_diag.tier_match_counts.get("fast", 0)),
            "extended_tier_match_count": int(news_diag.tier_match_counts.get("extended", 0)),
            "extended_fallback_requested": bool(news_diag.extended_fallback_requested),
            "extended_fallback_symbol_count": int(news_diag.extended_fallback_symbol_count),
            "ticker_token_match_count": int(news_diag.ticker_token_match_count),
            "company_name_match_count": int(news_diag.company_name_match_count),
            "description_summary_match_count": int(news_diag.description_summary_match_count),
            "qualifying_headline_count": int(news_diag.qualifying_headline_count),
            "non_qualifying_headline_count": int(news_diag.non_qualifying_headline_count),
            "max_entries_per_symbol": int(news_diag.max_entries_per_symbol),
            "total_news_budget_seconds": float(news_diag.total_news_budget_seconds),
            "news_elapsed_seconds": float(news_diag.news_elapsed_seconds),
            "news_budget_exhausted": bool(news_diag.news_budget_exhausted),
            "fast_budget_seconds": float(news_diag.fast_budget_seconds),
            "extended_budget_seconds": float(news_diag.extended_budget_seconds),
            "extended_budget_reserved_seconds": float(news_diag.extended_budget_reserved_seconds),
            "fast_budget_exhausted": bool(news_diag.fast_budget_exhausted),
            "extended_budget_exhausted": bool(news_diag.extended_budget_exhausted),
            "fast_sources_attempted_count": int(news_diag.fast_sources_attempted_count),
            "extended_sources_attempted_count": int(news_diag.extended_sources_attempted_count),
            "sources_skipped_due_to_budget_count": int(news_diag.sources_skipped_due_to_budget_count),
            "symbols_unresolved_at_budget_exhaustion": list(news_diag.symbols_unresolved_at_budget_exhaustion),
            "news_source_mode": news_diag.news_source_mode,
            "cache_state": news_diag.cache_state,
            "cache_hits_by_symbol": dict(news_diag.cache_hits_by_symbol),
            "cache_hit_symbols": list(news_diag.cache_hit_symbols),
            "stale_cache_miss_symbols": list(news_diag.stale_cache_miss_symbols),
            "cache_miss_symbols": list(news_diag.cache_miss_symbols),
            "prep_reuse_symbols": list(news_diag.prep_reuse_symbols),
            "prep_stale_symbols": list(news_diag.prep_stale_symbols),
            "refresh_requested_count": int(news_diag.refresh_requested_count),
            "refresh_symbols": list(news_diag.refresh_symbols),
            "source_provenance_by_symbol": dict(news_diag.source_provenance_by_symbol),
            "match_types_by_symbol": dict(news_diag.match_types_by_symbol),
            "reliability_by_symbol": dict(news_diag.reliability_by_symbol),
            "heat_by_symbol": dict(news_diag.heat_by_symbol),
            "velocity_by_symbol": dict(news_diag.velocity_by_symbol),
            "evidence_count_by_symbol": dict(news_diag.evidence_count_by_symbol),
            "freshest_evidence_age_seconds_by_symbol": dict(news_diag.freshest_evidence_age_seconds_by_symbol),
            "cache_read_failed": bool(news_diag.cache_read_failed),
            "cache_write_failed": bool(news_diag.cache_write_failed),
            "news_intelligence_diagnostics": dict(news_diag.news_intelligence_diagnostics),
        }
        if news_diag.news_degraded:
            for context in watchlist_contexts:
                flags = context.get("data_quality_flags", [])
                if "NEWS_DELAYED" not in flags:
                    flags.append("NEWS_DELAYED")

        symbol_contexts: dict[str, SymbolContext] = {}
        for context in watchlist_contexts:
            symbol = str(context.get("symbol") or "")
            if not symbol:
                continue
            symbol_context = build_symbol_context(
                symbol,
                session_label=str(context.get("session") or session_label),
                base_context=context,
                news_context=news_by_symbol.get(symbol, {}),
            )
            symbol_contexts[symbol] = symbol_context
            _RUNTIME_CONTEXT_REGISTRY.refresh_if_needed(symbol_context)

        print("[SCANNER][STAGE] print")
        fast_rows = _build_fast_rows(watchlist_contexts, news_by_symbol)
        focus_limit = limits["focus_limit"]
        focus_contexts = _select_ross_focus_contexts(
            watchlist_contexts, news_by_symbol, thresholds, run_mode=run_mode,
            news_enabled=news_enabled, validation_override_active=validation_override_active,
            catalyst_decision=catalyst_decision, session_label=session_label,
            symbol_contexts=symbol_contexts, focus_limit=focus_limit,
        )
        if (run_mode == RunMode.READ_ONLY and resolved_policy.policy_name == "ROSS_MOMENTUM"
                and resolved_policy.ranking_intent == request.ranking_intent == "ROSS_MOMENTUM_STOCK_SELECTION"):
            from src.strategies.ross_momentum.policy.contextual_selection import emit_snapshot
            emit_snapshot(evaluated_contexts, watchlist_contexts, focus_contexts, news_by_symbol,
                          mode=run_mode.value, policy=request.policy_name, cycle=_SCAN_CYCLE_COUNT,
                          drop_ledger=drop_ledger,
                          strategy=str(request.strategy_name).strip().lower(), mock=explicit_mock)
        focus_summary = _focus_summary_counts(watchlist_contexts, focus_contexts)
        print(
            "[ROSS][FOCUS][SUMMARY] "
            + " ".join(f"{key}={value}" for key, value in focus_summary.items())
        )
        deep_rows = _build_deep_rows(focus_contexts, news_by_symbol)

        if not deep_rows and watchlist_contexts:
            focus_drop_reasons = Counter(
                str(context.get("focus_drop_reason") or "")
                for context in watchlist_contexts
                if context.get("focus_drop_reason")
            )
            print(
                "[SCANNER][FOCUS_EMPTY] "
                f"blocked_by_focus_rvol={focus_drop_reasons.get('DROP_RVOL_FOCUS', 0)} "
                f"blocked_by_spread={focus_drop_reasons.get('DROP_SPREAD', 0) + focus_drop_reasons.get('DROP_MISSING_SPREAD', 0)} "
                f"blocked_by_float={focus_drop_reasons.get('DROP_FLOAT_MAX', 0) + focus_drop_reasons.get('DROP_FLOAT_MISSING', 0)} "
                f"blocked_by_news={sum(focus_drop_reasons[key] for key in _CATALYST_FOCUS_DROPS)} "
                f"blocked_by_data_quality={focus_drop_reasons.get('DROP_MISSING_BID_ASK', 0) + focus_drop_reasons.get('DROP_MISSING_PRICE', 0) + focus_drop_reasons.get('DROP_MISSING_RVOL', 0) + focus_drop_reasons.get('DROP_STALE_MARKET_DATA', 0)}"
            )

        exclusion_counts = Counter(drop_ledger.values())
        drop_summary = dict(exclusion_counts)
        diagnostics["drop_ledger_summary"] = drop_summary
        gate_outcome_summary = _gate_outcome_summary(watchlist_contexts)
        true_gate_pass_count = gate_outcome_summary["true_gate_pass_count"]
        backfill_count = gate_outcome_summary["backfill_count"]
        seeded_count = gate_outcome_summary["seeded_count"]
        degraded_fallback_survivor_count = gate_outcome_summary["degraded_fallback_survivor_count"]
        focus_eligible_count = gate_outcome_summary["focus_eligible_count"]
        execution_eligible_count = gate_outcome_summary["execution_eligible_count"]
        all_backfilled = gate_outcome_summary["all_backfilled"]
        qualification_dead = bool(
            true_gate_pass_count == 0
            and enrich_summary.get("reference_ok", 0) == 0
            and enrich_summary.get("pct_ready", 0) == 0
            and focus_eligible_count == 0
        )
        scanner_operational = not qualification_dead
        _apply_non_operational_backfill_markers(
            watchlist_contexts,
            qualification_dead=qualification_dead,
        )
        gate_outcome_summary["scanner_operational"] = scanner_operational
        gate_outcome_summary["qualification_dead"] = qualification_dead
        diagnostics["gate_outcome_summary"] = gate_outcome_summary
        print(
            "[SCANNER][SUMMARY] "
            f"session={session_label} candidates={len(symbols)} survivors={len(watchlist_contexts)} "
            f"watchlist={len(watchlist_contexts)} true_gate_pass_count={true_gate_pass_count} "
            f"degraded_fallback_survivor_count={degraded_fallback_survivor_count} "
            f"backfill_count={backfill_count} seeded_count={seeded_count} focus_eligible_count={focus_eligible_count} "
            f"execution_eligible_count={execution_eligible_count} scanner_operational={scanner_operational} "
            f"qualification_dead={qualification_dead} "
            f"all_backfilled={all_backfilled} drop_reasons={drop_summary}"
        )

        watchlist_symbols = [context["symbol"] for context in watchlist_contexts]
        focus_symbols = [row.symbol for row in deep_rows]
        scanner_contract = _scanner_contract_view(
            top_n_symbols=symbols,
            watchlist_contexts=watchlist_contexts,
            focus_symbols=focus_symbols,
            requested_top_n=requested_top_n,
        )
        live_watchlist_symbols = list(scanner_contract["live_scanner_watchlist_k_symbols"])
        prep_context_watchlist_symbols = list(scanner_contract["prep_context_watchlist_symbols"])
        float_discovery_proof = _finalize_float_discovery_proof(float_discovery_proof, drop_ledger)
        float_focus_diagnostics = _float_focus_failure_diagnostics(
            evaluated_contexts=evaluated_contexts,
            watchlist_contexts=watchlist_contexts,
            focus_symbols=focus_symbols,
            drop_ledger=drop_ledger,
        )
        diagnostics["float_discovery"] = dict(float_discovery_proof)
        diagnostics["float_focus_diagnostics"] = dict(float_focus_diagnostics)
        print(
            "[FLOAT][DISCOVERY_PROOF] "
            f"requested={float_discovery_proof['float_discovery_requested_count']} "
            f"success={float_discovery_proof['float_discovery_success_count']} "
            f"failed={float_discovery_proof['float_discovery_failed_count']} "
            f"cache_hits={float_discovery_proof['float_discovery_cache_hit_count']} "
            f"rehydrated={float_discovery_proof['float_discovery_same_cycle_rehydrated_count']} "
            f"unknown_after={float_discovery_proof['float_unknown_after_bounded_discovery_count']}"
        )
        print(
            "[SCANNER][FOCUS_EMPTY_REASON] "
            f"reason={float_focus_diagnostics['focus_empty_explanation']} "
            f"focus_count={len(focus_symbols)}"
        )

        flow = diagnostics.get("scanner_flow", {})
        raw_count = int(flow.get("raw_broker_count", len(symbols)))
        broker_zero = raw_count == 0
        local_gating_eliminated_all = raw_count > 0 and len(watchlist_symbols) == 0
        print("[SCANNER][RAW_ZERO]")
        print(f"provider={flow.get('provider', provider_source)}")
        print(f"broker_returned_zero={broker_zero}")
        print(f"instrument={flow.get('instrument', request.instrument)}")
        print(f"location={flow.get('location', request.location_code)}")
        print(f"scanCode={flow.get('scanCode', request.ibkr_scan_code)}")
        print(f"effective_location_code={flow.get('effective_location_code', flow.get('location', request.location_code))}")
        print(f"effective_scan_code={flow.get('effective_scan_code', flow.get('scanCode', request.ibkr_scan_code))}")
        print(f"retry_attempts={flow.get('retry_attempts', 0)}")
        print(f"retry_exhausted={flow.get('retry_exhausted', False)}")
        print(f"returned_rows={flow.get('returned_rows', raw_count)}")
        print(f"requested_top_n={flow.get('requested_top_n', request.requested_top_n)}")
        print(f"broker_rows_requested={flow.get('broker_rows_requested', limits['resolved_symbol_limit'])}")
        print(f"effective_internal_processing_limit={flow.get('effective_internal_processing_limit', limits['resolved_symbol_limit'])}")
        print(f"translation_or_truncation_occurred={bool(flow.get('translation_applied') or flow.get('truncation_applied'))}")
        print(f"local_gating_applied={raw_count > 0}")
        print(f"local_gating_eliminated_all={local_gating_eliminated_all}")
        if local_gating_eliminated_all:
            print(f"drop_reasons={drop_summary}")
        print(f"raw_broker_count={raw_count}")
        print(f"candidate_count_entering_gates={len(symbols)}")
        print(f"survivor_count_after_gates={len(watchlist_contexts)}")
        print(f"watchlist_count={len(watchlist_symbols)}")
        print(f"live_watchlist_count={len(live_watchlist_symbols)}")
        print(f"prep_context_watchlist_count={len(prep_context_watchlist_symbols)}")
        print(f"focus_count={len(focus_symbols)}")
        print(f"[SCANNER_OK] topn_count={raw_count}")
        print(f"[WATCHLIST_OK] size={len(watchlist_symbols)}")
        if len(candidates) > 0 and len(watchlist_symbols) == 0:
            print("[WATCHLIST][CRITICAL_FAILURE] reason=ALL_SYMBOLS_REJECTED_POST_SCANNER action_required=true")
        if raw_count > 0 and after_gates_symbols and not watchlist_symbols:
            elimination_path = {
                "after_gates_symbols": after_gates_symbols,
                "drop_reasons": drop_summary,
                "session": normalized_session,
            }
            print(f"[SCANNER][HARD_DIAGNOSTIC] watchlist=0 scanner_kept={len(after_gates_symbols)} elimination_path={elimination_path}")
            diagnostics["watchlist_hard_diagnostic"] = elimination_path

        contract_valid = bool(scanner_contract["contract_valid"])
        print("[SCANNER][CONTRACT]")
        print(f"top_n={scanner_contract['top_n']}")
        print(f"watchlist_k={scanner_contract['watchlist_k']}")
        print(f"focus_m={scanner_contract['focus_m']}")
        print(f"restored_watchlist_count={scanner_contract['restored_watchlist_count']}")
        print(f"prep_context_watchlist_count={len(prep_context_watchlist_symbols)}")
        print(f"contract_valid={contract_valid}")
        diagnostics["scanner_contract"] = scanner_contract
        diagnostics["watchlist_contract_partition"] = {
            "top_n_symbols": list(scanner_contract["top_n_symbols"]),
            "live_scanner_watchlist_k_symbols": live_watchlist_symbols,
            "prep_context_watchlist_symbols": prep_context_watchlist_symbols,
            "restored_watchlist_symbols": list(scanner_contract["restored_watchlist_symbols"]),
        }

        raw_zero_payload = {
            "provider": flow.get("provider", provider_source),
            "broker_returned_zero": broker_zero,
            "instrument": flow.get("instrument", request.instrument),
            "location": flow.get("location", request.location_code),
            "scanCode": flow.get("scanCode", request.ibkr_scan_code),
            "effective_location_code": flow.get("effective_location_code", flow.get("location", request.location_code)),
            "effective_scan_code": flow.get("effective_scan_code", flow.get("scanCode", request.ibkr_scan_code)),
            "retry_attempts": int(flow.get("retry_attempts", 0) or 0),
            "retry_exhausted": bool(flow.get("retry_exhausted", False)),
            "returned_rows": int(flow.get("returned_rows", raw_count) or 0),
            "requested_top_n": flow.get("requested_top_n", request.requested_top_n),
            "broker_rows_requested": flow.get("broker_rows_requested", limits["resolved_symbol_limit"]),
            "effective_internal_processing_limit": flow.get("effective_internal_processing_limit", limits["resolved_symbol_limit"]),
            "translation_or_truncation_occurred": bool(flow.get("translation_applied") or flow.get("truncation_applied")),
            "local_gating_applied": raw_count > 0,
            "local_gating_eliminated_all": local_gating_eliminated_all,
            "raw_broker_count": raw_count,
            "candidate_count_entering_gates": len(symbols),
            "survivor_count_after_gates": len(watchlist_contexts),
            "watchlist_count": len(watchlist_symbols),
            "live_watchlist_count": len(live_watchlist_symbols),
            "prep_context_watchlist_count": len(prep_context_watchlist_symbols),
            "focus_count": len(focus_symbols),
            "drop_reasons": drop_summary if (local_gating_eliminated_all or drop_summary) else {},
        }
        diagnostics["raw_zero_attribution"] = raw_zero_payload
        if not contract_valid:
            diagnostics["scanner_contract_invalid"] = True

        previous_watch = set(daily_state.watchlist_k.keys())
        previous_focus = set(daily_state.focus_m.keys())
        current_watch = set(watchlist_symbols)
        current_focus = set(focus_symbols)

        watch_context_by_symbol = {ctx.get("symbol"): ctx for ctx in watchlist_contexts}
        for symbol in watchlist_symbols:
            symbol_state = daily_state.top_universe.get(symbol)
            if symbol_state is None:
                continue
            symbol_state.watch_pass_reasons = ["FILTER_PASS"]
            watch_ctx = watch_context_by_symbol.get(symbol) or {}
            reason = watch_ctx.get("promotion_reason") if isinstance(watch_ctx, dict) else None
            if reason:
                symbol_state.watch_pass_reasons = [reason]
            symbol_state.last_evaluated_cycle = _SCAN_CYCLE_COUNT
            symbol_state.evaluation_stale_after_cycle = _SCAN_CYCLE_COUNT + 5
            symbol_state.rejection_reason = None
            symbol_state.float_class = _classify_float(float_cache.get(symbol))
            if symbol not in previous_watch:
                promote_reason = symbol_state.watch_pass_reasons[0] if symbol_state.watch_pass_reasons else "FILTER_PASS"
                print(f"[ROSS][WATCHLIST][STATE] symbol={symbol} state=NEW reason={promote_reason}")
                print(f"[ROSS][PROMOTE] symbol={symbol} from=TOP_UNIVERSE to=WATCHLIST_K reason={promote_reason}")
            else:
                persist_reason = symbol_state.watch_pass_reasons[0] if symbol_state.watch_pass_reasons else "FILTER_PASS"
                print(f"[ROSS][WATCHLIST][STATE] symbol={symbol} state=CONTINUING reason={persist_reason}")
                print(f"[ROSS][PERSIST] symbol={symbol} list=WATCHLIST_K reason={persist_reason}")
            daily_state.watchlist_k[symbol] = symbol_state
            daily_state.rejected_tracked.pop(symbol, None)

        for symbol in list(daily_state.watchlist_k.keys()):
            if symbol not in current_watch:
                state = daily_state.watchlist_k.pop(symbol)
                if symbol in current_focus:
                    continue
                reason = drop_ledger.get(symbol, "RANK_DECAY")
                print(f"[ROSS][WATCHLIST][STATE] symbol={symbol} state=DROPPED reason={reason}")
                print(f"[ROSS][DROP] symbol={symbol} list=WATCHLIST_K reason={reason}")
                state.rejection_reason = _ross_reason_from_drop(reason) if reason.startswith("DROP_") else reason
                state.rejection_stale_after_cycle = _SCAN_CYCLE_COUNT + 6
                daily_state.rejected_tracked[symbol] = state

        for symbol in focus_symbols:
            symbol_state = daily_state.top_universe.get(symbol)
            if symbol_state is None:
                continue
            symbol_state.focus_ready_reasons = ["FOCUS_FILTERS_PASS"]
            symbol_state.last_evaluated_cycle = _SCAN_CYCLE_COUNT
            symbol_state.evaluation_stale_after_cycle = _SCAN_CYCLE_COUNT + 3
            if symbol not in previous_focus:
                print(f"[ROSS][PROMOTE] symbol={symbol} from=WATCHLIST_K to=FOCUS_M reason=SETUP_READY")
            else:
                print(f"[ROSS][PERSIST] symbol={symbol} list=FOCUS_M reason=SETUP_STILL_VALID")
            daily_state.focus_m[symbol] = symbol_state

        for symbol in list(daily_state.focus_m.keys()):
            if symbol not in current_focus:
                daily_state.focus_m.pop(symbol, None)
                if symbol in current_watch:
                    print(f"[ROSS][DEMOTE] symbol={symbol} from=FOCUS_M to=WATCHLIST_K reason=FOCUS_GATES")

        for symbol, reason in drop_ledger.items():
            state = daily_state.top_universe.get(symbol)
            if state is None:
                continue
            mapped = _ross_reason_from_drop(reason)
            state.rejection_reason = mapped
            state.rejection_stale_after_cycle = _SCAN_CYCLE_COUNT + 8
            state.last_evaluated_cycle = _SCAN_CYCLE_COUNT
            daily_state.rejected_tracked[symbol] = state
            if symbol not in current_watch:
                print(f"[ROSS][REJECT] symbol={symbol} reason={mapped}")

        real_focus_symbols = list(daily_state.focus_m.keys())
        if focus_symbols != real_focus_symbols:
            print(
                "[SCANNER][FOCUS_RECONCILE] "
                f"printed={focus_symbols} real={real_focus_symbols} action=use_real_focus_list"
            )
            focus_symbols = real_focus_symbols

        watchlist_hash = _watchlist_hash(watchlist_symbols, focus_symbols)
        watchlist_changed = watchlist_hash != _WATCHLIST_HASH
        print(
            "[SCANNER][DROP_SUMMARY] "
            f"topn={len(symbols)} evaluated={len(evaluated_contexts)} "
            f"dropped={len(drop_ledger)} reasons={drop_summary}"
        )
        candidate_metrics: List[CandidateMetrics] = []
        scanner_candidates: List[ScannerCandidate] = []
        for context in evaluated_contexts:
            symbol = context.get("symbol")
            news_context = news_by_symbol.get(symbol, {})
            scanner_candidates.append(
                _scanner_candidate_from_context(context, drop_reason=drop_ledger.get(symbol))
            )
            candidate_metrics.append(
                _candidate_from_context(
                    context,
                    news_context,
                    thresholds,
                    drop_reason=drop_ledger.get(symbol),
                    timestamp_utc=utc_now.isoformat(),
                    catalyst_present_override=catalyst_override,
                    session_label_override=session_override,
                )
            )
        if session_override == "":
            candidate_metrics = [
                replace(candidate, session_label=None)
                for candidate in candidate_metrics
            ]
        candidate_lookup = {candidate.symbol: candidate for candidate in candidate_metrics}
        watchlist_metrics = [
            candidate_lookup[symbol]
            for symbol in live_watchlist_symbols
            if symbol in candidate_lookup
        ]
        focus_metrics = [
            replace(
                candidate_lookup[symbol],
                selection_rationale=_candidate_selection_rationale(
                    candidate_lookup[symbol],
                    thresholds,
                    focus_stage=True,
                ),
            )
            for symbol in focus_symbols
            if symbol in candidate_lookup
        ]
        if _should_print_watchlist(
            watchlist_changed=watchlist_changed,
            session_label=session_label,
            cycle_count=_SCAN_CYCLE_COUNT,
        ):
            _print_watchlist_and_focus(
                watchlist_metrics,
                focus_metrics,
                session_label=session_label,
            )
            _LAST_PRINT_CYCLE = _SCAN_CYCLE_COUNT
        _WATCHLIST_HASH = watchlist_hash
        _LAST_SESSION_LABEL = session_label
        _log_ross_lists(daily_state)
        logger.info(
            f"[SCANNER][RESULT] broker_rows={len(symbols)} "
            f"watchlist_k={len(watchlist_symbols)} focus_m={len(focus_symbols)}"
        )

        watchlist_dir = Path("output/watchlists")
        watchlist_dir.mkdir(parents=True, exist_ok=True)
        ts = utc_now.strftime("%Y%m%d_%H%M%S_UTC")
        file_path = watchlist_dir / f"watchlist_RossMomentum_{ts}.txt"
        watchlist_empty_reason = None
        if not watchlist_contexts:
            if not symbols:
                watchlist_empty_reason = "EMPTY_UNIVERSE"
            elif not candidates:
                watchlist_empty_reason = "NO_GATED_SURVIVORS"
            else:
                watchlist_empty_reason = "NO_WATCHLIST_SELECTED"
        header_lines = [
            f"# session={session_label}",
            f"# provider={provider_source}",
            f"# provider_fallback_reason={fallback_reason or 'none'}",
            "# subscription="
            f"instrument={request.instrument} "
            f"locationCode={request.location_code} "
            f"scanCode={request.ibkr_scan_code} "
            f"numberOfRows={request.requested_top_n} "
            f"abovePrice={request.above_price} "
            f"belowPrice={request.below_price}",
            f"# requested_top_n={request.requested_top_n} returned_top_n={len(symbols)}",
            f"# policy_source={policy_source}",
            f"# policy_name={resolved_policy.policy_name}",
            f"# ranking_intent={request.ranking_intent}",
            f"# candidates_count={len(symbols)}",
            f"# gated_count={len(candidates)}",
            f"# watchlist_count={len(watchlist_contexts)}",
            f"# watchlist_k={len(watchlist_symbols)} focus_m={len(focus_symbols)}",
            f"# drop_reasons={dict(exclusion_counts)}",
        ]
        if watchlist_empty_reason:
            header_lines.append(f"# watchlist_empty_reason={watchlist_empty_reason}")
        file_path.write_text(
            "\n".join(header_lines + [""] + format_fast_view_lines(fast_rows)) + "\n",
            encoding="utf-8",
        )
        date_prefix = utc_now.strftime("%Y%m%d_")
        for existing in watchlist_dir.glob(f"watchlist_RossMomentum_{date_prefix}*"):
            if existing == file_path:
                continue
            try:
                existing.unlink()
            except OSError:
                continue

    finally:
        if disconnect_provider is None:
            disconnect_provider = False
        if disconnect_provider and provider is not None:
            provider.disconnect()

    observed_data = _observed_market_data_summary(evaluated_contexts)
    data_quality_mode = observed_data["mode"]
    diagnostics["market_data_observations"] = observed_data
    diagnostics["data_quality_mode"] = data_quality_mode
    diagnostics["strategy_policy_hook"] = {"data_quality_mode": data_quality_mode}
    print(f"[DATA_QUALITY][OBSERVED] requested={market_data_type} mode={data_quality_mode} "
          f"returned_type_counts={observed_data['returned_type_counts']}")
    new_symbols = sorted(set(watchlist_symbols) - _PREV_WATCHLIST)
    continuing_symbols = sorted(set(watchlist_symbols) & _PREV_WATCHLIST)
    dropped_symbols = sorted(_PREV_WATCHLIST - set(watchlist_symbols))
    # Canonical accounting:
    # TopN = raw scanner symbols returned by provider.
    # GatedSurvivors = symbols that passed discovery gates into the watchlist selection pool.
    # WATCHLIST_K = final selected watchlist after ranking/capping.
    # FOCUS_M = final focus set after focus gates/capping.
    print_scanner_contract(
        topn_count=len(symbols),
        survivors_count=len(watchlist_contexts),
        watchlist_k=watchlist_symbols,
        focus_m=focus_symbols,
        drop_summary=drop_summary,
        new_symbols=new_symbols,
        continuing_symbols=continuing_symbols,
        dropped_symbols=dropped_symbols,
    )
    _PREV_WATCHLIST.clear()
    _PREV_WATCHLIST.update(watchlist_symbols)

    data_quality_counts: Dict[str, int] = {}
    for row in fast_rows:
        for flag in list(row.data_quality_flags or []):
            data_quality_counts[flag] = data_quality_counts.get(flag, 0) + 1
    for reason in drop_ledger.values():
        if reason.startswith("DROP_MD"):
            data_quality_counts[reason] = data_quality_counts.get(reason, 0) + 1

    broker_returned_zero = bool(raw_zero_payload.get("broker_returned_zero", False))
    raw_broker_count = int(raw_zero_payload.get("raw_broker_count", len(raw_symbols)))
    watchlist_count = len(watchlist_symbols)
    cacheable = not (broker_returned_zero or raw_broker_count == 0)
    _finalize_runtime_bound()
    live_watchlist_symbol_set = set(live_watchlist_symbols)
    live_fast_rows = [
        row
        for row in fast_rows
        if str(row.symbol or "").strip().upper() in live_watchlist_symbol_set
    ]

    _LAST_SCANNER_PAYLOAD = {
        "scanner_version": SCANNER_VERSION,
        "scanner_git_sha": SCANNER_GIT_SHA,
        "timestamp_utc": utc_now.isoformat(),
        "universe_top_n": universe_top_n,
        "symbols": list(live_watchlist_symbols),
        "top_n_symbols": list(scanner_contract["top_n_symbols"]),
        "watchlist": list(live_watchlist_symbols),
        "live_scanner_watchlist_k_symbols": live_watchlist_symbols,
        "prep_context_watchlist_symbols": prep_context_watchlist_symbols,
        "restored_watchlist_symbols": list(scanner_contract["restored_watchlist_symbols"]),
        "watchlist_context_symbols": watchlist_symbols,
        "watchlist_rows": live_fast_rows,
        "watchlist_context_rows": fast_rows,
        "focus_rows": deep_rows,
        "drop_ledger": drop_ledger,
        "watchlist_k": watchlist_metrics,
        "focus_m": focus_metrics,
        "watchlist_k_symbols": list(live_watchlist_symbols),
        "focus_m_symbols": focus_symbols,
        "ross_watchlist_reassessment": {
            "schema": "ross_scan_shortlist_v1", "session": session_label,
            "date": utc_now.date().isoformat(), "thresholds": thresholds,
            "contexts": deepcopy([ctx for ctx in watchlist_contexts
                                   if ctx.get("symbol") in live_watchlist_symbols]),
            "float_cache": deepcopy(float_cache), "focus_limit": focus_limit,
            "policy": resolved_policy,
            "request_cache": _shortlist_request_cache(market_data_client, live_watchlist_symbols),
        } if news_maintenance is not None and provider_source == "IBKR" else None,
        "ross_top_universe_symbols": sorted(daily_state.top_universe.keys()),
        "ross_rejected_tracked_symbols": sorted(daily_state.rejected_tracked.keys()),
        "ross_daily_state": {
            "trading_day": daily_state.trading_day,
            "top_universe": {k: asdict(v) for k, v in daily_state.top_universe.items()},
            "watchlist_k": {k: asdict(v) for k, v in daily_state.watchlist_k.items()},
            "focus_m": {k: asdict(v) for k, v in daily_state.focus_m.items()},
            "rejected_tracked": {k: asdict(v) for k, v in daily_state.rejected_tracked.items()},
        },
        "candidates": scanner_candidates,
        "candidate_metrics": candidate_metrics,
        "scanner_result": ScannerResult(
            top_n_symbols=symbols,
            candidates=candidate_metrics,
            watchlist_k=watchlist_metrics,
            focus_m=focus_metrics,
            drops_by_reason=drop_summary,
            new_symbols=new_symbols,
            continuing_symbols=continuing_symbols,
            dropped_symbols=dropped_symbols,
        ),
        "topn_count": len(symbols),
        "survivors_count": len(watchlist_contexts),
        "new_symbols": new_symbols,
        "continuing_symbols": continuing_symbols,
        "dropped_symbols": dropped_symbols,
        "drop_reason_summary": drop_summary,
        "data_quality_by_symbol": {
            row.symbol: list(row.data_quality_flags or []) for row in fast_rows
        },
        "data_quality_counts": data_quality_counts,
        "broker_returned_zero": broker_returned_zero,
        "raw_broker_count": raw_broker_count,
        "watchlist_count": watchlist_count,
        "live_watchlist_count": len(live_watchlist_symbols),
        "prep_context_watchlist_count": len(prep_context_watchlist_symbols),
        "watchlist_context_count": len(watchlist_symbols),
        "float_discovery": dict(float_discovery_proof),
        "float_focus_diagnostics": dict(float_focus_diagnostics),
        **float_discovery_proof,
        "cacheable": cacheable,
        "data_quality_mode": data_quality_mode,
        "strategy_policy_hook": {"data_quality_mode": data_quality_mode},
        "scanner_operational": scanner_operational,
        "qualification_dead": qualification_dead,
        "diagnostics": diagnostics,
        "symbol_context_registry": {
            symbol: symbol_contexts[symbol]
            for symbol in sorted(symbol_contexts.keys())
        },
    }
    _emit_watchlist_pipeline_exit("SUCCESS")
    return dict(_LAST_SCANNER_PAYLOAD)



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scanner runner")
    parser.add_argument("--mode", default="READ_ONLY")
    parser.add_argument("--cycles", type=int, default=1)
    args = parser.parse_args()

    payload = {}
    for _ in range(args.cycles):
        payload = run_scanner_cycle(mode=args.mode)

    print("\n[SCANNER] Standalone scan complete")
    print(f"[SCANNER] Version: {payload.get('scanner_version')}")
    print(f"[SCANNER] Timestamp (UTC): {payload.get('timestamp_utc')}")
    print(f"[SCANNER] Watchlist size: {len(payload.get('watchlist', []))}")

    diagnostics = payload.get("diagnostics", {})
    news_diag = diagnostics.get("news", {})
    if news_diag:
        print(
            "[SCANNER][NEWS] RSS failures "
            f"{news_diag.get('rss_failures')}/{news_diag.get('rss_sources')} "
            f"reason={news_diag.get('rss_failure_reason')}"
        )
        print(f"[SCANNER][NEWS] RSS failure summary: {news_diag.get('rss_failure_summary')}")
        print(f"[SCANNER][NEWS] News gate bypassed: {news_diag.get('news_gate_bypassed')}")

    drop_ledger = payload.get("drop_ledger", {})
    if drop_ledger:
        print("\n[SCANNER][DROP_LEDGER]")
        for symbol, reason in sorted(drop_ledger.items()):
            print(f" - {symbol}: {reason}")

    print_fast_view(payload.get("watchlist_rows", []))
    print_deep_view(payload.get("focus_rows", []))
