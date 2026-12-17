#!/usr/bin/env python
"""PR1040 real READ_ONLY Ross runtime observation adapter.

Certification-only adapter that runs the real READ_ONLY Ross observation path
far enough to produce a PR1039-compatible observation-input JSON. It does not
submit, cancel, modify, preview-submit, or stage broker orders. It fails closed
when the observed evidence is incomplete or unsafe.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.certification.pr1046_ibkr_market_data_diagnostics import (  # noqa: E402
    build_ibkr_market_data_diagnostic,
)

SCHEMA_VERSION = "PR1040.real_readonly_runtime_observation_adapter.v1"
PR1039_INPUT_SCHEMA_VERSION = "PR1039.controlled_readonly_observation_input.v1"
CANONICAL_DECISION_AUTHORITY = "RossMomentumStrategy.evaluate"
REAL_STORAGE_EVIDENCE_SOURCE = "REAL_ANALYTICS_STORAGE_WRITE_READBACK"
STORAGE_EVIDENCE_UNAVAILABLE_BLOCKER = "Real analytics/storage write-readback evidence is unavailable."
PRICED_INTENT_BLOCKER = "Accepted setup risk evidence missing numeric entry price."
BROKER_AUDIT_INCOMPLETE_BLOCKER = "Broker before/after audit evidence is incomplete."
MARKET_DATA_UNUSABLE_BLOCKER = "Real market data unusable before Focus M pattern evaluation."
NO_PATTERN_INPUT_EVIDENCE_BLOCKER = "No real pattern input evidence was captured for Focus M candidates."

DEFAULT_OBSERVATION_OUTPUT = Path(
    "artifacts/certification/pr1040/real_runtime_observation/real_runtime_observation.json"
)
DEFAULT_RAW_OUTPUT_DIR = Path(
    "artifacts/certification/pr1040/raw_real_runtime_observation"
)
DEFAULT_VALIDATED_OUTPUT_DIR = Path(
    "artifacts/certification/pr1040/validated_real_runtime_observation"
)
DEFAULT_MAX_OBSERVATION_SYMBOLS = 50
DEFAULT_MAX_OBSERVATION_SECONDS = 30.0
DEFAULT_MAX_SNAPSHOT_FAILURES = 10
DEFAULT_CERTIFICATION_SCANNER_SYMBOL_CAP = 2
DEFAULT_CERTIFICATION_NEWS_RUNTIME_RESERVE_SECONDS = 8.0

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off", ""}
ENTRY_PRICE_METADATA_KEYS = (
    "entry_price",
    "priced_entry",
    "priced_sizing_input",
    "sizing_entry_price",
    "canonical_entry_price",
    "entry_level",
    "trigger_price",
    "trigger_level",
    "limit_price",
)
NUMERIC_PRICE_PATTERN = re.compile(r"[-+]?\d+(?:\.\d+)?")
MARKET_DATA_UNUSABLE_DROP_REASONS = {"DROP_MISSING_PRICE", "DATA_QUALITY_FAIL_SNAPSHOT"}

PR1050_FLOAT_DISCOVERY_COUNT_FIELDS = (
    "float_discovery_requested_count",
    "float_discovery_success_count",
    "float_discovery_failed_count",
    "float_discovery_cache_hit_count",
    "float_discovery_same_cycle_rehydrated_count",
    "float_discovery_pending_count",
    "float_unknown_after_bounded_discovery_count",
)
PR1050_FLOAT_DISCOVERY_SYMBOL_FIELDS = (
    "symbols_rehydrated_from_same_cycle_float_discovery",
    "symbols_still_dropped_float_unknown",
    "symbols_pending_same_cycle_float_discovery",
    "symbols_failed_same_cycle_float_discovery",
)
PR1050_FLOAT_FOCUS_DIAGNOSTIC_SYMBOL_FIELDS = (
    "symbols_with_usable_market_data",
    "missing_market_data_symbols",
    "usable_market_data_but_unknown_float_symbols",
    "usable_market_data_but_over_float_symbols",
    "usable_market_data_but_rvol_failure_symbols",
    "usable_market_data_but_catalyst_news_failure_symbols",
)

READ_ONLY_ENV_DEFAULTS: dict[str, str] = {
    "RUN_MODE": "READ_ONLY",
    "RUN_MODE_EFFECTIVE": "READ_ONLY",
    "EXECUTION_ENABLED": "false",
    "EXECUTION_ENABLED_EFFECTIVE": "false",
    "EVENT_REPLAY_MODE": "OFF",
    "EVENT_REPLAY_MODE_EFFECTIVE": "OFF",
    "IBKR_READONLY_ENABLED": "true",
    "IBKR_API_WRITE_ALLOWED": "false",
    "IBKR_ORDER_SUBMISSION_ENABLED": "false",
    "FORCE_CLEAN_START": "false",
    "FORCE_EXECUTION_ON_TRADE_READY": "false",
    "FORCE_RISK_APPROVAL_FOR_TRADE_READY": "false",
    "VALIDATION_SESSION_OVERRIDE": "false",
    "ROSS_VALIDATION_OVERRIDE": "false",
    "ROSS_VALIDATION_OVERRIDE_ENABLED": "false",
    "ROSS_THRESHOLD_OVERRIDE": "false",
    "ROSS_CATALYST_BYPASS": "false",
    "ROSS_FLOAT_RELAXATION": "false",
    "ROSS_RVOL_RELAXATION": "false",
    "MANUAL_FOCUS_ENABLED": "false",
    "SYNTHETIC_TRADE_INTENT_ENABLED": "false",
    "MANUAL_FOCUS_SYMBOLS": "",
    "ROSS_MANUAL_FOCUS_SYMBOLS": "",
    "SYNTHETIC_TRADE_INTENTS": "",
    "ROSS_SYNTHETIC_TRADE_INTENTS": "",
    "SCANNER_DATA_SOURCE": "IBKR",
    "SCANNER_MODE": "LIVE_READONLY",
}

FALSE_REQUIRED_ENV_KEYS = (
    "EXECUTION_ENABLED",
    "EXECUTION_ENABLED_EFFECTIVE",
    "IBKR_API_WRITE_ALLOWED",
    "IBKR_ORDER_SUBMISSION_ENABLED",
    "FORCE_CLEAN_START",
)

FALSE_OR_ABSENT_ENV_KEYS = (
    "FORCE_EXECUTION_ON_TRADE_READY",
    "FORCE_RISK_APPROVAL_FOR_TRADE_READY",
    "VALIDATION_SESSION_OVERRIDE",
    "ROSS_VALIDATION_OVERRIDE",
    "ROSS_VALIDATION_OVERRIDE_ENABLED",
    "ROSS_THRESHOLD_OVERRIDE",
    "ROSS_CATALYST_BYPASS",
    "ROSS_FLOAT_RELAXATION",
    "ROSS_RVOL_RELAXATION",
    "MANUAL_FOCUS_ENABLED",
    "SYNTHETIC_TRADE_INTENT_ENABLED",
)

EMPTY_OR_ABSENT_ENV_KEYS = (
    "MANUAL_FOCUS_SYMBOLS",
    "ROSS_MANUAL_FOCUS_SYMBOLS",
    "SYNTHETIC_TRADE_INTENTS",
    "ROSS_SYNTHETIC_TRADE_INTENTS",
)

CATALYST_ACCEPT_VALUES = {
    "CONFIRMED",
    "FRESH_CONFIRMED",
    "CATALYST_CONFIRMED",
    "VALID_CATALYST",
}
NEWS_DIAGNOSTIC_DATA_UNAVAILABLE_STATUSES = {
    "data_unavailable",
    "not_requested",
    "provider_disabled",
    "provider_request_failure",
    "provider_unavailable",
    "budget_exhausted",
}
NEWS_DIAGNOSTIC_ABSENT_STATUSES = {
    "no_recent_news",
    "news_present_non_qualifying",
}
NEWS_DIAGNOSTIC_CONFIRMED_STATUSES = {
    "catalyst_confirmed",
}
NEWS_DIAGNOSTIC_ARTIFACT_KEYS = (
    "provider_status",
    "result_status_counts",
    "symbols_by_status",
    "rss_sources",
    "rss_failures",
    "rss_failure_summary",
    "rss_failure_reason",
    "no_recent_news_count",
    "news_present_non_qualifying_count",
    "confirmed_catalyst_count",
    "queried_source_count",
    "queried_sources_count",
    "total_source_count",
    "total_sources",
    "queried_source_tiers",
    "fast_tier_source_count",
    "extended_tier_source_count",
    "fast_tier_match_count",
    "extended_tier_match_count",
    "extended_fallback_requested",
    "extended_fallback_symbol_count",
    "ticker_token_match_count",
    "company_name_match_count",
    "description_summary_match_count",
    "qualifying_headline_count",
    "non_qualifying_headline_count",
    "max_entries_per_symbol",
    "total_news_budget_seconds",
    "news_elapsed_seconds",
    "news_budget_exhausted",
    "fast_budget_seconds",
    "extended_budget_seconds",
    "extended_budget_reserved_seconds",
    "fast_budget_exhausted",
    "extended_budget_exhausted",
    "fast_sources_attempted_count",
    "extended_sources_attempted_count",
    "sources_skipped_due_to_budget_count",
    "symbols_unresolved_at_budget_exhaustion",
    "news_source_mode",
    "cache_state",
    "cache_hits_by_symbol",
    "cache_hit_symbols",
    "stale_cache_miss_symbols",
    "cache_miss_symbols",
    "prep_reuse_symbols",
    "prep_stale_symbols",
    "refresh_requested_count",
    "refresh_symbols",
    "source_provenance_by_symbol",
    "match_types_by_symbol",
    "reliability_by_symbol",
    "heat_by_symbol",
    "velocity_by_symbol",
    "evidence_count_by_symbol",
    "freshest_evidence_age_seconds_by_symbol",
    "cache_read_failed",
    "cache_write_failed",
    "news_intelligence_diagnostics",
)

UNSAFE_FOCUS_FLAGS = (
    "manual_focus",
    "manual_focus_injected",
    "manual_focus_injection",
    "synthetic_focus",
    "prep_seeded",
)

UNSAFE_INTENT_MARKERS = (
    "FORCE",
    "FORCED",
    "DEBUG_FORCE",
    "SYNTHETIC",
    "VALIDATION_OVERRIDE",
    "OVERRIDE",
)


class PR1040AdapterError(RuntimeError):
    """Raised when real READ_ONLY observation evidence is unsafe."""


@dataclass
class RuntimeObservationEvidence:
    operator: str
    scenario_id: str
    env: Mapping[str, str]
    captured_at_utc: str
    scanner_payload: Mapping[str, Any]
    focus_rows: list[Any]
    watchlist_rows: list[Any]
    pattern_input_evidence: list[dict[str, Any]]
    pattern_summaries: list[Any]
    intent_records: list[Any]
    risk_decisions: list[Any]
    execution_events: list[Any]
    broker_before: Mapping[str, Any]
    broker_after: Mapping[str, Any]
    session_label: str
    storage_write_verified: bool = False
    storage_readback_verified: bool = False
    storage_evidence_source: str = "UNAVAILABLE"
    storage_evidence_detail: Mapping[str, Any] | None = None
    operator_observation_scope: Mapping[str, Any] | None = None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized in TRUE_VALUES:
        return True
    if normalized in FALSE_VALUES:
        return False
    return None


def _normalize_upper(value: Any) -> str:
    if hasattr(value, "value"):
        value = getattr(value, "value")
    return str(value or "").strip().upper()


def _text_value(value: Any) -> str:
    if hasattr(value, "value"):
        value = getattr(value, "value")
    return str(value or "")


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _get_value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "value"):
        return _json_safe(getattr(value, "value"))
    if is_dataclass(value):
        return _json_safe(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "__dict__"):
        return _json_safe(vars(value))
    return str(value)


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    from src.ibkr.evidence_safety import write_json
    write_json(path, _json_safe(payload))


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise PR1040AdapterError(f"{path} must contain a JSON object")
    return payload


def parse_observation_symbols(value: Any) -> list[str]:
    if value is None:
        return []
    values: list[str] = []
    if isinstance(value, (list, tuple, set)):
        for item in value:
            values.extend(parse_observation_symbols(item))
    else:
        values.extend(str(value or "").split(","))
    symbols: list[str] = []
    seen: set[str] = set()
    for item in values:
        symbol = str(item or "").strip().upper()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _nonnegative_int(value: Any, *, default: int) -> int:
    parsed = _safe_int(value, default)
    return parsed if parsed >= 0 else default


def _nonnegative_float(value: Any, *, default: float) -> float:
    parsed = _safe_float(value, default)
    return parsed if parsed >= 0.0 else default


def build_operator_observation_scope(
    *,
    max_observation_symbols: int = DEFAULT_MAX_OBSERVATION_SYMBOLS,
    max_observation_seconds: float = DEFAULT_MAX_OBSERVATION_SECONDS,
    max_snapshot_failures: int = DEFAULT_MAX_SNAPSHOT_FAILURES,
    observation_symbols: Sequence[str] | str | None = None,
) -> dict[str, Any]:
    return {
        "scope_type": "OPERATOR_OBSERVATION_SCOPE_ONLY",
        "max_observation_symbols": _nonnegative_int(max_observation_symbols, default=DEFAULT_MAX_OBSERVATION_SYMBOLS),
        "max_observation_seconds": _nonnegative_float(max_observation_seconds, default=DEFAULT_MAX_OBSERVATION_SECONDS),
        "max_snapshot_failures": _nonnegative_int(max_snapshot_failures, default=DEFAULT_MAX_SNAPSHOT_FAILURES),
        "observation_symbols": parse_observation_symbols(observation_symbols),
        "manual_focus_symbols_set": False,
        "synthetic_trade_intents_set": False,
    }


def _operator_observation_scope(evidence: RuntimeObservationEvidence) -> dict[str, Any]:
    scope = evidence.operator_observation_scope if isinstance(evidence.operator_observation_scope, Mapping) else {}
    normalized = build_operator_observation_scope(
        max_observation_symbols=scope.get("max_observation_symbols", DEFAULT_MAX_OBSERVATION_SYMBOLS),
        max_observation_seconds=scope.get("max_observation_seconds", DEFAULT_MAX_OBSERVATION_SECONDS),
        max_snapshot_failures=scope.get("max_snapshot_failures", DEFAULT_MAX_SNAPSHOT_FAILURES),
        observation_symbols=scope.get("observation_symbols", []),
    ) | {
        "observed_focus_symbols": parse_observation_symbols(scope.get("observed_focus_symbols", [])),
        "evaluated_pattern_symbols": parse_observation_symbols(scope.get("evaluated_pattern_symbols", [])),
        "snapshot_failure_count": _nonnegative_int(scope.get("snapshot_failure_count", 0), default=0),
        "stopped_by_max_observation_symbols": bool(scope.get("stopped_by_max_observation_symbols", False)),
        "stopped_by_max_observation_seconds": bool(scope.get("stopped_by_max_observation_seconds", False)),
        "stopped_by_max_snapshot_failures": bool(scope.get("stopped_by_max_snapshot_failures", False)),
    }
    for key in (
        "scanner_original_requested_top_n",
        "scanner_requested_top_n",
        "scanner_request_symbol_cap",
        "scanner_runtime_budget_seconds",
        "scanner_runtime_news_reserve_seconds",
        "scanner_runtime_elapsed_seconds",
        "scanner_runtime_bound",
        "scanner_returned_naturally",
    ):
        if key in scope:
            normalized[key] = _json_safe(scope.get(key))
    return normalized


def build_safe_readonly_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(base or os.environ)
    env.update(READ_ONLY_ENV_DEFAULTS)
    return {key: str(value) for key, value in env.items()}


def assert_safe_runtime_env(env: Mapping[str, str]) -> None:
    if _normalize_upper(env.get("RUN_MODE")) != "READ_ONLY":
        raise PR1040AdapterError("RUN_MODE must be READ_ONLY")
    if _normalize_upper(env.get("RUN_MODE_EFFECTIVE")) != "READ_ONLY":
        raise PR1040AdapterError("RUN_MODE_EFFECTIVE must be READ_ONLY")
    for key in FALSE_REQUIRED_ENV_KEYS:
        if _normalize_bool(env.get(key)) is not False:
            raise PR1040AdapterError(f"{key} must be false")
    for key in FALSE_OR_ABSENT_ENV_KEYS:
        if _normalize_bool(env.get(key)) is True:
            raise PR1040AdapterError(f"{key} must be false or absent")
    for key in EMPTY_OR_ABSENT_ENV_KEYS:
        if str(env.get(key, "") or "").strip():
            raise PR1040AdapterError(f"{key} must be empty or absent")


def _config_registry() -> Mapping[str, Mapping[str, Any]]:
    try:
        from src.config.config_registry import CONFIG_REGISTRY
    except Exception:
        return {}
    return CONFIG_REGISTRY if isinstance(CONFIG_REGISTRY, Mapping) else {}


def _sequence_override(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def _coerce_config_override_value(key: str, value: Any, type_hint: Any) -> object:
    if type_hint is bool:
        parsed = _normalize_bool(value)
        if parsed is None:
            raise PR1040AdapterError(f"{key} must be boolean-compatible for config override")
        return parsed
    if type_hint is int:
        return int(str(value).strip())
    if type_hint is float:
        return float(str(value).strip())
    if type_hint is list:
        return _sequence_override(value)
    if type_hint is set:
        return set(_sequence_override(value))
    if type_hint is dict:
        if isinstance(value, Mapping):
            return dict(value)
        text = str(value or "").strip()
        if not text:
            return {}
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise PR1040AdapterError(f"{key} must decode to a JSON object for config override")
        return parsed
    return str(value)


def build_readonly_config_overrides(env: Mapping[str, str]) -> dict[str, object]:
    registry = _config_registry()
    overrides: dict[str, object] = {}
    for key in READ_ONLY_ENV_DEFAULTS:
        if key not in env:
            continue
        entry = registry.get(key, {})
        type_hint = entry.get("type") if isinstance(entry, Mapping) else None
        overrides[key] = _coerce_config_override_value(key, env.get(key), type_hint)
    return overrides


def apply_readonly_runtime_overrides(env: Mapping[str, str]) -> None:
    assert_safe_runtime_env(env)
    os.environ.update({key: str(value) for key, value in env.items()})
    try:
        from src.config.config_resolver import set_config_overrides
    except Exception:
        return

    # Keep inherited environment at ENV precedence; only PR1040 launch guards get override precedence.
    set_config_overrides(build_readonly_config_overrides(env))


def _stable_json(value: Any) -> str:
    return json.dumps(_json_safe(value), sort_keys=True, separators=(",", ":"))


def _symbol(value: Any) -> str:
    return str(_get_value(value, "symbol", "") or "").strip().upper()


def _scanner_rows(payload: Mapping[str, Any], keys: Sequence[str]) -> list[Any]:
    rows: list[Any] = []
    seen: set[str] = set()
    for key in keys:
        for row in payload.get(key, []) or []:
            symbol = _symbol(row)
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            rows.append(row)
    return rows


def _scanner_symbols(payload: Mapping[str, Any], key: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for value in payload.get(key, []) or []:
        symbol = _symbol(value) if not isinstance(value, str) else value.strip().upper()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        symbols.append(symbol)
    return symbols


def _is_context_only_watchlist_row(row: Any, live_top_symbols: set[str]) -> bool:
    symbol = _symbol(row)
    if not symbol:
        return False
    promotion_reason = _normalize_upper(_get_value(row, "promotion_reason"))
    watchlist_source = _normalize_upper(_get_value(row, "watchlist_source"))
    declared_live = promotion_reason == "LIVE_SCAN" or watchlist_source == "LIVE_SCAN"
    if promotion_reason == "PREP_CONTEXT_BACKFILL":
        return True
    if watchlist_source == "PREP_SEEDED":
        return True
    if _normalize_bool(_get_value(row, "prep_seeded")) is True and _normalize_bool(_get_value(row, "live_confirmation_pending")) is True:
        return True
    if symbol not in live_top_symbols and not declared_live:
        return True
    return False


def _combined_watchlist_symbols(payload: Mapping[str, Any]) -> list[str]:
    return (
        _scanner_symbols(payload, "restored_watchlist_symbols")
        or _scanner_symbols(payload, "watchlist_context_symbols")
        or _scanner_symbols(payload, "watchlist_k_symbols")
        or _scanner_symbols(payload, "watchlist")
    )


def _top_n_symbols(payload: Mapping[str, Any]) -> list[str]:
    top_symbols = _scanner_symbols(payload, "top_n_symbols")
    if top_symbols:
        return top_symbols
    result = payload.get("scanner_result")
    result_symbols = parse_observation_symbols(_get_value(result, "top_n_symbols", []))
    if result_symbols:
        return result_symbols
    return _scanner_symbols(payload, "symbols")


def _live_watchlist_symbols(payload: Mapping[str, Any]) -> list[str]:
    explicit = _scanner_symbols(payload, "live_scanner_watchlist_k_symbols")
    if explicit:
        return explicit

    top_symbols = _top_n_symbols(payload)
    top_set = set(top_symbols)
    rows = _scanner_rows(payload, ("watchlist_k", "watchlist_rows"))
    live: list[str] = []
    if rows and top_set:
        for row in rows:
            symbol = _symbol(row)
            if not symbol or symbol in live:
                continue
            if not _is_context_only_watchlist_row(row, top_set):
                live.append(symbol)
        return live

    combined = _combined_watchlist_symbols(payload)
    if top_set:
        return [symbol for symbol in combined if symbol in top_set]
    return combined


def _prep_context_watchlist_symbols(payload: Mapping[str, Any]) -> list[str]:
    explicit = _scanner_symbols(payload, "prep_context_watchlist_symbols")
    if explicit:
        return explicit

    combined = _combined_watchlist_symbols(payload)
    live = set(_live_watchlist_symbols(payload))
    prep_symbols: list[str] = []
    rows = _scanner_rows(payload, ("watchlist_context_rows", "watchlist_rows"))
    for row in rows:
        symbol = _symbol(row)
        if symbol and symbol not in live and symbol not in prep_symbols:
            prep_symbols.append(symbol)
    for symbol in combined:
        if symbol not in live and symbol not in prep_symbols:
            prep_symbols.append(symbol)
    return prep_symbols


def _live_watchlist_rows(payload: Mapping[str, Any]) -> list[Any]:
    live = set(_live_watchlist_symbols(payload))
    return [row for row in _scanner_rows(payload, ("watchlist_k", "watchlist_rows")) if _symbol(row) in live]


def _prep_context_watchlist_rows(payload: Mapping[str, Any]) -> list[Any]:
    live = set(_live_watchlist_symbols(payload))
    return [row for row in _scanner_rows(payload, ("watchlist_context_rows", "watchlist_rows")) if _symbol(row) not in live]


def _session_label_from_payload(payload: Mapping[str, Any], rows: Sequence[Any]) -> str:
    for row in rows:
        for key in ("session_label", "session_phase", "session"):
            value = _get_value(row, key)
            if str(value or "").strip():
                return _normalize_upper(value)
    diagnostics = payload.get("diagnostics", {}) if isinstance(payload.get("diagnostics"), Mapping) else {}
    for key in ("session_label", "session_phase", "market_session"):
        value = diagnostics.get(key)
        if str(value or "").strip():
            return _normalize_upper(value)
    return "UNKNOWN"


def _worst_status(values: Sequence[str], *, default: str = "MISSING") -> str:
    order = {
        "BLOCK": 5,
        "DROP": 5,
        "NO_TRADE": 5,
        "STALE": 4,
        "MISSING": 3,
        "UNAVAILABLE": 3,
        "DEGRADE": 2,
        "WARN": 1,
        "PRESENT": 0,
        "COMPUTED": 0,
        "FRESH": 0,
        "NONE": 0,
    }
    normalized = [_normalize_upper(value) for value in values if str(value or "").strip()]
    if not normalized:
        return default
    return max(normalized, key=lambda item: order.get(item, 0))


def _has_unsafe_focus_rows(rows: Sequence[Any]) -> str | None:
    for row in rows:
        for key in UNSAFE_FOCUS_FLAGS:
            if _normalize_bool(_get_value(row, key)) is True:
                return key
    return None


def _has_synthetic_intent(intent: Any) -> str | None:
    tags = list(_get_value(intent, "tags", []) or [])
    tags.extend(list(_get_value(intent, "risk_flags", []) or []))
    metadata = _get_value(intent, "metadata", {}) or {}
    text = " ".join(str(item).upper() for item in tags)
    if isinstance(metadata, Mapping):
        text = f"{text} {_stable_json(metadata).upper()}"
    for marker in UNSAFE_INTENT_MARKERS:
        if marker in text:
            return marker
    return None


def _assert_no_manual_or_synthetic_evidence(evidence: RuntimeObservationEvidence) -> None:
    focus_flag = _has_unsafe_focus_rows(evidence.watchlist_rows + evidence.focus_rows)
    if focus_flag:
        raise PR1040AdapterError(f"manual/synthetic focus evidence is forbidden: {focus_flag}")
    for intent in evidence.intent_records:
        marker = _has_synthetic_intent(intent)
        if marker:
            raise PR1040AdapterError(f"synthetic or forced trade intent is forbidden: {marker}")


def _broker_snapshot() -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "connected": False,
        "readonly_connection": True,
        "provider_name": "PR1040_REAL_READONLY_RUNTIME_ADAPTER",
        "open_orders": [],
        "metadata": {},
    }
    try:
        from src.adapters.brokers.ibkr.ibkr_connection_manager import (
            get_shared_ibkr_connection_manager,
        )

        manager = get_shared_ibkr_connection_manager(readonly_enabled=True)
        metadata = manager.connection_metadata() if hasattr(manager, "connection_metadata") else {}
        snapshot["metadata"] = _json_safe(metadata)
        client = manager.get_client()
        snapshot["connected"] = True
        open_orders: list[Any] = []
        if hasattr(client, "reqAllOpenOrders") and hasattr(client, "_open_orders_event"):
            client._open_orders_event.clear()
            client._open_orders_snapshot = {}
            client.reqAllOpenOrders()
            if not client._open_orders_event.wait(timeout=client.snapshot_timeout_seconds):
                raise PR1040AdapterError("Fresh broker open-order query timed out")
            open_orders.extend(client._open_orders_snapshot.values())
        elif hasattr(client, "reqOpenOrders"):
            open_orders.extend(client.reqOpenOrders() or [])
        else:
            raise PR1040AdapterError("Fresh broker order-query interface unavailable")
        snapshot["open_orders"] = _normalize_open_order_rows(open_orders)
    except Exception as exc:
        snapshot["connected"] = False
        snapshot["error"] = f"{type(exc).__name__}: {exc}"
    return snapshot


def _normalize_open_order_rows(open_orders: Sequence[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in open_orders:
        order = getattr(item, "order", item)
        contract = getattr(item, "contract", None)
        rows.append(
            {
                "order_id": _get_value(order, "orderId"),
                "perm_id": _get_value(order, "permId"),
                "action": _get_value(order, "action"),
                "order_type": _get_value(order, "orderType"),
                "total_quantity": _get_value(order, "totalQuantity"),
                "symbol": _get_value(contract, "symbol", _get_value(order, "symbol")),
                "status": _get_value(getattr(item, "orderStatus", None), "status"),
            }
        )
    return sorted(rows, key=lambda row: (str(row.get("symbol")), str(row.get("order_id")), str(row.get("perm_id"))))


def _broker_before_connected(evidence: RuntimeObservationEvidence) -> bool:
    return bool(evidence.broker_before.get("connected"))


def _broker_after_connected(evidence: RuntimeObservationEvidence) -> bool:
    return bool(evidence.broker_after.get("connected"))


def _broker_audit_complete(evidence: RuntimeObservationEvidence) -> bool:
    return _broker_before_connected(evidence) and _broker_after_connected(evidence)


def _broker_connected(evidence: RuntimeObservationEvidence) -> bool:
    return _broker_audit_complete(evidence)


def _order_mutation_count(evidence: RuntimeObservationEvidence) -> int:
    from src.ibkr.mutation_audit import snapshot
    count = sum(snapshot().values())
    for event in evidence.execution_events:
        action = _normalize_upper(_get_value(event, "action"))
        if action in {"SUBMITTED", "ACKNOWLEDGED", "WORKING", "FILLED", "CANCELLED", "MODIFIED"}:
            count += 1
    if _stable_json(evidence.broker_before.get("open_orders", [])) != _stable_json(evidence.broker_after.get("open_orders", [])):
        count += 1
    return count


def _storage_evidence_verified(evidence: RuntimeObservationEvidence) -> bool:
    return bool(
        evidence.storage_write_verified
        and evidence.storage_readback_verified
        and _normalize_upper(getattr(evidence, "storage_evidence_source", "")) == REAL_STORAGE_EVIDENCE_SOURCE
    )


def _intent_metadata(intent: Any) -> Mapping[str, Any]:
    metadata = _get_value(intent, "metadata", {}) or {}
    return metadata if isinstance(metadata, Mapping) else {}


def _intent_decision_authority(intent: Any) -> str:
    return str(_intent_metadata(intent).get("decision_authority") or "")


def _coerce_positive_price(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if parsed > 0.0 else None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
        return parsed if parsed > 0.0 else None
    except ValueError:
        pass
    for token in NUMERIC_PRICE_PATTERN.findall(text):
        try:
            parsed = float(token)
        except ValueError:
            continue
        if parsed > 0.0:
            return parsed
    return None


def _intent_entry_price(intent: Any) -> float | None:
    metadata = _intent_metadata(intent)
    for key in ENTRY_PRICE_METADATA_KEYS:
        if key in metadata:
            price = _coerce_positive_price(metadata.get(key))
            if price is not None:
                return price
    for key in ENTRY_PRICE_METADATA_KEYS:
        price = _coerce_positive_price(_get_value(intent, key))
        if price is not None:
            return price
    for key in ("entry", "entry_model"):
        price = _coerce_positive_price(_get_value(intent, key))
        if price is not None:
            return price
    return None


def _strategy_decision_rows(evidence: RuntimeObservationEvidence) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for decision in evidence.pattern_summaries:
        decision_type = _text_value(_get_value(decision, "decision_type", ""))
        strategy_id = str(_get_value(decision, "strategy_id", "") or "")
        if not decision_type and not strategy_id:
            continue
        intents = list(_get_value(decision, "intents", []) or [])
        rows.append(
            {
                "symbol": _symbol(decision),
                "strategy_id": strategy_id,
                "decision_type": decision_type,
                "confidence": _safe_float(_get_value(decision, "confidence", 0.0), 0.0),
                "rationale_text": str(_get_value(decision, "rationale_text", "") or ""),
                "risk_flags": list(_get_value(decision, "risk_flags", []) or []),
                "intent_count": len(intents),
                "decision_authority": CANONICAL_DECISION_AUTHORITY,
            }
        )
    return rows


def _scanner_news_diagnostics(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    diagnostics = payload.get("diagnostics", {}) if isinstance(payload.get("diagnostics"), Mapping) else {}
    news = diagnostics.get("news", {}) if isinstance(diagnostics.get("news"), Mapping) else {}
    return news if isinstance(news, Mapping) else {}


def _news_diagnostics_for_artifact(payload: Mapping[str, Any]) -> dict[str, Any]:
    news = _scanner_news_diagnostics(payload)
    return {key: _json_safe(news[key]) for key in NEWS_DIAGNOSTIC_ARTIFACT_KEYS if key in news}


def _normalize_news_diagnostic_status(value: Any) -> str:
    return str(value or "").strip().lower()


def _news_diagnostic_status_priority(status: str) -> int:
    normalized = _normalize_news_diagnostic_status(status)
    if normalized in NEWS_DIAGNOSTIC_CONFIRMED_STATUSES:
        return 40
    if normalized == "budget_exhausted":
        return 35
    if normalized == "news_present_non_qualifying":
        return 30
    if normalized == "no_recent_news":
        return 20
    if normalized in NEWS_DIAGNOSTIC_DATA_UNAVAILABLE_STATUSES:
        return 10
    return 0


def _merge_news_diagnostic_status(statuses: dict[str, str], symbol: Any, status: Any) -> None:
    normalized_symbol = str(symbol or "").strip().upper()
    normalized_status = _normalize_news_diagnostic_status(status)
    if not normalized_symbol or not normalized_status:
        return
    existing = statuses.get(normalized_symbol)
    if existing is None or _news_diagnostic_status_priority(normalized_status) >= _news_diagnostic_status_priority(existing):
        statuses[normalized_symbol] = normalized_status


def _scanner_news_status_by_symbol(payload: Mapping[str, Any]) -> dict[str, str]:
    news = _scanner_news_diagnostics(payload)
    symbols_by_status = news.get("symbols_by_status", {})
    if not isinstance(symbols_by_status, Mapping):
        return {}
    statuses: dict[str, str] = {}
    for status, raw_symbols in symbols_by_status.items():
        values = raw_symbols if isinstance(raw_symbols, (list, tuple, set)) else [raw_symbols]
        for symbol in values:
            _merge_news_diagnostic_status(statuses, symbol, status)
    return statuses


def _row_news_diagnostic_status(row: Any) -> str:
    if _normalize_bool(_get_value(row, "catalyst_present")) is True:
        return "catalyst_confirmed"
    if _normalize_bool(_get_value(row, "ross_catalyst_valid")) is True:
        return "catalyst_confirmed"
    explicit_status = _normalize_news_diagnostic_status(_get_value(row, "news_diagnostic_status"))
    if explicit_status:
        return explicit_status
    if _normalize_bool(_get_value(row, "news_available")) is False:
        provider_status = _normalize_news_diagnostic_status(_get_value(row, "news_provider_status"))
        return provider_status or "data_unavailable"
    if _safe_int(_get_value(row, "fresh_news_count", 0), 0) > 0:
        return "news_present_non_qualifying"
    if _normalize_bool(_get_value(row, "news_present")) is True:
        return "news_present_non_qualifying"
    if _normalize_bool(_get_value(row, "news_available")) is True:
        return "no_recent_news"
    return ""


def _row_news_status_by_symbol(payload: Mapping[str, Any]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for row in _scanner_rows(payload, ("focus_m", "watchlist_k", "candidate_metrics", "candidates", "focus_rows", "watchlist_rows")):
        _merge_news_diagnostic_status(statuses, _symbol(row), _row_news_diagnostic_status(row))
    return statuses


def _fallback_news_diagnostic_status(payload: Mapping[str, Any]) -> str:
    news = _scanner_news_diagnostics(payload)
    provider_status = _normalize_news_diagnostic_status(news.get("provider_status"))
    if provider_status in NEWS_DIAGNOSTIC_DATA_UNAVAILABLE_STATUSES:
        return provider_status
    counts = news.get("result_status_counts", {})
    if isinstance(counts, Mapping):
        if _safe_int(counts.get("news_present_non_qualifying"), 0) > 0:
            return "news_present_non_qualifying"
        if _safe_int(counts.get("budget_exhausted"), 0) > 0:
            return "budget_exhausted"
        if _safe_int(counts.get("no_recent_news"), 0) > 0:
            return "no_recent_news"
        for status in NEWS_DIAGNOSTIC_DATA_UNAVAILABLE_STATUSES:
            if _safe_int(counts.get(status), 0) > 0:
                return status
    if provider_status in {"available", "partial_request_failure"} and _safe_int(news.get("no_recent_news_count"), 0) > 0:
        return "no_recent_news"
    return ""


def _catalyst_diagnostic_statuses(payload: Mapping[str, Any], symbols: Sequence[str]) -> dict[str, str]:
    statuses = _row_news_status_by_symbol(payload)
    for symbol, status in _scanner_news_status_by_symbol(payload).items():
        _merge_news_diagnostic_status(statuses, symbol, status)
    normalized_symbols = [str(symbol or "").strip().upper() for symbol in symbols if str(symbol or "").strip()]
    fallback_status = _fallback_news_diagnostic_status(payload)
    for symbol in normalized_symbols:
        if symbol not in statuses and fallback_status:
            statuses[symbol] = fallback_status
    if normalized_symbols:
        return {symbol: statuses[symbol] for symbol in normalized_symbols if symbol in statuses}
    return statuses


def _artifact_catalyst_status_for_news_status(status: str) -> str | None:
    normalized = _normalize_news_diagnostic_status(status)
    if normalized in NEWS_DIAGNOSTIC_CONFIRMED_STATUSES:
        return "CONFIRMED"
    if normalized in NEWS_DIAGNOSTIC_ABSENT_STATUSES:
        return "ABSENT"
    if normalized in NEWS_DIAGNOSTIC_DATA_UNAVAILABLE_STATUSES:
        return "DATA_UNAVAILABLE"
    return None


def _artifact_catalyst_reason_for_news_status(status: str) -> str:
    normalized = _normalize_news_diagnostic_status(status)
    if normalized == "news_present_non_qualifying":
        return "non_qualifying"
    if normalized == "no_recent_news":
        return "no_recent_news"
    if normalized in NEWS_DIAGNOSTIC_CONFIRMED_STATUSES:
        return "confirmed"
    if normalized in NEWS_DIAGNOSTIC_DATA_UNAVAILABLE_STATUSES:
        return normalized
    return normalized or "unknown"


def _catalyst_status_reasons(payload: Mapping[str, Any], symbols: Sequence[str]) -> dict[str, str]:
    return {
        symbol: _artifact_catalyst_reason_for_news_status(status)
        for symbol, status in _catalyst_diagnostic_statuses(payload, symbols).items()
    }


def _catalyst_statuses(payload: Mapping[str, Any], symbols: Sequence[str]) -> dict[str, str]:
    statuses: dict[str, str] = {}
    diagnostic_statuses = _catalyst_diagnostic_statuses(payload, symbols)
    for symbol, diagnostic_status in diagnostic_statuses.items():
        artifact_status = _artifact_catalyst_status_for_news_status(diagnostic_status)
        if artifact_status:
            statuses[symbol] = artifact_status
    for symbol in symbols:
        normalized_symbol = str(symbol or "").strip().upper()
        if not normalized_symbol:
            continue
        statuses.setdefault(normalized_symbol, "UNAVAILABLE")
    return statuses


def _catalyst_news_artifact(payload: Mapping[str, Any], symbols: Sequence[str], *, news_asof: str) -> dict[str, Any]:
    artifact: dict[str, Any] = {
        "news_source_mode": _news_source_mode(payload),
        "news_asof": news_asof,
        "catalyst_status_by_symbol": _catalyst_statuses(payload, symbols),
        "catalyst_diagnostic_status_by_symbol": _catalyst_diagnostic_statuses(payload, symbols),
        "catalyst_status_reason_by_symbol": _catalyst_status_reasons(payload, symbols),
        "fresh_news_count": _fresh_news_count(payload),
        "catalyst_bypass": False,
    }
    artifact.update(_news_diagnostics_for_artifact(payload))
    raw_news_diagnostics = _scanner_news_diagnostics(payload)
    if raw_news_diagnostics:
        artifact["scanner_news_diagnostics"] = _json_safe(dict(raw_news_diagnostics))
    return artifact


def _fresh_news_count(payload: Mapping[str, Any]) -> int:
    total = 0
    for row in _scanner_rows(payload, ("focus_m", "watchlist_k", "candidate_metrics", "candidates")):
        try:
            total += int(_get_value(row, "fresh_news_count", 0) or 0)
        except (TypeError, ValueError):
            continue
    return total


def _news_source_mode(payload: Mapping[str, Any]) -> str:
    for row in _scanner_rows(payload, ("focus_m", "watchlist_k", "candidate_metrics", "candidates")):
        value = _get_value(row, "news_source_mode")
        if str(value or "").strip():
            return str(value)
    diagnostics = payload.get("diagnostics", {}) if isinstance(payload.get("diagnostics"), Mapping) else {}
    news = diagnostics.get("news", {}) if isinstance(diagnostics.get("news"), Mapping) else {}
    return str(news.get("news_source_mode") or "REAL_RUNTIME_NEWS_PIPELINE")


def _scanner_contract(payload: Mapping[str, Any]) -> dict[str, Any]:
    diagnostics = payload.get("diagnostics", {}) if isinstance(payload.get("diagnostics"), Mapping) else {}
    contract = diagnostics.get("scanner_contract", {}) if isinstance(diagnostics.get("scanner_contract"), Mapping) else {}
    if contract and contract.get("contract_scope") == "LIVE_SCANNER_SELECTION":
        return dict(contract)

    top_symbols = _top_n_symbols(payload)
    live_watchlist_symbols = _live_watchlist_symbols(payload)
    prep_context_symbols = _prep_context_watchlist_symbols(payload)
    restored_watchlist_symbols = _combined_watchlist_symbols(payload)
    focus_symbols = _scanner_symbols(payload, "focus_m_symbols")
    top_n = len(top_symbols) or int(payload.get("topn_count", 0) or 0)
    focus_subset_valid = set(focus_symbols).issubset(set(live_watchlist_symbols))
    contract_valid = 0 <= len(focus_symbols) <= len(live_watchlist_symbols) <= top_n and focus_subset_valid
    return {
        "contract_scope": "LIVE_SCANNER_SELECTION",
        "top_n": top_n,
        "requested_top_n": contract.get("requested_top_n") or contract.get("top_n"),
        "watchlist_k": len(live_watchlist_symbols),
        "focus_m": len(focus_symbols),
        "contract_valid": contract_valid,
        "focus_subset_of_live_watchlist": focus_subset_valid,
        "top_n_symbols": top_symbols,
        "live_scanner_watchlist_k_symbols": live_watchlist_symbols,
        "prep_context_watchlist_symbols": prep_context_symbols,
        "restored_watchlist_symbols": restored_watchlist_symbols,
        "restored_watchlist_count": len(restored_watchlist_symbols),
    }


def _drop_reasons_from_value(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [_normalize_upper(value)] if value.strip() else []
    if isinstance(value, Mapping):
        reasons: list[str] = []
        for key in ("reason", "drop_reason", "drop_reasons", "reasons", "code"):
            if key in value:
                reasons.extend(_drop_reasons_from_value(value.get(key)))
        return reasons
    if isinstance(value, (list, tuple, set)):
        reasons: list[str] = []
        for item in value:
            reasons.extend(_drop_reasons_from_value(item))
        return reasons
    return [_normalize_upper(value)] if str(value or "").strip() else []


def _scanner_candidate_rows(payload: Mapping[str, Any]) -> list[Any]:
    return _scanner_rows(
        payload,
        (
            "candidate_metrics",
            "candidates",
            "top_n",
            "top_n_rows",
            "symbols_rows",
            "watchlist_k",
            "watchlist_rows",
            "focus_m",
            "focus_rows",
        ),
    )


def _drop_reason_symbol_map(payload: Mapping[str, Any]) -> dict[str, set[str]]:
    reason_symbols: dict[str, set[str]] = {}
    drop_ledger = payload.get("drop_ledger", {})
    if isinstance(drop_ledger, Mapping):
        for key, value in drop_ledger.items():
            key_text = _normalize_upper(key)
            if key_text.startswith("DROP") or key_text.startswith("DATA_QUALITY") or key_text in MARKET_DATA_UNUSABLE_DROP_REASONS:
                symbols = parse_observation_symbols(value)
                reason_symbols.setdefault(key_text, set()).update(symbols)
            else:
                symbol = str(key or "").strip().upper()
                for reason in _drop_reasons_from_value(value):
                    reason_symbols.setdefault(reason, set()).add(symbol)
    for row in _scanner_candidate_rows(payload):
        symbol = _symbol(row)
        for reason in _drop_reasons_from_value(_get_value(row, "drop_reasons", [])):
            reason_symbols.setdefault(reason, set()).add(symbol)
        for reason in _drop_reasons_from_value(_get_value(row, "drop_reason", None)):
            reason_symbols.setdefault(reason, set()).add(symbol)
    return reason_symbols


def _drop_reason_counts(payload: Mapping[str, Any]) -> dict[str, int]:
    reason_symbols = _drop_reason_symbol_map(payload)
    return {reason: len(symbols) for reason, symbols in sorted(reason_symbols.items()) if reason}


def _dominant_drop_reason(payload: Mapping[str, Any]) -> str:
    counts = _drop_reason_counts(payload)
    if not counts:
        return "NONE"
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def _symbols_for_reasons(payload: Mapping[str, Any], reasons: set[str]) -> list[str]:
    reason_symbols = _drop_reason_symbol_map(payload)
    symbols: set[str] = set()
    for reason in reasons:
        symbols.update(reason_symbols.get(reason, set()))
    return sorted(symbol for symbol in symbols if symbol)


def _row_has_valid_last_price(row: Any) -> bool:
    return any(_safe_float(_get_value(row, key), 0.0) > 0.0 for key in ("last_price", "price", "last", "mark"))


def _row_has_valid_bid_ask(row: Any) -> bool:
    bid = max(_safe_float(_get_value(row, "bid"), 0.0), _safe_float(_get_value(row, "bid_price"), 0.0))
    ask = max(_safe_float(_get_value(row, "ask"), 0.0), _safe_float(_get_value(row, "ask_price"), 0.0))
    return bid > 0.0 and ask > 0.0 and ask >= bid


def _row_has_valid_volume(row: Any) -> bool:
    return any(_safe_float(_get_value(row, key), 0.0) > 0.0 for key in ("volume", "day_volume", "relative_volume_base"))


def _row_has_float(row: Any) -> bool:
    return any(_safe_float(_get_value(row, key), 0.0) > 0.0 for key in ("float", "float_millions", "shares_float", "float_shares"))


def _symbols_matching(rows: Sequence[Any], predicate: Any) -> list[str]:
    symbols: set[str] = set()
    for row in rows:
        symbol = _symbol(row)
        if symbol and predicate(row):
            symbols.add(symbol)
    return sorted(symbols)


def _nested_mapping(payload: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    current: Any = payload
    for key in keys:
        if not isinstance(current, Mapping):
            return {}
        current = current.get(key, {})
    return current if isinstance(current, Mapping) else {}


def _first_present_from_mappings(mappings: Sequence[Mapping[str, Any]], key: str, default: Any = None) -> Any:
    for mapping in mappings:
        if isinstance(mapping, Mapping) and key in mapping:
            return mapping.get(key)
    return default


def _float_discovery_proof(payload: Mapping[str, Any]) -> dict[str, Any]:
    sources = (
        _nested_mapping(payload, "float_discovery"),
        _nested_mapping(payload, "diagnostics", "float_discovery"),
        payload if isinstance(payload, Mapping) else {},
    )
    proof: dict[str, Any] = {
        field: max(0, _safe_int(_first_present_from_mappings(sources, field, 0), 0))
        for field in PR1050_FLOAT_DISCOVERY_COUNT_FIELDS
    }
    for field in PR1050_FLOAT_DISCOVERY_SYMBOL_FIELDS:
        proof[field] = parse_observation_symbols(_first_present_from_mappings(sources, field, []))
    proof["max_same_cycle_float_discovery_requests"] = max(
        0,
        _safe_int(_first_present_from_mappings(sources, "max_same_cycle_float_discovery_requests", 0), 0),
    )
    return proof


def _float_focus_diagnostics(payload: Mapping[str, Any]) -> dict[str, Any]:
    sources = (
        _nested_mapping(payload, "float_focus_diagnostics"),
        _nested_mapping(payload, "diagnostics", "float_focus_diagnostics"),
        payload if isinstance(payload, Mapping) else {},
    )
    diagnostics: dict[str, Any] = {
        field: parse_observation_symbols(_first_present_from_mappings(sources, field, []))
        for field in PR1050_FLOAT_FOCUS_DIAGNOSTIC_SYMBOL_FIELDS
    }
    diagnostics["focus_empty_explanation"] = str(
        _first_present_from_mappings(sources, "focus_empty_explanation", "UNKNOWN") or "UNKNOWN"
    )
    counts = _first_present_from_mappings(sources, "focus_drop_reason_counts", {})
    diagnostics["focus_drop_reason_counts"] = _json_safe(counts if isinstance(counts, Mapping) else {})
    return diagnostics


def _market_data_observation_outcome(evidence: RuntimeObservationEvidence) -> str:
    focus_count = len(_scanner_symbols(evidence.scanner_payload, "focus_m_symbols") or _scanner_rows(evidence.scanner_payload, ("focus_m", "focus_rows")))
    if focus_count == 0:
        dominant = _dominant_drop_reason(evidence.scanner_payload)
        if dominant in MARKET_DATA_UNUSABLE_DROP_REASONS:
            return "REAL_MARKET_DATA_UNUSABLE"
        return "NO_FOCUS_CANDIDATES"
    if not evidence.pattern_input_evidence:
        return "NO_PATTERN_INPUT_EVIDENCE"
    return "FOCUS_PATTERN_INPUT_CAPTURED"


def _market_data_observation_diagnostics(evidence: RuntimeObservationEvidence) -> dict[str, Any]:
    payload = evidence.scanner_payload
    top_symbols = _top_n_symbols(payload)
    watchlist_symbols = _live_watchlist_symbols(payload)
    restored_watchlist_symbols = _combined_watchlist_symbols(payload)
    prep_context_symbols = _prep_context_watchlist_symbols(payload)
    focus_symbols = _scanner_symbols(payload, "focus_m_symbols")
    candidate_rows = _scanner_candidate_rows(payload)
    reason_counts = _drop_reason_counts(payload)
    float_discovery_proof = _float_discovery_proof(payload)
    float_focus_diagnostics = _float_focus_diagnostics(payload)
    ibkr_diagnostic = build_ibkr_market_data_diagnostic(
        scanner_payload=payload,
        env=evidence.env,
        candidate_rows=candidate_rows,
        drop_reason_counts=reason_counts,
    )
    return {
        **float_discovery_proof,
        "float_discovery": dict(float_discovery_proof),
        "float_focus_diagnostics": dict(float_focus_diagnostics),
        "candidate_count": int(payload.get("topn_count", len(top_symbols) or len(candidate_rows)) or 0),
        "watchlist_k_count": len(watchlist_symbols),
        "watchlist_context_count": len(restored_watchlist_symbols),
        "prep_context_watchlist_count": len(prep_context_symbols),
        "focus_m_count": len(focus_symbols) or len(_scanner_rows(payload, ("focus_m", "focus_rows"))),
        "dominant_drop_reason": _dominant_drop_reason(payload),
        "drop_reason_counts": reason_counts,
        "symbols_dropped_missing_price": _symbols_for_reasons(payload, {"DROP_MISSING_PRICE"}),
        "symbols_with_snapshot_timeout": _symbols_for_reasons(payload, {"DATA_QUALITY_FAIL_SNAPSHOT", "SNAPSHOT_TIMEOUT"}),
        "symbols_with_reference_only": sorted(
            set(_symbols_for_reasons(payload, {"REFERENCE_ONLY", "REFERENCE_DATA_ONLY"}))
            | set(_symbols_matching(candidate_rows, lambda row: _normalize_bool(_get_value(row, "reference_only")) is True))
        ),
        "symbols_with_valid_last_price": _symbols_matching(candidate_rows, _row_has_valid_last_price),
        "symbols_with_valid_bid_ask": _symbols_matching(candidate_rows, _row_has_valid_bid_ask),
        "symbols_with_valid_volume": _symbols_matching(candidate_rows, _row_has_valid_volume),
        "symbols_with_float": _symbols_matching(candidate_rows, _row_has_float),
        "observation_scope": _operator_observation_scope(evidence),
        "ibkr_market_data_diagnostic": ibkr_diagnostic,
        "scanner_runtime_bound": _json_safe(_nested_mapping(payload, "diagnostics", "scanner_runtime_bound")),
        "market_data_observations": _json_safe(_nested_mapping(payload, "diagnostics", "market_data_observations")),
        "outcome": _market_data_observation_outcome(evidence),
    }


def _pattern_input_artifact(evidence: RuntimeObservationEvidence) -> dict[str, Any]:
    pattern_rows = evidence.pattern_input_evidence
    if not pattern_rows:
        return {
            "symbol": "NONE",
            "symbols": [],
            "input_source": "REAL_RUNTIME_NO_FOCUS_OR_NO_PATTERN_INPUT_ATTEMPT",
            "timeframe_provenance": {},
            "freshness_status": "MISSING",
            "missing_data_action": "BLOCK",
            "indicator_provenance": {},
            "data_quality_flags": ["NO_REAL_PATTERN_INPUT_EVIDENCE"],
            "liquidity_context": {},
            "news_context": {},
            "stale_input_execution": False,
        }
    primary = pattern_rows[0]
    all_actions = [_normalize_upper(row.get("missing_data_action")) for row in pattern_rows]
    all_freshness = [_normalize_upper(row.get("freshness_status")) for row in pattern_rows]
    flags: set[str] = set()
    for row in pattern_rows:
        flags.update(str(flag) for flag in row.get("data_quality_flags", []) or [])
    return {
        "symbol": primary.get("symbol"),
        "symbols": [row.get("symbol") for row in pattern_rows],
        "input_source": "REAL_RUNTIME_PATTERN_INPUTS",
        "timeframe_provenance": primary.get("timeframe_provenance", {}),
        "timeframe_provenance_by_symbol": {
            str(row.get("symbol")): row.get("timeframe_provenance", {}) for row in pattern_rows
        },
        "freshness_status": _worst_status(all_freshness, default="FRESH"),
        "missing_data_action": _worst_status(all_actions, default="NONE"),
        "indicator_provenance": primary.get("indicator_provenance", {}),
        "level_provenance": primary.get("level_provenance", {}),
        "data_quality_flags": sorted(flags),
        "liquidity_context": primary.get("liquidity_context", {}),
        "news_context": primary.get("news_context", {}),
        "stale_input_execution": False,
    }


def _intent_target_model(intent: Any) -> str:
    value = _intent_metadata(intent).get("target_model")
    if str(value or "").strip():
        return str(value)
    value = _get_value(intent, "target_model")
    return str(value or "")


def _setup_decision_artifact(evidence: RuntimeObservationEvidence) -> dict[str, Any]:
    strategy_decisions = _strategy_decision_rows(evidence)
    if evidence.intent_records:
        intent = evidence.intent_records[0]
        entry_price = _intent_entry_price(intent)
        detected = [
            str(_get_value(summary, "best_setup", "") or "")
            for summary in evidence.pattern_summaries
            if str(_get_value(summary, "best_setup", "") or "").strip()
            and str(_get_value(summary, "best_setup", "")).upper() != "NONE"
        ]
        authority = _intent_decision_authority(intent)
        return {
            "detected_setups": detected or [str(_get_value(intent, "setup_id", "REAL_RUNTIME_SETUP"))],
            "selected_setup": str(_get_value(intent, "setup_id", detected[0] if detected else "REAL_RUNTIME_SETUP")),
            "entry_model": str(_get_value(intent, "entry", _get_value(intent, "entry_model", "")) or ""),
            "entry_price": entry_price,
            "priced_sizing_input": entry_price,
            "priced_intent": entry_price is not None,
            "stop_model": str(_get_value(intent, "stop", _get_value(intent, "stop_model", "")) or ""),
            "target_model": _intent_target_model(intent),
            "rationale_text": str(_get_value(intent, "rationale", _get_value(intent, "rationale_text", "")) or ""),
            "decision_verdict": "ACCEPT",
            "decision_reason": "REAL_READ_ONLY_RUNTIME_SETUP_ACCEPTED_EXECUTION_DISABLED",
            "decision_authority": authority or "UNKNOWN",
            "decision_path_canonical": authority == CANONICAL_DECISION_AUTHORITY,
            "strategy_decisions": strategy_decisions,
            "fallback_trade_intent": False,
        }
    no_trade_reason = "NO_FOCUS_CANDIDATES"
    if strategy_decisions:
        primary = strategy_decisions[0]
        decision_type = _normalize_upper(primary.get("decision_type")) or "NO_INTENT_CREATED"
        no_trade_reason = f"CANONICAL_STRATEGY_{decision_type}"
    elif evidence.pattern_input_evidence:
        no_trade_reason = "NO_INTENT_CREATED"
    if evidence.pattern_input_evidence and _pattern_input_artifact(evidence).get("missing_data_action") in {"BLOCK", "DROP", "NO_TRADE"}:
        no_trade_reason = "PATTERN_INPUT_BLOCKED"
    return {
        "detected_setups": [
            str(_get_value(summary, "best_setup", "") or "")
            for summary in evidence.pattern_summaries
            if str(_get_value(summary, "best_setup", "") or "").strip()
            and str(_get_value(summary, "best_setup", "")).upper() != "NONE"
        ],
        "selected_setup": "NONE",
        "entry_model": "NO_ENTRY_NO_TRADE",
        "stop_model": "NO_STOP_NO_TRADE",
        "target_model": "NO_TARGET_NO_TRADE",
        "rationale_text": f"Real READ_ONLY no-trade observation: {no_trade_reason}.",
        "decision_verdict": "NO_TRADE",
        "decision_reason": no_trade_reason,
        "decision_authority": CANONICAL_DECISION_AUTHORITY if strategy_decisions else "NOT_EVALUATED",
        "decision_path_canonical": bool(strategy_decisions),
        "strategy_decisions": strategy_decisions,
        "no_setup_reason": no_trade_reason,
        "fallback_trade_intent": False,
    }


def _risk_gate_artifact(evidence: RuntimeObservationEvidence) -> dict[str, Any]:
    if evidence.risk_decisions:
        decision = evidence.risk_decisions[0]
        decision_value = _normalize_upper(_get_value(decision, "decision"))
        approved = decision_value in {"ALLOW", "ALLOW_WITH_CONSTRAINTS"} and int(_get_value(decision, "approved_quantity", 0) or 0) > 0
        return {
            "risk_gate_called": True,
            "risk_approved": approved,
            "risk_reason": str(_get_value(decision, "block_reason", "") or _get_value(decision, "rationale", "")),
            "risk_profile": "READ_ONLY_REAL_RUNTIME",
            "risk_approval_source": "READ_ONLY_RISK_ENGINE",
            "position_size_proposed": int(_get_value(decision, "approved_quantity", 0) or 0),
            "daily_governor_state": "READ_ONLY_EVALUATED",
            "triggered_rules": list(_get_value(decision, "triggered_rules", []) or []),
        }
    return {
        "risk_gate_called": False,
        "risk_approved": False,
        "risk_reason": "NO_SETUP_NO_RISK_APPROVAL",
        "risk_profile": "NONE",
        "risk_approval_source": "NOT_EVALUATED_NO_TRADE",
        "position_size_proposed": 0,
        "daily_governor_state": "NOT_EVALUATED_NO_TRADE",
    }


def _classify_observation(evidence: RuntimeObservationEvidence, setup_artifact: Mapping[str, Any], risk_artifact: Mapping[str, Any]) -> tuple[str, list[str]]:
    blockers: list[str] = ["Human review required before PAPER decision."]
    mutation_count = _order_mutation_count(evidence)
    if mutation_count:
        blockers.append("Broker order mutation or execution event observed during READ_ONLY adapter run.")
        return "READ_ONLY_OBSERVATION_INVALID", blockers
    if not _broker_audit_complete(evidence):
        blockers.append(BROKER_AUDIT_INCOMPLETE_BLOCKER)
        return "INSUFFICIENT_EVIDENCE", blockers

    scanner_contract = _scanner_contract(evidence.scanner_payload)
    if scanner_contract.get("contract_valid") is not True:
        blockers.append("Scanner contract is missing or invalid.")
        return "INSUFFICIENT_EVIDENCE", blockers

    focus_symbols = _scanner_symbols(evidence.scanner_payload, "focus_m_symbols")
    diagnostics = _market_data_observation_diagnostics(evidence)
    if not focus_symbols:
        if diagnostics.get("outcome") == "REAL_MARKET_DATA_UNUSABLE":
            blockers.append(MARKET_DATA_UNUSABLE_BLOCKER)
        else:
            blockers.append("No Focus M candidates reached real pattern input evaluation.")
        return "INSUFFICIENT_EVIDENCE", blockers
    if not evidence.pattern_input_evidence:
        blockers.append(NO_PATTERN_INPUT_EVIDENCE_BLOCKER)
        return "INSUFFICIENT_EVIDENCE", blockers

    pattern_artifact = _pattern_input_artifact(evidence)
    accepted = _normalize_upper(setup_artifact.get("decision_verdict")) in {"ACCEPT", "ACCEPTED", "SETUP_ACCEPTED"}
    if accepted:
        if setup_artifact.get("decision_authority") != CANONICAL_DECISION_AUTHORITY:
            blockers.append("Accepted setup evidence did not come from the canonical Ross strategy decision authority.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        if pattern_artifact.get("input_source") != "REAL_RUNTIME_PATTERN_INPUTS":
            blockers.append("Accepted setup missing real runtime pattern input evidence.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        if _normalize_upper(pattern_artifact.get("missing_data_action")) in {"BLOCK", "DROP", "NO_TRADE", "MISSING", "UNAVAILABLE"}:
            blockers.append("Accepted setup used blocked or unavailable pattern input evidence.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        selected = str(setup_artifact.get("selected_setup") or "").strip()
        if not selected or selected.upper() == "NONE":
            blockers.append("Accepted setup missing real selected setup evidence.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        if not str(setup_artifact.get("target_model") or "").strip():
            blockers.append("Accepted setup missing target model evidence from the real strategy output.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        if setup_artifact.get("priced_intent") is not True:
            blockers.append(PRICED_INTENT_BLOCKER)
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        statuses = _catalyst_statuses(evidence.scanner_payload, focus_symbols)
        for symbol in focus_symbols:
            if statuses.get(symbol) not in CATALYST_ACCEPT_VALUES:
                blockers.append(f"Accepted setup lacks confirmed catalyst evidence for {symbol}.")
                return "READ_ONLY_OBSERVATION_INVALID", blockers
        if risk_artifact.get("risk_gate_called") is not True:
            blockers.append("Accepted setup did not call the real READ_ONLY risk gate.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        if risk_artifact.get("risk_approved") is not True:
            blockers.append("Accepted setup did not receive a real READ_ONLY risk decision.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers
        if risk_artifact.get("risk_approval_source") != "READ_ONLY_RISK_ENGINE":
            blockers.append("Accepted setup risk decision was not produced by the READ_ONLY risk engine.")
            return "READ_ONLY_OBSERVATION_INVALID", blockers

    if not _storage_evidence_verified(evidence):
        blockers.append(STORAGE_EVIDENCE_UNAVAILABLE_BLOCKER)
        return "INSUFFICIENT_EVIDENCE", blockers

    return "READ_ONLY_OBSERVATION_VALID", blockers


def build_pr1039_observation_input(evidence: RuntimeObservationEvidence) -> dict[str, Any]:
    from src.ibkr.mutation_audit import snapshot
    assert_safe_runtime_env(evidence.env)
    _assert_no_manual_or_synthetic_evidence(evidence)
    if _order_mutation_count(evidence):
        raise PR1040AdapterError("broker order mutation evidence is forbidden in READ_ONLY observation")

    watchlist_symbols = _live_watchlist_symbols(evidence.scanner_payload)
    restored_watchlist_symbols = _combined_watchlist_symbols(evidence.scanner_payload)
    prep_context_symbols = _prep_context_watchlist_symbols(evidence.scanner_payload)
    focus_symbols = _scanner_symbols(evidence.scanner_payload, "focus_m_symbols")
    top_symbols = _top_n_symbols(evidence.scanner_payload)
    setup_artifact = _setup_decision_artifact(evidence)
    risk_artifact = _risk_gate_artifact(evidence)
    classification, blockers = _classify_observation(evidence, setup_artifact, risk_artifact)
    captured = classification == "READ_ONLY_OBSERVATION_VALID"
    broker_before_connected = _broker_before_connected(evidence)
    broker_after_connected = _broker_after_connected(evidence)
    broker_audit_complete = _broker_audit_complete(evidence)

    broker = {
        "connected": broker_audit_complete,
        "broker_before_connected": broker_before_connected,
        "broker_after_connected": broker_after_connected,
        "broker_audit_complete": broker_audit_complete,
        "readonly_connection": True,
        "host": evidence.env.get("IBKR_HOST", "127.0.0.1"),
        "port": int(evidence.env.get("IBKR_PORT", "7497") or 7497),
        "client_id": int(evidence.env.get("IBKR_CLIENT_ID", "1040") or 1040),
        "market_data_type": evidence.env.get("IBKR_MARKET_DATA_TYPE", "IBKR_READ_ONLY"),
        "account_id_redacted": "REDACTED",
        "provider_name": "PR1040_REAL_READONLY_RUNTIME_ADAPTER",
        "connection_before": _json_safe(evidence.broker_before.get("metadata", {})),
        "connection_after": _json_safe(evidence.broker_after.get("metadata", {})),
    }

    order_mutation_count = _order_mutation_count(evidence)
    pattern_artifact = _pattern_input_artifact(evidence)
    float_discovery_proof = _float_discovery_proof(evidence.scanner_payload)
    float_focus_diagnostics = _float_focus_diagnostics(evidence.scanner_payload)
    storage_verified = _storage_evidence_verified(evidence)
    storage_count = 1 if storage_verified else 0
    readback_count = 1 if storage_verified else 0

    return {
        "schema_version": PR1039_INPUT_SCHEMA_VERSION,
        "adapter_schema_version": SCHEMA_VERSION,
        "mutation_attempts": snapshot(),
        "scenario_id": evidence.scenario_id,
        "operator": evidence.operator,
        "classification": classification,
        "operator_observation_scope": _operator_observation_scope(evidence),
        "market_data_observation_diagnostics": _market_data_observation_diagnostics(evidence),
        "broker_connection_snapshot": broker,
        "scanner_cycle_artifact": {
            **float_discovery_proof,
            "float_discovery": dict(float_discovery_proof),
            "provider_source": evidence.scanner_payload.get("provider_source") or evidence.env.get("SCANNER_DATA_SOURCE", "IBKR"),
            "scanner_contract": _scanner_contract(evidence.scanner_payload),
            "candidate_count": int(evidence.scanner_payload.get("topn_count", len(top_symbols)) or 0),
            "accepted_candidate_count": len(watchlist_symbols),
            "rejected_candidate_count": max(0, int(evidence.scanner_payload.get("topn_count", len(top_symbols)) or 0) - len(watchlist_symbols)),
            "top_n_symbols": top_symbols,
            "live_scanner_watchlist_k_symbols": watchlist_symbols,
            "prep_context_watchlist_symbols": prep_context_symbols,
            "restored_watchlist_symbols": restored_watchlist_symbols,
            "drop_ledger": _json_safe(evidence.scanner_payload.get("drop_ledger", {})),
            "selection_spec": {"ranking_intent": "ROSS_MOMENTUM_STOCK_SELECTION", "threshold_override": False},
            "ross_policy_thresholds_used": {"source": "RossPolicy", "threshold_override": False, "validation_override": False},
            "session_classification": evidence.session_label,
            "threshold_override": False,
            "validation_override": False,
        },
        "catalyst_news_artifact": _catalyst_news_artifact(
            evidence.scanner_payload,
            focus_symbols or restored_watchlist_symbols or watchlist_symbols,
            news_asof=evidence.captured_at_utc,
        ),
        "watchlist_focus_artifact": {
            **float_discovery_proof,
            "float_discovery": dict(float_discovery_proof),
            "float_focus_diagnostics": dict(float_focus_diagnostics),
            "watchlist_k_symbols": watchlist_symbols,
            "focus_m_symbols": focus_symbols,
            "restored_watchlist_symbols": restored_watchlist_symbols,
            "watchlist_context_symbols": restored_watchlist_symbols,
            "prep_context_watchlist_symbols": prep_context_symbols,
            "watchlist_rows": _json_safe(_live_watchlist_rows(evidence.scanner_payload) or evidence.watchlist_rows),
            "watchlist_context_rows": _json_safe(_scanner_rows(evidence.scanner_payload, ("watchlist_context_rows", "watchlist_rows")) or evidence.watchlist_rows),
            "prep_context_rows": _json_safe(_prep_context_watchlist_rows(evidence.scanner_payload)),
            "focus_rows": _json_safe(evidence.focus_rows),
            "manual_focus_injection": False,
            "synthetic_focus": False,
            "non_focus_execution_ineligible": True,
        },
        "pattern_input_artifact": pattern_artifact,
        "setup_decision_artifact": setup_artifact,
        "risk_gate_artifact": risk_artifact,
        "execution_gate_artifact": {
            "execution_enabled": False,
            "order_submission_enabled": False,
            "api_write_allowed": False,
            "execution_path": "READ_ONLY_ORDER_PATH_DISABLED",
            "order_attempt_count": order_mutation_count,
            "broker_order_mutation_allowed": False,
        },
        "broker_order_audit": {
            "submitted_orders_count": order_mutation_count,
            "cancelled_orders_count": 0,
            "modified_orders_count": 0,
            "order_attempt_count": order_mutation_count,
            "broker_before_connected": broker_before_connected,
            "broker_after_connected": broker_after_connected,
            "broker_audit_complete": broker_audit_complete,
            "open_orders_before": _json_safe(evidence.broker_before.get("open_orders", [])),
            "open_orders_after": _json_safe(evidence.broker_after.get("open_orders", [])),
        },
        "analytics_storage_artifact": {
            "storage_write_count": storage_count,
            "storage_readback_count": readback_count,
            "storage_key": evidence.scenario_id,
            "storage_evidence_source": evidence.storage_evidence_source if storage_verified else "UNAVAILABLE",
            "storage_evidence_detail": _json_safe(evidence.storage_evidence_detail or {}),
            "readback_proof": storage_verified,
            "trade_plan_records": _json_safe(evidence.intent_records),
            "no_trade_records": [] if evidence.intent_records else [{"reason": setup_artifact.get("decision_reason"), "symbols": focus_symbols or restored_watchlist_symbols or watchlist_symbols}],
            "artifact_paths": [str(DEFAULT_OBSERVATION_OUTPUT)],
        },
        "final_verdict": {
            "classification": classification,
            "paper_ready": "NO",
            "paper_readiness_gate": "FAIL",
            "READ_ONLY_FULL_STRATEGY_OBSERVATION_CAPTURED": "YES" if captured else "NO",
            "BROKER_CONNECTED_RUNTIME_ARTIFACT_CAPTURED": "YES" if broker_audit_complete else "NO",
            "ZERO_BROKER_ORDER_MUTATIONS": "YES" if order_mutation_count == 0 else "NO",
            "EXECUTION_DISABLED": "YES",
            "remaining_blockers": blockers + ["PAPER readiness remains blocked after PR1040 adapter output."],
            "blockers": blockers + ["PAPER readiness remains blocked after PR1040 adapter output."],
            "operator_signature": evidence.operator,
        },
    }


def _pattern_evidence_from_inputs(symbol: str, inputs: Any, quality_flags: Sequence[str]) -> dict[str, Any]:
    timeframe_provenance = dict(getattr(inputs, "timeframe_provenance", {}) or {})
    missing_actions = dict(getattr(inputs, "missing_data_actions", {}) or {})
    indicator_provenance = dict(getattr(inputs, "indicator_provenance", {}) or {})
    level_provenance = dict(getattr(inputs, "level_provenance", {}) or {})
    freshness = _worst_status(list(timeframe_provenance.values()), default="FRESH")
    action = _worst_status(list(missing_actions.values()), default="NONE")
    liquidity = getattr(inputs, "liquidity_context", None)
    return {
        "symbol": symbol,
        "source": "REAL_RUNTIME_PATTERN_INPUTS",
        "timeframe_provenance": timeframe_provenance,
        "freshness_status": freshness,
        "missing_data_action": action,
        "indicator_provenance": indicator_provenance,
        "level_provenance": level_provenance,
        "data_quality_flags": sorted(set(list(getattr(inputs, "data_quality_flags", []) or []) + list(quality_flags))),
        "liquidity_context": {
            "spread": _get_value(liquidity, "spread"),
            "float_millions": _get_value(liquidity, "float_millions"),
            "rvol": _get_value(liquidity, "rvol"),
            "volume": _get_value(liquidity, "volume"),
        },
        "news_context": _json_safe(getattr(inputs, "news_context", {}) or {}),
    }


def _unavailable_pattern_evidence(symbol: str, reason: str, quality_flags: Sequence[str]) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "source": "REAL_RUNTIME_PATTERN_INPUTS",
        "timeframe_provenance": {"10s": "UNAVAILABLE", "1m": "UNAVAILABLE", "5m": "UNAVAILABLE"},
        "freshness_status": "UNAVAILABLE",
        "missing_data_action": "BLOCK",
        "indicator_provenance": {},
        "level_provenance": {},
        "data_quality_flags": sorted(set(list(quality_flags) + [reason])),
        "liquidity_context": {},
        "news_context": {},
    }


def _scope_allows_symbol(scope: Mapping[str, Any], symbol: str) -> bool:
    requested = set(parse_observation_symbols(scope.get("observation_symbols", [])))
    return not requested or symbol in requested


def _certification_scanner_symbol_cap(scope: Mapping[str, Any]) -> int:
    operator_symbol_cap = max(
        1,
        _nonnegative_int(
            scope.get("max_observation_symbols", DEFAULT_MAX_OBSERVATION_SYMBOLS),
            default=DEFAULT_MAX_OBSERVATION_SYMBOLS,
        ),
    )
    return max(1, min(operator_symbol_cap, DEFAULT_CERTIFICATION_SCANNER_SYMBOL_CAP))


def _certification_news_runtime_reserve_seconds(scope: Mapping[str, Any]) -> float:
    observation_seconds = _nonnegative_float(
        scope.get("max_observation_seconds", DEFAULT_MAX_OBSERVATION_SECONDS),
        default=DEFAULT_MAX_OBSERVATION_SECONDS,
    )
    if observation_seconds <= 0.0:
        return 0.0
    return min(DEFAULT_CERTIFICATION_NEWS_RUNTIME_RESERVE_SECONDS, observation_seconds)


def _bounded_scanner_request(policy: Any, scope: Mapping[str, Any]) -> Any:
    from src.scanner.scanner_contract import scanner_request_from_policy

    request = scanner_request_from_policy(policy)
    requested_top_n = max(1, min(int(request.requested_top_n), _certification_scanner_symbol_cap(scope)))
    return replace(request, requested_top_n=requested_top_n)


def collect_real_readonly_runtime_evidence(
    *,
    operator: str,
    env: Mapping[str, str],
    cycle_id: int = 1,
    operator_observation_scope: Mapping[str, Any] | None = None,
) -> RuntimeObservationEvidence:
    apply_readonly_runtime_overrides(env)
    exact_client_policy = None
    if env.get("READONLY_ADMISSION_TOKEN"):
        # Existing supervised natural-observation route only. Its parent token
        # is checked by the maintained admission owner. Pin BEFORE scanner I/O;
        # a conflict fails, never probes unapproved fallback client identities.
        from src.adapters.brokers.ibkr.ibkr_connection_manager import get_shared_ibkr_connection_manager
        manager = get_shared_ibkr_connection_manager(readonly_enabled=True)
        exact_client_policy = manager.pin_readonly_client_id(int(env["IBKR_CLIENT_ID"]))
    captured_at = utc_now_iso()
    scope = build_operator_observation_scope(
        max_observation_symbols=(operator_observation_scope or {}).get("max_observation_symbols", DEFAULT_MAX_OBSERVATION_SYMBOLS),
        max_observation_seconds=(operator_observation_scope or {}).get("max_observation_seconds", DEFAULT_MAX_OBSERVATION_SECONDS),
        max_snapshot_failures=(operator_observation_scope or {}).get("max_snapshot_failures", DEFAULT_MAX_SNAPSHOT_FAILURES),
        observation_symbols=(operator_observation_scope or {}).get("observation_symbols", []),
    )
    if exact_client_policy is not None:
        scope["exact_client_policy"] = exact_client_policy
    runtime_started_s = time.monotonic()
    scanner_runtime_deadline_s = runtime_started_s + float(scope["max_observation_seconds"])
    broker_before = _broker_snapshot()

    from src.core_engine.events import TradeIntentRecord
    from src.core_engine.state import RunMode
    from src.risk.risk_audit import AccountSnapshot, evaluate_trade_intents
    from src.scanner.contracts import policy_from_config
    from src.scanner.scanner_contract import scanner_request_from_policy
    from src.scanner.scanner_runner import run_scanner_cycle
    from src.strategies.ross_momentum.patterns.pattern_trace import build_runtime_pattern_inputs
    from src.strategies.ross_momentum.strategy import RossMomentumStrategy
    from src.strategies.strategy_contracts import (
        MarketContext,
        ScannerContext,
        SessionContext,
        StrategyInput,
    )

    policy = policy_from_config()
    scanner_base_request = scanner_request_from_policy(policy)
    scanner_request = _bounded_scanner_request(policy, scope)
    scanner_news_reserve_seconds = _certification_news_runtime_reserve_seconds(scope)
    scanner_started_s = time.monotonic()
    scanner_payload = run_scanner_cycle(
        mode="READ_ONLY",
        policy=policy,
        scanner_request=scanner_request,
        runtime_deadline_s=scanner_runtime_deadline_s,
        runtime_news_reserve_s=scanner_news_reserve_seconds,
    )
    scanner_elapsed_seconds = round(time.monotonic() - scanner_started_s, 3)
    scanner_runtime_bound = (
        scanner_payload.get("diagnostics", {}).get("scanner_runtime_bound", {})
        if isinstance(scanner_payload, Mapping)
        else {}
    )
    scope.update(
        {
            "scanner_original_requested_top_n": int(scanner_base_request.requested_top_n),
            "scanner_requested_top_n": int(scanner_request.requested_top_n),
            "scanner_request_symbol_cap": int(_certification_scanner_symbol_cap(scope)),
            "scanner_runtime_budget_seconds": float(scope["max_observation_seconds"]),
            "scanner_runtime_news_reserve_seconds": float(scanner_news_reserve_seconds),
            "scanner_runtime_elapsed_seconds": scanner_elapsed_seconds,
            "scanner_runtime_bound": _json_safe(scanner_runtime_bound if isinstance(scanner_runtime_bound, Mapping) else {}),
            "scanner_returned_naturally": True,
        }
    )
    watchlist_rows = _live_watchlist_rows(scanner_payload) or _scanner_rows(scanner_payload, ("watchlist_k",))
    focus_rows = _scanner_rows(scanner_payload, ("focus_m", "focus_rows"))
    session_label = _session_label_from_payload(scanner_payload, focus_rows + watchlist_rows)
    strategy = RossMomentumStrategy()
    pattern_inputs: list[dict[str, Any]] = []
    strategy_decisions: list[Any] = []
    intent_records: list[TradeIntentRecord] = []
    observed_focus_symbols = [_symbol(row) for row in focus_rows if _symbol(row)]
    evaluated_pattern_symbols: list[str] = []
    snapshot_failure_count = 0
    stopped_by_max_observation_symbols = False
    stopped_by_max_observation_seconds = False
    stopped_by_max_snapshot_failures = False
    observation_started = time.monotonic()

    def session_context(label: str) -> Any:
        normalized = _normalize_upper(label)
        if normalized in {"PRE", "PREMARKET"}:
            return SessionContext.PRE
        if normalized in {"AH", "AFTER", "AFTER_HOURS"}:
            return SessionContext.AFTER
        return SessionContext.REGULAR

    for index, row in enumerate(focus_rows, start=1):
        if len(evaluated_pattern_symbols) >= int(scope["max_observation_symbols"]):
            stopped_by_max_observation_symbols = True
            break
        if time.monotonic() - observation_started > float(scope["max_observation_seconds"]):
            stopped_by_max_observation_seconds = True
            break
        if snapshot_failure_count >= int(scope["max_snapshot_failures"]):
            stopped_by_max_snapshot_failures = True
            break
        symbol = _symbol(row)
        if not symbol or not _scope_allows_symbol(scope, symbol):
            continue
        try:
            inputs, quality_flags = build_runtime_pattern_inputs(
                symbol=symbol,
                row=row,
                snapshot=None,
                session_label=session_label,
                session_phase=session_label,
            )
        except Exception as exc:
            snapshot_failure_count += 1
            pattern_inputs.append(_unavailable_pattern_evidence(symbol, f"pattern_input_exception:{type(exc).__name__}", []))
            if snapshot_failure_count >= int(scope["max_snapshot_failures"]):
                stopped_by_max_snapshot_failures = True
                break
            continue
        if inputs is None:
            snapshot_failure_count += 1
            pattern_inputs.append(_unavailable_pattern_evidence(symbol, "pattern_inputs_unavailable", quality_flags))
            if snapshot_failure_count >= int(scope["max_snapshot_failures"]):
                stopped_by_max_snapshot_failures = True
                break
            continue
        evaluated_pattern_symbols.append(symbol)
        pattern_inputs.append(_pattern_evidence_from_inputs(symbol, inputs, quality_flags))
        liquidity = getattr(inputs, "liquidity_context", None)
        levels = getattr(inputs, "levels", None)
        key_levels = dict(getattr(levels, "key_levels", {}) or {}) if levels is not None else {}
        market_context = MarketContext(
            price=_safe_float(_get_value(row, "last_price", _get_value(row, "price", 0.0)), 0.0),
            spread=_safe_float(_get_value(liquidity, "spread"), 0.0),
            volume=_safe_float(_get_value(liquidity, "volume", _get_value(row, "volume", 0.0)), 0.0),
            rvol=_safe_float(_get_value(liquidity, "rvol", _get_value(row, "rvol", 0.0)), 0.0),
            session_label=session_label,
            float=_safe_float(_get_value(liquidity, "float_millions"), 0.0),
            key_levels=key_levels,
        )
        scanner_context = ScannerContext(
            score=_safe_float(_get_value(row, "score", _get_value(row, "rank_score", 0.0)), 0.0),
            rank=_safe_int(_get_value(row, "rank", index), index),
            drop_reasons=list(_get_value(row, "drop_reasons", []) or []),
        )
        strategy_input = StrategyInput(
            symbol=symbol,
            session_context=session_context(session_label),
            scanner_context=scanner_context,
            market_context=market_context,
            news_context=dict(getattr(inputs, "news_context", {}) or {}),
            data_quality_flags=sorted(set(list(getattr(inputs, "data_quality_flags", []) or []) + list(quality_flags))),
            pattern_inputs=[inputs],
            pattern_results=None,
        )
        decision = strategy.evaluate(symbol, strategy_input)
        strategy_decisions.append(decision)
        for intent in getattr(decision, "intents", []) or []:
            setup_id = str(getattr(intent, "intent_id", "REAL_RUNTIME_SETUP")).split(":")[-1] or "REAL_RUNTIME_SETUP"
            entry_price = _coerce_positive_price(intent.entry_model)
            intent_records.append(
                TradeIntentRecord(
                    symbol=symbol,
                    intent_id=intent.intent_id,
                    setup_id=setup_id,
                    side=getattr(intent.direction, "value", str(intent.direction)),
                    entry=intent.entry_model,
                    stop=intent.stop_model,
                    rationale=intent.rationale_text,
                    tags=list(intent.risk_flags or []),
                    metadata={
                        "target_model": intent.target_model,
                        "pattern_input_source": "REAL_RUNTIME_PATTERN_INPUTS",
                        "decision_authority": CANONICAL_DECISION_AUTHORITY,
                        "strategy_id": getattr(decision, "strategy_id", "ross_momentum"),
                        "entry_price": entry_price,
                        "priced_sizing_input": entry_price,
                    },
                )
            )

    account = AccountSnapshot(
        available_funds=0.0,
        source="READ_ONLY_RUNTIME_ADAPTER",
        canonical=False,
        broker_connection_state="READ_ONLY",
    )
    risk_decisions = evaluate_trade_intents(
        intents=intent_records,
        mode=RunMode.READ_ONLY,
        health_status=None,
        account=account,
    )
    broker_after = {"connected": False, "audit_pending_shutdown": True}
    scope.update(
        {
            "observed_focus_symbols": observed_focus_symbols,
            "evaluated_pattern_symbols": evaluated_pattern_symbols,
            "snapshot_failure_count": snapshot_failure_count,
            "stopped_by_max_observation_symbols": stopped_by_max_observation_symbols,
            "stopped_by_max_observation_seconds": stopped_by_max_observation_seconds,
            "stopped_by_max_snapshot_failures": stopped_by_max_snapshot_failures,
            "total_runtime_elapsed_seconds": round(time.monotonic() - runtime_started_s, 3),
        }
    )

    return RuntimeObservationEvidence(
        operator=operator,
        scenario_id=f"REAL_READ_ONLY_RUNTIME_OBSERVATION_{captured_at.replace(':', '').replace('+', 'Z')}",
        env=env,
        captured_at_utc=captured_at,
        scanner_payload=scanner_payload,
        focus_rows=focus_rows,
        watchlist_rows=watchlist_rows,
        pattern_input_evidence=pattern_inputs,
        pattern_summaries=strategy_decisions,
        intent_records=intent_records,
        risk_decisions=risk_decisions,
        execution_events=[],
        broker_before=broker_before,
        broker_after=broker_after,
        session_label=session_label,
        operator_observation_scope=scope,
    )


def write_observation_input(path: Path, spec: Mapping[str, Any]) -> dict[str, Any]:
    from src.ibkr.evidence_safety import sanitize
    spec = sanitize(_json_safe(spec))
    _write_json(path, spec)
    readback = _read_json(path)
    if _stable_json(readback) != _stable_json(spec):
        raise PR1040AdapterError(f"observation JSON readback mismatch: {path}")
    return readback


def _load_pr1039_producer():
    script_path = Path(__file__).with_name("pr1039_readonly_full_ross_strategy_observation_producer.py")
    spec = importlib.util.spec_from_file_location("pr1039_producer", script_path)
    if spec is None or spec.loader is None:
        raise PR1040AdapterError(f"unable to load PR1039 producer: {script_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def validate_with_pr1039(*, observation_input: Path, raw_output_dir: Path, validated_output_dir: Path, operator: str, env: Mapping[str, str], force: bool) -> dict[str, Any]:
    pr1039 = _load_pr1039_producer()
    return pr1039.produce_and_validate_observation(
        raw_output_dir=raw_output_dir,
        validated_output_dir=validated_output_dir,
        operator=operator,
        env=env,
        observation_input=observation_input,
        force=force,
    )


def _cleanup_scanner_runtime_after_observation() -> dict[str, Any]:
    started_s = time.monotonic()
    diagnostics: dict[str, Any] = {
        "status": "ok",
        "scanner_runtime_reset": False,
        "shared_manager_present": False,
        "shared_manager_disconnect_called": False,
        "shared_manager_connected_after": False,
        "errors": [],
    }
    try:
        from src.scanner.scanner_runner import reset_scanner_runtime_state

        reset_scanner_runtime_state(
            clear_persistent_provider=True,
            suppress_disconnect_errors=False,
        )
        diagnostics["scanner_runtime_reset"] = True
    except Exception as exc:
        diagnostics["errors"].append(f"scanner_runtime_reset_failed:{type(exc).__name__}:{exc}")

    try:
        from src.adapters.brokers.ibkr import ibkr_connection_manager as manager_module

        manager = getattr(manager_module, "_default_manager", None)
        diagnostics["shared_manager_present"] = manager is not None
        if manager is not None:
            before = manager.connection_metadata()
            diagnostics["shared_manager_before"] = _json_safe(before)
            if bool(before.get("connected")):
                manager.disconnect(reason="pr1040_observation_cleanup")
                diagnostics["shared_manager_disconnect_called"] = True
            after = manager.connection_metadata()
            diagnostics["shared_manager_after"] = _json_safe(after)
            diagnostics["shared_manager_connected_after"] = bool(after.get("connected"))
    except Exception as exc:
        diagnostics["errors"].append(f"shared_manager_cleanup_failed:{type(exc).__name__}:{exc}")

    diagnostics["elapsed_seconds"] = round(time.monotonic() - started_s, 3)
    if diagnostics["errors"] or diagnostics.get("shared_manager_connected_after"):
        diagnostics["status"] = "error"
    print(
        "[PR1040][CLEANUP] "
        f"status={diagnostics['status']} "
        f"scanner_runtime_reset={diagnostics['scanner_runtime_reset']} "
        f"shared_manager_connected_after={diagnostics['shared_manager_connected_after']} "
        f"elapsed_seconds={diagnostics['elapsed_seconds']}"
    )
    return diagnostics


# Explicit maintained capture profile. Importing these owners performs no IO.
BENCHMARK_PROFILE = "BENCHMARK_CAPTURE_V1"
BENCHMARK_SOURCE_LIMIT = 48 * 1024 * 1024
# Reserve BEFORE wrapped writes, including already retained cache bytes.
BENCHMARK_CACHE_RESERVE = 1024 * 1024
BENCHMARK_CACHE_LIMIT = 256 * 1024
BENCHMARK_QUALIFICATION_LIMIT = 64 * 1024
BENCHMARK_INPUT_LIMIT = 16 * 1024 * 1024
BENCHMARK_LOG_LIMIT = 512 * 1024


class BenchmarkCaptureRefused(PR1040AdapterError):
    pass


class _BenchmarkAccountScopeRefused(BenchmarkCaptureRefused):
    def __init__(self, status: str):
        super().__init__("CAPTURE_PAPER_ACCOUNT_SCOPE_UNVERIFIED")
        self.status = status


class _BoundedPrivateText:
    def __init__(self, handle, *, limit=BENCHMARK_LOG_LIMIT):
        self.handle, self.limit, self.used, self.exceeded = handle, limit, 0, False
    def write(self, text):
        raw = text.encode("utf-8", errors="replace")
        remaining = self.limit - self.used
        if len(raw) > remaining:
            self.exceeded = True
        kept = raw[:max(0, remaining)]
        self.handle.write(kept)
        self.used += len(kept)
        return len(text)  # Drain, never block an owned child on a full log.
    def flush(self):
        self.handle.flush()
    @property
    def encoding(self):
        return "utf-8"
    def isatty(self):
        return False


def benchmark_private_console(directory):
    from contextlib import contextmanager, redirect_stdout, redirect_stderr
    @contextmanager
    def capture():
        directory_path = Path(directory)
        directory_path.mkdir(parents=True, exist_ok=False)
        with (directory_path/"stdout.log").open("xb") as out, (directory_path/"stderr.log").open("xb") as err:
            stdout, stderr = _BoundedPrivateText(out), _BoundedPrivateText(err)
            try:
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    yield
            finally:
                stdout.flush(); stderr.flush()
                if stdout.exceeded or stderr.exceeded:
                    (directory_path/"retention-incomplete.json").write_text('{"retention_complete":false,"reason":"PRIVATE_LOG_LIMIT"}')
                    raise BenchmarkCaptureRefused("PRIVATE_LOG_LIMIT")
    return capture()


def benchmark_json_bytes(value, *, retain_sdk_decimals=False):
    """Encode benchmark facts, with exact Decimal tags only for private evidence."""
    from datetime import datetime as DateTimeType
    from decimal import Decimal

    def encode(item):
        if isinstance(item, DateTimeType):
            return {"datetime": item.isoformat(), "fold": item.fold}
        if retain_sdk_decimals and type(item) is Decimal and item.is_finite():
            return {"decimal": str(item)}
        if is_dataclass(item):
            return asdict(item)
        if hasattr(item, "__dict__"):
            return {"source_type":type(item).__name__, "source_fields":vars(item)}
        raise TypeError("Unsupported private source value")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False,
                      default=encode).encode("utf-8")


def benchmark_private_write(directory, name, raw):
    """Single source-writer budget; no truncated input can become complete."""
    import hashlib
    directory = Path(directory)
    if Path(name).name != name or type(raw) is not bytes:
        raise BenchmarkCaptureRefused("PRIVATE_WRITE_INVALID")
    directory.mkdir(parents=True, exist_ok=True)
    used = sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
    if used + len(raw) + 4096 > BENCHMARK_SOURCE_LIMIT - BENCHMARK_CACHE_RESERVE:
        reason = {"status": "REFUSED", "reason": "PRIVATE_SIZE_LIMIT",
                  "retention_complete": False, "attempted_bytes": len(raw),
                  "attempted_sha256": hashlib.sha256(raw).hexdigest()}
        marker = directory / "retention-incomplete.json"
        if not marker.exists():
            marker.write_bytes(benchmark_json_bytes(reason))
        raise BenchmarkCaptureRefused("PRIVATE_SIZE_LIMIT")
    target = directory / name
    with target.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _benchmark_reason(exc):
    # Source-owner refusal codes are bounded enums. Arbitrary provider text is
    # retained privately, never smuggled through public exception summaries.
    from src.strategies.statistical_intraday_momentum.signal_engine.features import CompletedContextError
    allowed = frozenset({'NORMALIZATION_UNVERIFIED_OR_REJECTED', 'SECURITY_CONFLICT', 'REFERENCE_IDENTITY_CHANGED', 'CAPTURE_CONFIGURATION_MISMATCH', 'INVALID_NUMBER', 'REFERENCE_UNVERIFIED', 'BAR_RAW_TIMESTAMP_CONFLICT', 'NORMALIZATION_RAW_CONFLICT', 'SECURITY_UNKNOWN', 'SOURCE_MALFORMED', 'OFFLINE_BYTES_INVALID', 'CAPTURE_CALENDAR_UNKNOWN', 'CAPTURE_MARKET_OWNER_UNBOUND', 'QUOTE_ACQUISITION_CLOCK_CONFLICT', 'NONFINITE_OR_MISSING_NUMBER', 'REFERENCE_FALLBACK_NOT_DISPATCHED', 'CONTEXT_MUTATED', 'PRIVATE_WRITE_INVALID', 'TIME_UNKNOWN', 'QUOTE_CROSSED', 'SOURCE_TYPE_UNKNOWN', 'SECURITY_ROUTING_CONFLICT', 'CAPTURE_CALENDAR_CHANGED', 'QUOTE_UNVERIFIED', 'ATR_ARITHMETIC_INVALID', 'HISTORY_STALE_OR_FUTURE', 'QUOTE_TIME_REJECTED', 'CALENDAR_CHANGED', 'HISTORY_REQUEST_UNVERIFIED', 'BAR_COVERAGE_OR_COMPLETION_CONFLICT', 'BAR_GEOMETRY_INVALID', 'ATR_WARMUP_INCOMPLETE', 'COVERED_RTH_OPEN_UNKNOWN', 'PRIVATE_SIZE_LIMIT', 'CONFIGURATION_CHANGED', 'CAPTURE_SOURCE_SCOPE_CHANGED', 'CAPTURE_PAPER_ACCOUNT_SCOPE_UNVERIFIED', 'BAR_START_UNKNOWN', 'HISTORY_CLOCK_CONFLICT', 'HISTORY_OWNERSHIP_UNKNOWN', 'REFERENCE_SOURCE_TYPE_UNKNOWN', 'HISTORY_LOOKBACK_INCOMPLETE', 'OFFLINE_INPUT_MALFORMED', 'QUALIFICATION_UNVERIFIED', 'QUALIFICATION_METADATA_LIMIT', 'DAILY_DATE_INVALID', 'QUOTE_QUALITY_UNVERIFIED', 'CONTEXT_TYPE_UNKNOWN', 'SUPERVISED_CAPTURE_ADMISSION_REQUIRED'})
    allowed |= {"BENCHMARK_VOLUME_COMPANION_UNVERIFIED", "BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT",
                "BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED", "BENCHMARK_VOLUME_COMPANION_VALUE_UNUSABLE"}
    if isinstance(exc, (CompletedContextError, BenchmarkCaptureRefused)) and str(exc) in allowed:
        return str(exc)
    return "SOURCE_REFUSED"


def _benchmark_scope(manager, client, epoch, generation, *, window_fingerprint=None, expected_accounts=None):
    from src.config.config_resolver import get_config
    from src.market_data.session_pct_change import covered_opening_window
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    from src.core.acquisition import checkpoint
    checkpoint()
    if os.environ.get("READONLY_BENCHMARK_CAPTURE") == BENCHMARK_PROFILE:
        from scripts.certification.pr1090_terminal_observation_supervisor import benchmark_conflict_check
        benchmark_conflict_check(Path(os.environ["PR1090_EVIDENCE_DIR"]).parent.parent)
    if (not isinstance(client, IbkrClient) or manager.existing_client is not client
            or type(client.client_id) is not int or client.client_id != 71
            or type(client.clientId) is not int or client.clientId != 71 or type(epoch) is not int
            or client._position_connection_epoch != epoch or not client.isConnected()
            or client._stop_event.is_set() or manager.connection_metadata()["connection_generation"] != generation
            or get_config("RUN_MODE_EFFECTIVE") != "READ_ONLY"
            or not get_config("IBKR_READONLY_ENABLED") or get_config("IBKR_API_WRITE_ALLOWED")):
        raise BenchmarkCaptureRefused("CAPTURE_SOURCE_SCOPE_CHANGED")
    with client._lock:
        accounts = tuple(client._managed_accounts)
        account_end = client._managed_accounts_event.is_set()
    if not account_end:
        raise _BenchmarkAccountScopeRefused("CALLBACK_MISSING")
    if not accounts:
        raise _BenchmarkAccountScopeRefused("CALLBACK_EMPTY")
    if len(accounts) > 1:
        raise _BenchmarkAccountScopeRefused("MULTIPLE_ACCOUNTS")
    # Admit the observed DU/DUK identifier formats only; the surrounding
    # native scope, operator PAPER attestation and read-only guards still apply.
    if not isinstance(accounts[0], str) or re.fullmatch(r"DUK?[0-9]+", accounts[0]) is None:
        raise _BenchmarkAccountScopeRefused("ACCOUNT_NOT_PAPER")
    if expected_accounts is not None and accounts != expected_accounts:
        raise _BenchmarkAccountScopeRefused("ACCOUNT_SCOPE_CHANGED")
    window = covered_opening_window(datetime.now(timezone.utc))
    if window is None or window.phase != "RTH_OPEN":
        raise BenchmarkCaptureRefused("CAPTURE_CALENDAR_UNKNOWN")
    if window_fingerprint is not None and window.fingerprint != window_fingerprint:
        raise BenchmarkCaptureRefused("CAPTURE_CALENDAR_CHANGED")
    return window


def _benchmark_aware_time(value):
    from datetime import datetime as DateTimeType

    try:
        stamp = DateTimeType.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(stamp, DateTimeType) and stamp.tzinfo is not None and stamp.utcoffset() is not None:
            return stamp
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _benchmark_snapshot_volume_gap(quote, quality, identity, client, epoch, assessed):
    from math import isfinite
    from src.domain.quote_freshness import quote_time_rejection

    if (quote.symbol not in {"SPY", "QQQ"} or quote.symbol != identity.symbol or quality.symbol != quote.symbol
            or quote.con_id != identity.con_id or quote.client_id != client.client_id
            or quote.connection_epoch != epoch or type(quote.request_id) is not int or quote.request_id <= 0
            or quote.snapshot_complete is not True or quote.completion_reason != "snapshot_end"
            or quote.market_data_type_confirmed is not True or quote.market_data_type != "LIVE"
            or quote.requested_market_data_type != "LIVE" or quote.returned_market_data_type != "LIVE"
            or quote.market_data_type_confirmation_source != "IBKR_MARKET_DATA_TYPE_CALLBACK"
            or quote.broker_errors or quote.volume is not None or quote.volume_evidence is not None
            or tuple(quality.missing_fields) != ("volume",)
            or tuple(quality.data_quality_flags) != ("MD_MISSING_VOLUME",)
            or tuple(quote.data_quality_flags) != ("MD_MISSING_VOLUME",)
            or quote.field_availability.get("volume") is not False
            or quote_time_rejection(quote.market_timestamp_utc, quote.timestamp_source, now=assessed)):
        return False
    prices = ("bid", "ask", "last", "close")
    if any(quote.field_availability.get(name) is not True
           or type(getattr(quote, name)) not in (int, float)
           or not isfinite(getattr(quote, name)) or getattr(quote, name) <= 0 for name in prices):
        return False
    started = _benchmark_aware_time(quote.request_started_at_utc)
    ended = _benchmark_aware_time(quote.snapshot_completed_at_utc)
    completed = _benchmark_aware_time(quote.request_completed_at_utc)
    type_received = _benchmark_aware_time(quote.market_data_type_received_at_utc)
    stamps = [_benchmark_aware_time(quote.field_received_at_utc.get(name))
              for name in (*prices, "market_timestamp")]
    omitted_at = _benchmark_aware_time(quote.missing_fields_observed_at_utc.get("volume"))
    return (quote.bid <= quote.ask and all(stamp is not None for stamp in (started, ended, completed, type_received, *stamps))
            and started <= ended <= completed <= quote.asof_utc <= assessed
            and started <= type_received <= ended and all(started <= stamp <= ended for stamp in stamps)
            and "volume" not in quote.field_received_at_utc and omitted_at == completed)


def _benchmark_native_volume_usable(raw):
    return type(raw) in (int, float) and 0 <= raw < 2**127 - 1


def _benchmark_companion_scope_facts(client, generation, window):
    from hashlib import sha256

    with client._lock:
        original_account_record = benchmark_json_bytes({
            "accounts": tuple(client._managed_accounts), "client_id": client.client_id,
            "SDK_client_id": client.clientId, "connection_epoch": client._position_connection_epoch,
            "scope": "ORIGINAL_NATIVE_MANAGED_ACCOUNTS",
        })
        return {
            "calendar_fingerprint": window.fingerprint,
            "account_scope_sha256": sha256(original_account_record).hexdigest(),
            "account_generation": getattr(client, "_managed_accounts_generation", 0),
            "connection_generation": generation,
        }


def acquire_benchmark_volume_companion(client, contract, quote, assessed, snapshot_scope, read_scope,
                                       *, history_expires_at):
    """Keep the original quote intact while observing one same-owner native volume stream."""
    from src.config.config_resolver import get_config
    from src.core.acquisition import bounded_timeout, checkpoint
    from src.domain.quote_freshness import quote_time_rejection
    from src.ibkr.market_data_client import _returned_market_data_type
    from src.strategies.statistical_intraday_momentum.signal_engine.features import BENCHMARK_COMPANION_MAX_SECONDS

    def require_scope():
        if read_scope() != snapshot_scope:
            raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")

    require_scope()
    checkpoint()
    began = datetime.now(timezone.utc)
    quote_stamp = _benchmark_aware_time(quote.market_timestamp_utc)
    if quote_time_rejection(quote_stamp, quote.timestamp_source, now=began):
        raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED")
    remaining_freshness = int(get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS")) - (began - quote_stamp).total_seconds()
    observation_budget = min(BENCHMARK_COMPANION_MAX_SECONDS, remaining_freshness,
                             (history_expires_at - began).total_seconds())
    if observation_budget <= 0:
        raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED")
    if getattr(client, "_requested_market_data_type_code", None) != 1:
        raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")
    limit = time.monotonic() + observation_budget
    ticker = client.reqMktData(contract, genericTickList="", snapshot=False, regulatorySnapshot=False)
    req = ticker.reqId
    completion = "interrupted"
    failure = "BENCHMARK_VOLUME_COMPANION_UNVERIFIED"
    try:
        while True:
            checkpoint()
            with client._lock, client._quote_trace._lock:
                if (not client.isConnected() or client._stop_event.is_set()
                        or client._position_connection_epoch != quote.connection_epoch
                        or getattr(client, "_managed_accounts_generation", 0) != snapshot_scope["account_generation"]
                        or client._request_id_conflicted(quote.request_id)
                        or client._request_id_conflicted(req) or ticker.contract is not contract
                        or client._ticker_by_req_id.get(req) is not ticker or req not in client._active_market_req_ids):
                    raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")
                remaining = limit - time.monotonic()
                copied_at = datetime.now(timezone.utc)
                if (copied_at >= history_expires_at
                        or quote_time_rejection(quote_stamp, quote.timestamp_source, now=copied_at)):
                    raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED")
                if (ticker.snapshotEnd or ticker.brokerErrors or ticker.mixedVolumeTickTypes
                        or getattr(ticker, "volumeNonLiveTypeObserved", False) or ticker.volumeTickType == 74):
                    raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")
                trace = client._quote_trace.requests.get(req, {})
                if (type(req) is not int or req <= quote.request_id or trace.get("snapshot") is not False
                        or trace.get("regulatory_snapshot") is not False or trace.get("generic_ticks") != ""
                        or trace.get("requested_type") != 1 or trace.get("con_id") != quote.con_id
                        or trace.get("connection_epoch") != quote.connection_epoch
                        or trace.get("send_outcome") != "SDK_RETURNED_NOT_BROKER_ACK"):
                    raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")
                if remaining <= 0:
                    raise BenchmarkCaptureRefused(failure)
                if (ticker.volumeTickType == 8 and _returned_market_data_type(ticker) == "LIVE"
                        and trace.get("tick_counts", {}).get("8:accepted", 0) > 0):
                    if _benchmark_native_volume_usable(ticker.volumeRawValue):
                        started_at = _benchmark_aware_time(ticker.requestStartedAt)
                        received_at = _benchmark_aware_time(ticker.fieldReceivedAt.get("volume"))
                        if (started_at is None or received_at is None
                                or not assessed <= started_at <= received_at <= copied_at):
                            raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED")
                        evidence = client.snapshot_volume_evidence(ticker, retain_for_calibration=False)
                        # P01 retains the fully qualified contract fields on its
                        # native receipt.  This older P02 companion schema is an
                        # exact, independently reviewed projection and must not
                        # change when the shared receipt grows.
                        companion_volume_fields = {
                            "raw_value", "source", "tick_type", "session_basis",
                            "symbol", "con_id", "security_type", "currency",
                            "primary_exchange", "request_id", "client_id",
                            "connection_epoch", "server_version", "sdk_distribution",
                            "received_at_utc", "market_timestamp_utc",
                            "market_data_status", "mixed_volume_tick_types",
                            "nonlive_type_observed", "broker_error_observed",
                            "unit", "unit_source", "shares",
                        }
                        evidence = {
                            field: evidence[field]
                            for field in companion_volume_fields
                        }
                        completion = "live_tick8_observed"
                        break
                    failure = "BENCHMARK_VOLUME_COMPANION_VALUE_UNUSABLE"
            client.waitOnUpdate(timeout=bounded_timeout(min(0.2, remaining)))
    finally:
        try:
            client.record_quote_completion(req, completion)
        finally:
            client.cancelMktData(req)
    with client._lock, client._quote_trace._lock:
        cleanup = client._quote_trace.requests.get(req, {}).get("cleanup") or {}
        if (cleanup.get("cancel_outcome") != "SDK_CANCEL_RETURNED_NOT_BROKER_ACK"
                or any(req in state for state in (client._active_market_req_ids, client._market_events,
                    client._market_data, client._ticker_by_req_id, client._request_type_by_req_id))
                or req in client._req_id_by_contract_key.values() or client._request_id_conflicted(req)):
            raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")
    stream_scope = read_scope()
    if stream_scope != snapshot_scope:
        raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")
    return {
        "snapshot_request_id": quote.request_id, "snapshot_assessed_at_utc": assessed.isoformat(),
        "snapshot_scope": snapshot_scope, "stream_scope": stream_scope, "request_mode": "STREAMING",
        "requested_market_data_type": "LIVE", "returned_market_data_type": "LIVE",
        "market_data_type_confirmed": True, "request_started_at_utc": started_at.isoformat(),
        "request_completed_at_utc": copied_at.isoformat(), "native_volume": evidence,
        "local_cancel_and_retirement_verified": True,
    }


class _RetainedDailyReference:
    """Existing resolver consumes one actual result; this facade never acquires."""
    source_name = "IBKR"

    def __init__(self, market_data_client, contract, identity, result):
        self.market_data_client = market_data_client
        self.contract, self.identity, self.result = contract, identity, result
        self.refused_fallbacks = []

    def qualifyContracts(self, contract):
        from src.market_data.candidate_identity import CandidateIdentity
        if CandidateIdentity.from_contract(contract) != self.identity:
            raise BenchmarkCaptureRefused("REFERENCE_IDENTITY_CHANGED")
        return [self.contract]

    def get_daily_bars(self, identity, *, lookback_days, use_rth=True, end_datetime=""):
        if identity != self.identity or lookback_days != 25:
            raise BenchmarkCaptureRefused("REFERENCE_IDENTITY_CHANGED")
        if use_rth is not True or end_datetime:
            self.refused_fallbacks.append({"dispatched": False, "reason": "FALLBACK_OUTSIDE_CAPTURE_SCOPE"})
            raise BenchmarkCaptureRefused("REFERENCE_FALLBACK_NOT_DISPATCHED")
        return self.result


def collect_benchmark_capture(*, manager, private_directory, shared_directory, _retain_original_client=None):
    """Bounded actual-owner collection; tests replace only synthetic transport facts.

    Call only from the explicitly supervised user-operated capture entrypoint.
    No Core, scanner, news, strategy, order or storage constructor is involved.
    """
    from hashlib import sha256
    from src.core.acquisition import acquisition_scope, acquisition_deadline, historical_enrichment_attempt, checkpoint
    from src.ibkr.market_data_client import HistoricalDataResult
    from src.market_data.candidate_identity import CandidateIdentity
    from src.market_data.market_data_snapshot_manager import MarketDataSnapshotManager
    from src.market_data.reference_resolver import CanonicalReferenceResolver, PersistentReferenceCache, ReferenceCacheSizeLimitError
    from src.adapters.data.historical_data_provider import get_intraday_bars
    from src.strategies.statistical_intraday_momentum.signal_engine.features import (
        build_completed_context, measure_completed_atr, offline_atr_report)
    from src.ibkr.evidence_safety import write_json
    private_directory, shared_directory = Path(private_directory), Path(shared_directory)
    private_directory.mkdir(parents=True, exist_ok=False)
    summary = {"profile": BENCHMARK_PROFILE, "assets": [], "capture_completed": False,
               "retention_complete": True, "approved_dataset": False,
               "ATR_admission": "UNKNOWN", "PAPER_READY": False}
    began = time.monotonic()
    try:
        with acquisition_scope(), acquisition_deadline(began + 180), historical_enrichment_attempt():
            if os.environ.get("READONLY_BENCHMARK_CAPTURE") == BENCHMARK_PROFILE:
                from scripts.certification.pr1090_terminal_observation_supervisor import benchmark_conflict_check
                benchmark_conflict_check(shared_directory.parent.parent)
            manager.pin_readonly_client_id(71, preserve_completed_accounts=True)
            client = manager.get_client()
            if _retain_original_client is not None:
                _retain_original_client(client)  # Cleanup reference only, not admission authority.
            epoch = client._position_connection_epoch
            generation = manager.connection_metadata()["connection_generation"]
            with client._lock:
                original_accounts = tuple(client._managed_accounts)
                original_account_generation = getattr(client, "_managed_accounts_generation", 0)
            original_window = _benchmark_scope(manager, client, epoch, generation, expected_accounts=original_accounts)
            summary["account_scope"] = benchmark_private_write(private_directory,"original-account-scope.json",benchmark_json_bytes(
                {"accounts":original_accounts,"client_id":client.client_id,"SDK_client_id":client.clientId,
                 "connection_epoch":epoch,"scope":"ORIGINAL_NATIVE_MANAGED_ACCOUNTS"}))
            market = manager.get_market_data_client()
            # Publish the already owned original client. This is the facade's
            # ordinary binding, never a fresh get_client/reconnection shortcut.
            if market.ib is None:
                market.ib = client  # Bind the actual existing owner; never reconnect.
            if market.ib is not client:
                raise BenchmarkCaptureRefused("CAPTURE_MARKET_OWNER_UNBOUND")
            for symbol in ("SPY", "QQQ"):
                row = {"symbol": symbol, "status": "REFUSED", "reason": "SOURCE_REFUSED"}
                summary["assets"].append(row)
                facts = {"symbol": symbol, "profile": BENCHMARK_PROFILE}
                started = time.monotonic()
                try:
                    with acquisition_deadline(min(began + 180, started + 60)):
                        window = _benchmark_scope(manager, client, epoch, generation,
                            window_fingerprint=original_window.fingerprint, expected_accounts=original_accounts)
                        contract = market.qualify_contract(symbol, expected_client=client,
                            expected_connection_epoch=epoch)
                        identity = CandidateIdentity.from_contract(contract)
                        metadata = market.get_contract_reference_metadata(contract)
                        facts.update(identity=asdict(identity), qualification=metadata)
                        if (getattr(contract,"symbol",None) != symbol or getattr(contract,"secType",None) != "STK"
                                or getattr(contract,"currency",None) != "USD"
                                or type(getattr(contract,"conId",None)) is not int or contract.conId <= 0
                                or identity.symbol != symbol or identity.sec_type != "STK" or identity.currency != "USD"
                                or type(identity.con_id) is not int or identity.con_id <= 0 or not metadata
                                or metadata.get("source") != "IBKR_CONTRACT_DETAILS"
                                or metadata.get("conId") != identity.con_id
                                or type(metadata.get("request_id")) is not int
                                or client._request_id_conflicted(metadata["request_id"])):
                            raise BenchmarkCaptureRefused("QUALIFICATION_UNVERIFIED")
                        qualification_raw = benchmark_json_bytes(facts)
                        benchmark_private_write(private_directory, symbol+"-qualification.json", qualification_raw)
                        if len(qualification_raw) > BENCHMARK_QUALIFICATION_LIMIT:
                            raise BenchmarkCaptureRefused("QUALIFICATION_METADATA_LIMIT")
                        _benchmark_scope(manager, client, epoch, generation, window_fingerprint=window.fingerprint, expected_accounts=original_accounts)
                        daily = market._history_request(contract, expected_client=client,
                            expected_connection_epoch=epoch,
                            endDateTime=window.current_open.strftime("%Y%m%d %H:%M:%S UTC"),
                            durationStr="25 D", barSizeSetting="1 day", whatToShow="TRADES", useRTH=True, formatDate=1)
                        facts["daily_history"] = asdict(daily)
                        if not isinstance(daily, HistoricalDataResult):
                            raise BenchmarkCaptureRefused("REFERENCE_SOURCE_TYPE_UNKNOWN")
                        benchmark_private_write(private_directory, symbol+"-daily.json",
                            benchmark_json_bytes(daily, retain_sdk_decimals=True))
                        # Native formatDate1 DAILY dates are original YYYYMMDD
                        # literals. Never trim a valid prefix from malformed data.
                        for bar in daily:
                            stamp = getattr(bar,"date",None)
                            if type(stamp) is not str or re.fullmatch(r"[0-9]{8}",stamp) is None:
                                raise BenchmarkCaptureRefused("DAILY_DATE_INVALID")
                            try:
                                datetime.strptime(stamp,"%Y%m%d")
                            except ValueError:
                                raise BenchmarkCaptureRefused("DAILY_DATE_INVALID") from None
                        retained = _RetainedDailyReference(market, contract, identity, daily)
                        facts["refused_reference_fallbacks"] = retained.refused_fallbacks
                        # Explicit fresh private cache; never the default repository cache.
                        resolver = CanonicalReferenceResolver(cache=PersistentReferenceCache(
                            private_directory/(symbol+"-reference-cache.json"), max_bytes=BENCHMARK_CACHE_LIMIT))
                        try:
                            reference = resolver.resolve(identity=identity, provider=retained,
                                session_label="RTH_OPEN", current_volume=None, intraday_avg_volume_20d=None,
                                current_last_price=None, rth_open_price=None, rth_close_price=None,
                                ibkr_change_pct=None, persisted_pct_change=None)
                        except ReferenceCacheSizeLimitError as exc:
                            raise BenchmarkCaptureRefused("PRIVATE_SIZE_LIMIT") from exc
                        facts.update(reference=asdict(reference), refused_reference_fallbacks=retained.refused_fallbacks)
                        _benchmark_scope(manager, client, epoch, generation, window_fingerprint=window.fingerprint, expected_accounts=original_accounts)
                        history = get_intraday_bars(symbol=symbol, timeframe="1m", limit=50,
                            completed_opening=True, expected_client=client,
                            expected_connection_epoch=epoch, qualified_contract=contract, expected_identity=identity)
                        facts["opening_history"] = asdict(history)
                        benchmark_private_write(private_directory, symbol+"-opening.json",
                            benchmark_json_bytes(history, retain_sdk_decimals=True))
                        quote_window = _benchmark_scope(manager, client, epoch, generation,
                            window_fingerprint=window.fingerprint, expected_accounts=original_accounts)
                        snapshot_scope = _benchmark_companion_scope_facts(client, generation, quote_window)
                        quote, quality = MarketDataSnapshotManager(market).get_snapshot(contract,
                            expected_client=client, expected_connection_epoch=epoch, single_attempt=True,
                            require_complete=True)
                        # This original contemporaneous time is taken immediately
                        # after quote completion, before persistence/next asset.
                        assessed = datetime.now(timezone.utc)
                        from copy import deepcopy
                        facts.update(quote=asdict(quote), quality=asdict(quality), assessed_at=assessed,
                            quote_original_diagnostics=deepcopy(market.last_snapshot_debug))
                        benchmark_private_write(private_directory, symbol+"-quote.json", benchmark_json_bytes(
                            {"quote":facts["quote"],"quality":facts["quality"],"assessed_at":assessed,
                             "original_diagnostics":facts["quote_original_diagnostics"]}))
                        # Private diagnostic only. Keep the final clock after all scope checks.
                        scope_seconds = {}
                        facts["quote_scope_seconds"] = scope_seconds
                        scope_started = time.monotonic()
                        _benchmark_scope(manager, client, epoch, generation, window_fingerprint=window.fingerprint, expected_accounts=original_accounts)
                        scope_seconds["after_snapshot"] = time.monotonic() - scope_started
                        guard = getattr(reference, "_history_ownership_guard", None)
                        if not callable(guard) or not guard() or any(
                            type(request_id) is not int or client._request_id_conflicted(request_id)
                            for request_id in (daily.request_id, history.request_id)):
                            raise BenchmarkCaptureRefused("HISTORY_OWNERSHIP_UNKNOWN")
                        assessment = assessed
                        schema = "P02_ATR_OFFLINE_V1"
                        if MarketDataSnapshotManager.clean_snapshot({symbol:quote},{symbol:quality},symbol) is not None:
                            context = build_completed_context(history=history, identity=identity,
                                quote=quote, reference=reference, assessed_at=assessment)
                        else:
                            if not _benchmark_snapshot_volume_gap(quote, quality, identity, client, epoch, assessed):
                                raise BenchmarkCaptureRefused("QUOTE_QUALITY_UNVERIFIED")
                            if history.status != "COMPLETE_BARS" or history.end_received is not True:
                                raise BenchmarkCaptureRefused("HISTORY_REQUEST_UNVERIFIED")
                            history_end = _benchmark_aware_time(history.completed_at_utc)
                            if history_end is None or history_end > _benchmark_aware_time(quote.request_started_at_utc):
                                raise BenchmarkCaptureRefused("HISTORY_CLOCK_CONFLICT")
                            last_bar = _benchmark_aware_time(history[-1].timestamp) if history else None
                            if last_bar is None:
                                raise BenchmarkCaptureRefused("HISTORY_STALE_OR_FUTURE")
                            last_bar_end = last_bar + timedelta(minutes=1)
                            history_expires_at = min(last_bar_end + timedelta(seconds=60), window.opening_end)
                            if not last_bar_end <= assessed < history_expires_at:
                                raise BenchmarkCaptureRefused("HISTORY_STALE_OR_FUTURE")
                            if (snapshot_scope["account_scope_sha256"] != summary["account_scope"]["sha256"]
                                    or snapshot_scope["account_generation"] != original_account_generation):
                                raise BenchmarkCaptureRefused("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")
                            from src.strategies.statistical_intraday_momentum.signal_engine.features import (
                                BENCHMARK_COMPANION_INPUT_SCHEMA, build_benchmark_completed_context)

                            from src.config.config_resolver import get_config
                            facts["quote_max_age_seconds"] = int(get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS"))

                            def read_companion_scope():
                                started_scope = time.monotonic()
                                current = _benchmark_scope(manager, client, epoch, generation,
                                    window_fingerprint=window.fingerprint, expected_accounts=original_accounts)
                                result_scope = _benchmark_companion_scope_facts(client, generation, current)
                                scope_seconds["before_stream" if "before_stream" not in scope_seconds else "after_stream"] = (
                                    time.monotonic() - started_scope)
                                return result_scope

                            companion = acquire_benchmark_volume_companion(
                                client, contract, quote, assessed, snapshot_scope, read_companion_scope,
                                history_expires_at=history_expires_at)
                            assessment = datetime.now(timezone.utc)
                            facts["quote_final_assessed_at"] = assessment.isoformat()
                            facts["volume_companion"] = companion
                            row["volume_companion"] = benchmark_private_write(private_directory,
                                symbol+"-volume-companion.json", benchmark_json_bytes(companion))
                            if not guard() or any(client._request_id_conflicted(request_id)
                                for request_id in (daily.request_id, history.request_id, quote.request_id)):
                                raise BenchmarkCaptureRefused("HISTORY_OWNERSHIP_UNKNOWN")
                            context = build_benchmark_completed_context(history=history, identity=identity,
                                quote=quote, reference=reference, volume_companion=companion, assessed_at=assessment)
                            schema = BENCHMARK_COMPANION_INPUT_SCHEMA
                        measure_completed_atr(context, assessed_at=assessment)
                        source = {"schema": schema, "dataset_id": symbol+"-"+window.target_session,
                            "classification": "MARKET_UNVERIFIED", "sessions": [{
                                "source_facts": context.source_facts, "assessed_at": assessment.isoformat(),
                                "expected_source_sha256": context.source_fingerprint,
                                "expected_derived_sha256": context.derived_fingerprint}]}
                        canonical = benchmark_json_bytes(source)
                        if len(canonical) > BENCHMARK_INPUT_LIMIT:
                            benchmark_private_write(private_directory, symbol+"-input-refused.json", benchmark_json_bytes(
                                {"retention_complete":False,"reason":"OFFLINE_BYTES_INVALID",
                                 "bytes":len(canonical),"sha256":sha256(canonical).hexdigest()}))
                            raise BenchmarkCaptureRefused("OFFLINE_BYTES_INVALID")
                        report = offline_atr_report(canonical, expected_sha256=sha256(canonical).hexdigest())
                        input_commitment = benchmark_private_write(private_directory, symbol+"-offline-input.json", canonical)
                        report_commitment = benchmark_private_write(private_directory, symbol+"-offline-report.json", report)
                        row.update(status="MEASUREMENT_RECORDED", reason=None,
                            input=input_commitment, report=report_commitment,
                            completed_1m=len(history), quote_available=True, costs_available=False)
                        if schema != "P02_ATR_OFFLINE_V1":
                            row["quote_volume_source"] = "LIVE_STREAM_COMPANION"
                except Exception as exc:
                    # Only bounded reason enums are public. Preserve complete
                    # original exception/source details under PRIVATE below.
                    row["reason"] = _benchmark_reason(exc)
                    if market.last_snapshot_debug.get("requested_symbol") == symbol:
                        from copy import deepcopy
                        facts["market_diagnostics_at_refusal"] = deepcopy(market.last_snapshot_debug)
                    facts["error"] = {"type": type(exc).__name__, "detail": str(exc)}
                    if exc.__cause__ is not None:
                        facts["error"]["cause"] = {"type":type(exc.__cause__).__name__,"detail":str(exc.__cause__)}
                    if row["reason"] in {"PRIVATE_SIZE_LIMIT", "OFFLINE_BYTES_INVALID", "QUALIFICATION_METADATA_LIMIT"}:
                        summary["retention_complete"] = False
                        raise
                finally:
                    facts["elapsed_seconds"] = time.monotonic() - started
                    try:
                        raw = benchmark_json_bytes(facts, retain_sdk_decimals=True)
                    except (ValueError, TypeError):
                        # Malformed source values stay distinguishable; they are
                        # raw diagnostic representations, never offline inputs.
                        raw = json.dumps(_json_safe(facts), sort_keys=True, default=repr).encode()
                    row["raw"] = benchmark_private_write(private_directory, symbol+"-raw.json", raw)
                    checkpoint()
                _benchmark_scope(manager, client, epoch, generation, window_fingerprint=original_window.fingerprint, expected_accounts=original_accounts)
            summary["capture_completed"] = True
    except BaseException as exc:
        summary["capture_completed"] = False
        summary["retention_complete"] = False
        summary["reason"] = _benchmark_reason(exc)
        if isinstance(exc, _BenchmarkAccountScopeRefused):
            summary["account_scope_status"] = exc.status
        if isinstance(exc, BenchmarkCaptureRefused) and str(exc) in {"PRIVATE_SIZE_LIMIT", "OFFLINE_BYTES_INVALID"}:
            summary["retention_complete"] = False
        raise
    finally:
        summary["elapsed_seconds"] = time.monotonic() - began
        write_json(shared_directory/"benchmark-capture-summary.json", summary)
    return summary


def _benchmark_capture_requests_retired(client):
    """Observe existing original native request owners, never clear their facts."""
    if client is None:
        return True  # No client was ever published to this attempt.
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    if not isinstance(client, IbkrClient):
        return False
    with client._lock:
        if any(getattr(client, name) for name in ("_historical_states", "_historical_events",
                "_historical_data", "_active_market_req_ids", "_ticker_by_req_id", "_market_events",
                "_pending_request_allocations")):
            return False
        # Completed qualification evidence is retained by its owner. Do not
        # call it active, delete it, or infer an end from socket closure.
        events = client._contract_events
        if any(not event.is_set() for event in events.values()):
            return False
        if any(kind != "CONTRACT_DETAILS" or request_id not in events
               for request_id, kind in client._request_type_by_req_id.items()):
            return False
    return True


def _benchmark_disconnect_original(manager, client):
    if client is None:
        return manager.existing_client is None
    if manager.existing_client is not client:
        # Retire only our retained original. Never disconnect a replacement.
        client.disconnect()
        return False
    manager.disconnect(reason="benchmark_capture_shutdown")
    thread = client._thread
    return (manager.existing_client is None and not client.isConnected()
            and not (thread is not None and thread.is_alive()))


def run_benchmark_capture_entrypoint():
    from src.runtime.process_identity import HANDSHAKE_PATH, HANDSHAKE_NONCE, HANDSHAKE_ACK, publish_runtime_identity
    from src.ibkr.shutdown_evidence import ShutdownEvidence
    from src.ibkr.evidence_safety import finish_console_protection, install_console_protection, write_json
    from src.ibkr.mutation_audit import snapshot, require_zero_attempts
    from src.adapters.brokers.ibkr.ibkr_connection_manager import get_shared_ibkr_connection_manager
    if not all(os.environ.get(key) for key in (HANDSHAKE_PATH, HANDSHAKE_NONCE, HANDSHAKE_ACK,
            "PR1090_EVIDENCE_DIR", "READONLY_ADMISSION_TOKEN")) or os.environ.get("READONLY_BENCHMARK_CAPTURE") != "BENCHMARK_CAPTURE_V1":
        raise BenchmarkCaptureRefused("SUPERVISED_CAPTURE_ADMISSION_REQUIRED")
    publish_runtime_identity()
    install_console_protection()
    output = Path(os.environ["PR1090_EVIDENCE_DIR"])
    private = output.parent.parent/"private"/"capture"
    env = build_safe_readonly_env()
    apply_readonly_runtime_overrides(env)
    if any(env.get(key) != wanted for key, wanted in {
        "IBKR_HOST":"127.0.0.1", "IBKR_PORT":"7497", "IBKR_CLIENT_ID":"71",
        "NEWS_ENABLED":"false", "NEWS_MAINTENANCE_ENABLED":"false"}.items()):
        raise BenchmarkCaptureRefused("CAPTURE_CONFIGURATION_MISMATCH")
    proof = ShutdownEvidence(runtime_profile=BENCHMARK_PROFILE)
    success = False
    original_client = None
    manager = get_shared_ibkr_connection_manager(readonly_enabled=True)
    def retain_original(client):
        nonlocal original_client
        if original_client is not None:
            raise BenchmarkCaptureRefused("CAPTURE_SOURCE_SCOPE_CHANGED")
        original_client = client
    try:
        collect_benchmark_capture(manager=manager, private_directory=private,
            shared_directory=output, _retain_original_client=retain_original)
        require_zero_attempts(snapshot())
        success = True
    except BaseException as exc:
        # No provider detail is written into the public terminal receipt.
        print("BENCHMARK_CAPTURE_REFUSED", type(exc).__name__, str(exc), file=sys.stderr)
    finally:
        proof.record("GRACEFUL_STOP_REQUESTED", completed=True)
        proof.record("SHUTDOWN_STARTED", completed=True)
        # Requests live in lexical source/acquisition scopes; native disconnect
        # owns retirement and thread cleanup. Completion is checked independently.
        proof.attempt("manager_disconnect", lambda: _benchmark_disconnect_original(manager, original_client))
        proof.attempt("capture_requests.retired", lambda: _benchmark_capture_requests_retired(original_client))
        proof.attempt("console_flush", finish_console_protection)
        proof.record("SHUTDOWN_COMPLETE", completed=all(x["completed"] for x in proof.hooks))
        proof.record("TERMINAL_FLUSHED", completed=True)
        payload = proof.payload()
        source_summary = output/"benchmark-capture-summary.json"
        if source_summary.exists():
            # Commitment was issued from the original managed-account callback
            # scope before any data acquisition, not selected by the auditor.
            payload["capture_account_scope"] = json.loads(source_summary.read_text()).get("account_scope")
        try:
            benchmark_private_write(private,"shutdown-private.json",benchmark_json_bytes(payload))
        except Exception:
            success = False
            source_summary = output/"benchmark-capture-summary.json"
            if source_summary.exists():
                saved = json.loads(source_summary.read_text())
                saved.update(retention_complete=False,capture_completed=False,reason="PRIVATE_SIZE_LIMIT")
                write_json(source_summary,saved)
        for hook in payload["hooks"]:
            hook.pop("error", None)
        for event in payload["events"]:
            event.pop("error", None)
        write_json(output/"shutdown_evidence.json", payload)
    return 0 if success and all(x["completed"] for x in proof.hooks) else 2

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run PR1040 real READ_ONLY Ross runtime observation adapter.")
    parser.add_argument("--operator", required=False)
    parser.add_argument("--benchmark-capture", action="store_true")
    parser.add_argument("--cycle-id", type=int, default=1)
    parser.add_argument("--observation-output", type=Path, default=DEFAULT_OBSERVATION_OUTPUT)
    parser.add_argument("--raw-output-dir", type=Path, default=DEFAULT_RAW_OUTPUT_DIR)
    parser.add_argument("--validated-output-dir", type=Path, default=DEFAULT_VALIDATED_OUTPUT_DIR)
    parser.add_argument("--validate-with-pr1039", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--max-observation-symbols", type=int, default=DEFAULT_MAX_OBSERVATION_SYMBOLS)
    parser.add_argument("--max-observation-seconds", type=float, default=DEFAULT_MAX_OBSERVATION_SECONDS)
    parser.add_argument("--max-snapshot-failures", type=int, default=DEFAULT_MAX_SNAPSHOT_FAILURES)
    parser.add_argument("--observation-symbols", type=parse_observation_symbols, default=[])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from src.ibkr.evidence_safety import install_console_protection, capture_console, scan_artifacts, write_text
    from src.ibkr.mutation_audit import snapshot, require_zero_attempts
    install_console_protection()
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.benchmark_capture:
        if list(sys.argv[1:] if argv is None else argv) != ["--benchmark-capture"]:
            parser.error("Benchmark capture accepts no source/scope overrides")
        return run_benchmark_capture_entrypoint()
    if not args.operator:
        parser.error("--operator is required for ordinary observation")
    env = build_safe_readonly_env()
    scope = build_operator_observation_scope(
        max_observation_symbols=args.max_observation_symbols,
        max_observation_seconds=args.max_observation_seconds,
        max_snapshot_failures=args.max_snapshot_failures,
        observation_symbols=args.observation_symbols)
    evidence = None
    error = None
    shutdown = {}
    audit_cleanup = {}
    output = args.observation_output.parent
    with capture_console(output):
        try:
            evidence = collect_real_readonly_runtime_evidence(
                operator=args.operator, env=env, cycle_id=args.cycle_id,
                operator_observation_scope=scope)
        except BaseException as exc:
            error = type(exc).__name__ + ": " + str(exc)
        finally:
            shutdown = _cleanup_scanner_runtime_after_observation()
            if evidence is not None and shutdown.get("status") == "ok":
                try:
                    evidence.broker_after = _broker_snapshot()
                except BaseException as exc:
                    error = type(exc).__name__ + ": " + str(exc)
                finally:
                    audit_cleanup = _cleanup_scanner_runtime_after_observation()
            _write_json(output / "terminal_cleanup.json", {
                "strategy_cleanup": shutdown, "audit_cleanup": audit_cleanup,
                "mutation_attempts": snapshot(), "error": error,
                "runtime_process_exit": "REQUIRES_EXTERNAL_SUPERVISOR"})
        if error is not None or evidence is None:
            print("[PR1040][ABORT] " + str(error), file=sys.stderr)
            return 2
        require_zero_attempts(snapshot())
        if shutdown.get("status") != "ok" or audit_cleanup.get("status") != "ok":
            return 2
        spec = build_pr1039_observation_input(evidence)
        spec["analytics_storage_artifact"]["artifact_paths"] = [str(args.observation_output)]
        spec["shutdown_diagnostics"] = shutdown
        spec["final_audit_cleanup"] = audit_cleanup
        # A bounded adapter cannot witness its own terminal process state.
        spec["final_verdict"]["TERMINAL_CERTIFICATION"] = "PENDING_EXTERNAL_PROCESS_EXIT_PROOF"
        write_observation_input(args.observation_output, spec)
        if args.validate_with_pr1039:
            validate_with_pr1039(observation_input=args.observation_output,
                raw_output_dir=args.raw_output_dir, validated_output_dir=args.validated_output_dir,
                operator=args.operator, env=env, force=args.force)
    scan = scan_artifacts(output)
    _write_json(output / "sensitive_token_scan.json", scan)
    return 0 if scan["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
