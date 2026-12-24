"""
Core Orchestrator for PHASE 3 — Skeleton System (Teaching-First).

This file only outlines the conceptual flow of the trading system and contains
no real trading logic, integrations, or data handling. It exists solely to make
the system stages and their order easy to follow during this teaching phase.
"""
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time
from threading import Lock, Thread
from uuid import uuid4
from typing import Dict, List, Optional, Set, Tuple

from src.brokers import IbkrLiveBroker, SimBroker
from src.adapters.brokers.ibkr.ibkr_order_translator import IBAPI_AVAILABLE
from src.config.config_resolver import emit_config_event, get_config, get_config_record
from src.config.runtime_config import (
    EventReplayMode,
    RunMode,
    get_clean_start_timeout_seconds,
    get_daily_loss_hard_limit,
    get_daily_loss_warning_limit,
    get_force_clean_start,
    get_ibkr_api_write_allowed,
    get_ibkr_order_submission_enabled,
    get_ibkr_order_translation_enabled,
    get_ibkr_paper_port,
    get_ibkr_readonly_enabled,
    get_run_mode,
    get_scanner_mode,
)
from src.config.system_config import get_current_market_session
from src.core.active_trade_registry import ActiveTrade, ActiveTradeRegistry
from src.core.engines.position_management_engine import ManagedPosition, PositionManagementEngine
from src.core.engines.trade_lifecycle_engine import LifecycleEvent, TradeLifecycleEngine
from src.core.portfolio import BrokerPositionSnapshotAdapter, PortfolioArbitrator, PortfolioState
from src.core.analytics_authority import AnalyticsAuthority
from src.core.autonomous_live_certification_authority import AutonomousLiveCertificationAuthority
from src.core.daily_risk_governor import DailyRiskGovernor
from src.core.event_collector import EventCollector
from src.core.strategy_arbitration_authority import (
    StrategyArbitrationAuthority,
    StrategyArbitrationDecision,
)
from src.market_data.float_provider import FloatProvider
from src.data.manual_focus_loader import ManualFocusConfig
from src.core.faults import (
    RecoveryAction,
    classify_exception,
    decide_recovery_action,
    fault_to_payload,
)
from src.core.stop_controller import StopController, StopMode
from src.core.performance_registry import PerformanceRegistry
from src.core.paper_release import PaperRelease
from src.core.replay_engine import ReplayEngine
from src.core.trace_bus import TraceBus
from src.core.decision_trace import DecisionTraceStore, SymbolDecisionTrace
from src.execution.execution_engine import ExecutionEngine
from src.execution.autonomous_recovery_authority import AutonomousRecoveryAuthority
from src.execution.clean_start_session import enforce_clean_start_session
from src.execution.dev_tools.flatten_positions import force_flatten_all_positions
from src.execution.execution_providers import IbkrExecutionProvider, PaperExecutionProvider
from src.execution.position_truth import (
    PositionTruthSnapshot,
    PositionTruthVerdict,
    PositionTruthConfig,
    collect_broker_position_snapshot,
    collect_system_position_snapshot,
    empty_position_truth_snapshot,
    healthy_position_truth_verdict,
    reconcile_position_truth,
)
from src.execution.recovery_engine import apply_recovery_actions, build_recovery_plan
from src.execution.trade_management_engine import TradeManagementEngine
from src.core.managers import (
    ConnectionManager,
    MarketDataSnapshotManager,
    RuntimeModeManager,
    ScannerDiagnosticsManager,
)
from src.execution.trade_exit_engine import ShutdownExecutionContext, TradeExitEngine
from src.learning.scheduler import LearningScheduler
from src.market_data.market_data_hub import MarketDataHub
from src.market_data.market_data_price_feed import MarketDataPriceFeed
from src.performance.strategy_performance import StrategyPerformanceTracker
from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import ExecutionResult, RiskDecision, TradeIntent, TradeRecord
from src.patterns.pattern_engine import PatternEngine
from src.risk.risk_engine import RiskEngine
from src.core.pipeline_audit import PipelineAudit, TerminalOutcome
from src.core.intent import build_decision_artifact, build_execution_intent
from src.e22.strategy_scalability_and_arbitration import (
    E22PolicyConfig,
    apply_e22_arbitration_layer,
)
from src.scanner.contracts import StockSelectionPolicy
from src.scanner.scanner_contract import ScannerRequest, scanner_request_from_policy
from src.scanner.ranking_registry import resolve_watchlist_selector
from src.scanner.result_models import CandidateMetrics
from src.strategy_policy_v2.consumption import (
    FocusBuilderV2,
    RankingEngineV2,
    SelectionEngineV2,
    WatchlistBuilderV2,
    candidates_metrics_to_v2,
)
from src.strategy_policy_v2.flags import is_policy_v2_enabled_for_strategy
from src.strategy_policy_v2.policy_v2 import StrategyPolicyV2
from src.strategy_policy_v2.registry import resolve_policy_v2
from src.core.acquisition import AcquisitionCancelled, AcquisitionDeadlineExceeded, acquisition_scope, checkpoint
from src.scanner.scanner_runner import run_scanner_cycle, reassess_ross_watchlist
from src.scanner.providers.base import ProviderConnectionError
from src.scanner.providers.mock_provider import MockScannerProvider
from src.market_data.session_pct_change import canonical_session_label, normalize_session_label, resolve_market_session_context
from src.core.time.calendar_session import resolve_calendar_session
from src.core.time.trading_windows import (
    TradingWindowDecision,
    build_trading_window_policy,
    format_tha_source_log,
    resolve_trading_window_decision,
)
from src.sim.clock import SimClock, WallClock
from src.sim.price_feed import DeterministicPriceFeed
from src.signals.signal_engine_v1 import SignalEngineV1
from src.storage.storage_engine import StorageEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategy.exit_signal import ExitSignal
from src.strategy_portfolio.adapters.ross_momentum_adapter import (
    ross_trade_intents_to_decision_intents,
)
from src.prep.premarket_prep import PreMarketPrepEngine
from src.prep.premarket_prep_artifact import (
    CANONICAL_PREP_ARTIFACT_PATH,
    load_canonical_premarket_prep_artifact,
    write_premarket_prep_artifact,
    write_canonical_premarket_prep_artifact,
)
from src.events.event_invariants import check_invariants, EventInvariantError
from src.strategies.ross_momentum.strategy_context_schema import (
    StrategyContext,
    SymbolContext,
    SymbolIndicators,
    SymbolMarketData,
)
from src.strategies.ross_momentum.strategy_policy import (
    RossMomentumPolicy,
    StockSelectionSpec,
    UniverseSource,
    stock_selection_policy_for_session_phase,
)
from src.strategies.ross_momentum.policy import (
    log_fallback_intent_blocked,
    log_no_setup_no_trade,
    log_validation_override_active,
    synthetic_intent_allowed,
)
from src.strategies.statistical_intraday_momentum.strategy_policy import (
    StatisticalIntradayMomentumPolicy,
    statistical_stock_selection_spec,
)
from src.strategies.mean_reversion.scanner_policy import (
    MeanReversionScannerPolicy,
    mean_reversion_stock_selection_spec,
)
from src.strategies.strategy_registry import StrategyRegistry, build_default_registry
from src.utils.time_utils import market_session_phase, to_ny_time, to_uk_time
from src.utils.pipeline_trace import (
    intent_stage_seen,
    pipeline_trace,
    reset_pipeline_trace_cycle,
)
from src.regime.layer import RegimeLayer


def _resolve_project_root() -> Path:
    """
    Resolve repository root deterministically.

    Expected structure:

        repo_root/
            src/
            config/
            data/
    """
    current = Path(__file__).resolve()

    for parent in current.parents:
        if (parent / "config").exists() and (parent / "src").exists():
            return parent

    # fallback (should never happen but prevents runtime crash)
    return Path.cwd()


PROJECT_ROOT = _resolve_project_root()
MANUAL_FOCUS_PATH = PROJECT_ROOT / "config" / "manual_focus.json"


def _disabled_manual_focus_config(
    *,
    effective_source: str = "DISABLED",
    configured_enabled: bool | None = None,
    configured_symbol_count: int | None = None,
    reload_seconds: int = 60,
) -> ManualFocusConfig:
    return ManualFocusConfig(
        enabled=False,
        manual_focus=[],
        max_manual_symbols=0,
        live_reload_seconds=max(1, int(reload_seconds or 60)),
        effective_source=effective_source,
        configured_enabled=configured_enabled,
        configured_symbol_count=configured_symbol_count,
    )


def _manual_focus_enabled_override() -> tuple[bool | None, str]:
    try:
        record = get_config_record("MANUAL_FOCUS_ENABLED")
    except Exception as exc:
        raw = os.environ.get("MANUAL_FOCUS_ENABLED")
        if raw is None or raw.strip() == "":
            return None, "JSON_CONFIG"
        normalized = raw.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True, "ENV:MANUAL_FOCUS_ENABLED"
        if normalized in {"0", "false", "no", "off"}:
            return False, "ENV:MANUAL_FOCUS_ENABLED"
        print(f"[MANUAL_FOCUS][AUTHORITY_WARN] invalid_env={raw!r} err={exc} action=FAIL_CLOSED")
        return False, "ENV:MANUAL_FOCUS_ENABLED_INVALID_FAIL_CLOSED"

    if record.value is None:
        return None, "JSON_CONFIG"
    source = f"{record.source}:{record.env or 'MANUAL_FOCUS_ENABLED'}"
    return bool(record.value), source


def _manual_focus_config_from_dict(
    payload: dict,
    *,
    enabled_override: bool | None = None,
    effective_source: str = "JSON_CONFIG",
) -> ManualFocusConfig:
    configured_enabled = bool(payload.get("enabled", True))
    enabled = configured_enabled if enabled_override is None else bool(enabled_override)
    raw_symbols = payload.get("manual_focus", [])
    if not isinstance(raw_symbols, list):
        raw_symbols = []

    deduped_symbols: list[str] = []
    for symbol in raw_symbols:
        normalized = str(symbol or "").strip().upper()
        if not normalized or normalized in deduped_symbols:
            continue
        deduped_symbols.append(normalized)

    max_manual_symbols = int(payload.get("max_manual_symbols", 5))
    if max_manual_symbols < 0:
        max_manual_symbols = 0
    deduped_symbols = deduped_symbols[:max_manual_symbols]
    effective_symbols = deduped_symbols if enabled else []

    live_reload_seconds = int(payload.get("live_reload_seconds", 60))
    if live_reload_seconds <= 0:
        live_reload_seconds = 60

    return ManualFocusConfig(
        enabled=enabled,
        manual_focus=effective_symbols,
        max_manual_symbols=max_manual_symbols if enabled else 0,
        live_reload_seconds=live_reload_seconds,
        effective_source=effective_source,
        configured_enabled=configured_enabled,
        configured_symbol_count=len(deduped_symbols),
    )


def load_manual_focus_config() -> ManualFocusConfig:
    path = MANUAL_FOCUS_PATH
    enabled_override, authority_source = _manual_focus_enabled_override()

    if not path.exists():
        print(f"[MANUAL_FOCUS][CONFIG_MISSING] path={path}")
        source = authority_source if enabled_override is not None else "CONFIG_MISSING"
        cfg = _disabled_manual_focus_config(effective_source=source)
        print(
            "[MANUAL_FOCUS][EFFECTIVE] "
            f"enabled={cfg.enabled} source={cfg.effective_source} symbols=[] "
            "configured_enabled=None configured_symbol_count=0"
        )
        return cfg

    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)

        print(f"[MANUAL_FOCUS][CONFIG_PATH] {path}")

        if not isinstance(payload, dict):
            print(f"[MANUAL_FOCUS][CONFIG_ERROR] invalid_schema={type(payload).__name__}")
            source = authority_source if enabled_override is not None else "CONFIG_ERROR"
            return _disabled_manual_focus_config(effective_source=source)

        cfg = _manual_focus_config_from_dict(
            payload,
            enabled_override=enabled_override,
            effective_source=authority_source,
        )
        print(
            "[MANUAL_FOCUS][EFFECTIVE] "
            f"enabled={cfg.enabled} source={cfg.effective_source} symbols={cfg.manual_focus} "
            f"configured_enabled={cfg.configured_enabled} "
            f"configured_symbol_count={cfg.configured_symbol_count}"
        )
        return cfg

    except Exception as e:
        print(f"[MANUAL_FOCUS][CONFIG_ERROR] {e}")
        source = authority_source if enabled_override is not None else "CONFIG_ERROR"
        return _disabled_manual_focus_config(effective_source=source)


def _report_strategy_input_skip(watchlist_symbols, focus_symbols):
    reason = ("EMPTY_WATCHLIST" if not watchlist_symbols else
              "NO_FOCUS_CANDIDATES" if not focus_symbols else "NO_STRATEGY_INPUTS")
    print(f"[PIPELINE][SKIP] reason={reason} watchlist_count={len(watchlist_symbols)} "
          f"focus_count={len(focus_symbols)}")


def _report_intent_absence(focus_count, violations):
    """Empty Focus/no trigger are ordinary no-trade outcomes, not pipeline faults."""
    if violations:
        print("[FATAL] PIPELINE BROKEN — REQUIRED INTENT CONTRACT VIOLATED")
    else:
        reason = "NO_FOCUS_CANDIDATES" if not focus_count else "NO_QUALIFIED_INTENT"
        print(f"[PIPELINE][NO_INTENT] reason={reason}")


class RuntimeSafetyError(RuntimeError):
    """Raised when a runtime safety gate is violated."""


def build_orchestrator_strategy_registry(
    enabled_strategy_ids: Optional[List[str]] = None,
) -> StrategyRegistry:
    """Expose the canonical registry for orchestrator integration smoke tests."""
    return build_default_registry(enabled_strategy_ids=enabled_strategy_ids)


@dataclass
class StrategyCadenceCache:
    symbols: list[str] = field(default_factory=list)
    timestamp_utc: datetime | None = None
    rows: list[object] = field(default_factory=list)
    authority: str = "UNINITIALIZED"
    authority_reason: str | None = None


@dataclass
class StrategyCadenceState:
    top_n: StrategyCadenceCache = field(default_factory=StrategyCadenceCache)
    watchlist: StrategyCadenceCache = field(default_factory=StrategyCadenceCache)
    focus: StrategyCadenceCache = field(default_factory=StrategyCadenceCache)
    scanner_payload: dict = field(default_factory=dict)
    scanner_payload_timestamp_utc: datetime | None = None
    scanner_cooldown_until_utc: datetime | None = None


class CoreOrchestrator:
    _MANUAL_SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")

    def __init__(self):
        print("[INFO] Core Orchestrator initialised.")
        self.runtime_mode_manager = RuntimeModeManager.resolve()
        self.run_mode = self.runtime_mode_manager.resolved_mode
        self.execution_enabled = self.runtime_mode_manager.allow_orders
        self.ibkr_api_write_allowed = bool(get_config("IBKR_API_WRITE_ALLOWED"))
        self.replay_mode = self.runtime_mode_manager.event_replay_mode
        print(f"[BOOT] Runtime mode resolved: {self.runtime_mode_manager.describe()}")
        # Defer IBKR invariant enforcement to actual usage boundary
        if self._should_enforce_ibkr_runtime():
            try:
                self._enforce_runtime_invariants()
            except RuntimeError as e:
                print(f"[CONFIG WARNING] {e}")
        if not self.execution_enabled:
            print("[SAFETY] EXECUTION: HARD DISABLED")
            print("[SAFETY] ORDER ROUTING: BLOCKED")
            if self.run_mode == RunMode.LIVE:
                print("[MODE] LIVE_READ_ONLY active — execution disabled")
        if self.run_mode == RunMode.PAPER:
            print("[SAFETY] PAPER-EXECUTION MODE ACTIVE")
        if self.run_mode in {RunMode.LIVE, RunMode.READ_ONLY, RunMode.PAPER}:
            self.sim_clock = WallClock()
        else:
            self.sim_clock = SimClock()
        self.event_collector = EventCollector()
        emit_config_event(self.event_collector)
        self.stop_controller = StopController()
        print("[BOOT] EventCollector initialised")
        self._last_market_session: str | None = None
        self.replay_engine = ReplayEngine()
        self.performance_registry = PerformanceRegistry()
        self.analytics_authority = AnalyticsAuthority(event_collector=self.event_collector)
        self.autonomous_certification_authority = AutonomousLiveCertificationAuthority(
            event_collector=self.event_collector,
        )
        self.trade_registry = ActiveTradeRegistry()
        self.strategy_perf_tracker = StrategyPerformanceTracker()
        self.market_data_hub = None
        self.prep_engine = PreMarketPrepEngine(event_collector=self.event_collector)
        self.connection_manager = ConnectionManager(self.run_mode)
        self.scanner_diagnostics_manager = ScannerDiagnosticsManager()
        self.market_data_snapshot_manager: MarketDataSnapshotManager | None = None
        self.selected_strategy_key = None
        self.selected_strategy_key = (
            self.selected_strategy_key
            or get_config("SELECTED_STRATEGY")
            or "ross_momentum"
        )
        self.selected_strategy_key = str(self.selected_strategy_key).strip().lower()
        print(f"[STRATEGY][SELECTED] key={self.selected_strategy_key}")
        self.primary_strategy_key = self.selected_strategy_key or "ross_momentum"
        if os.environ.get("ROSS_PAPER_RELEASE_ENABLED", "0") != "0" and self.primary_strategy_key != "ross_momentum":
            raise RuntimeError("PAPER_RELEASE_REQUIRES_PAPER_MICRO_ROSS")
        self._paper_release = PaperRelease.from_environment(
            self.run_mode, self.execution_enabled, self._enabled_strategy_keys())
        self._ross_journal = getattr(self._paper_release, "journal", None)
        self._strategy_watchlist_cache: dict[str, list[str]] = {}
        self._strategy_cadence_state: dict[str, StrategyCadenceState] = {}
        self._pipeline_runtime_counts: dict[str, int] = {
            "cycles_run": 0,
            "watchlist_count": 0,
            "setups_detected": 0,
            "triggers_fired": 0,
            "trade_intents": 0,
        }
        self._last_position_management_tick_utc: datetime | None = None
        self._manual_focus_symbols: list[str] = []
        self._manual_focus_enabled: bool = True
        self._manual_focus_reload_seconds: int = 60
        self._manual_focus_last_loaded_utc: datetime | None = None
        if self.run_mode == RunMode.READ_ONLY:
            from src.brokers import IbkrBroker

            if IbkrBroker is None:
                print(
                    "[MARKET_DATA][WARN] IbkrBroker unavailable; "
                    "falling back to deterministic price feed in READ_ONLY."
                )
                self.price_feed = DeterministicPriceFeed()
            else:
                self.market_data_hub = MarketDataHub(
                    event_collector=self.event_collector,
                    broker=IbkrBroker(),
                    max_symbols_per_cycle=get_config("IBKR_MAX_SYMBOLS_PER_CYCLE"),
                )
                self.price_feed = MarketDataPriceFeed(self.market_data_hub)
                print("[MARKET_DATA] Market data source: IBKR (READ_ONLY)")
        elif self.run_mode == RunMode.LIVE:
            from src.brokers import IbkrBroker

            if IbkrBroker is not None:
                self.market_data_hub = MarketDataHub(
                    event_collector=self.event_collector,
                    broker=IbkrBroker(),
                    max_symbols_per_cycle=get_config("IBKR_MAX_SYMBOLS_PER_CYCLE"),
                )
                self.price_feed = MarketDataPriceFeed(self.market_data_hub)
            else:
                self.price_feed = DeterministicPriceFeed()
        elif self.run_mode == RunMode.PAPER:
            print("[MARKET_DATA][PAPER] Deterministic/mock market data feed active (no IBKR connectivity).")
            self.price_feed = DeterministicPriceFeed()
        else:
            self.price_feed = DeterministicPriceFeed()
        self.scanner_mode = get_scanner_mode()
        self.last_scanner_watchlist_payload = {}
        self.pattern_engine = PatternEngine()
        self.signal_engine_v1 = SignalEngineV1()
        print("[BOOT] SignalEngineV1 instantiated")
        self.strategy_runner = StrategyRunner(event_collector=self.event_collector)
        self.regime_layer = RegimeLayer(event_collector=self.event_collector)
        self.risk_engine = RiskEngine(
            trade_registry=self.trade_registry,
            event_collector=self.event_collector,
            stop_controller=self.stop_controller,
        )
        self.strategy_arbitration_authority = StrategyArbitrationAuthority(
            event_collector=self.event_collector,
        )
        self.autonomous_recovery_authority = AutonomousRecoveryAuthority(
            event_collector=self.event_collector,
        )
        self.portfolio_arbitrator = PortfolioArbitrator()
        if not self.execution_enabled:
            provider = None
        elif self.run_mode == RunMode.PAPER:
            if IbkrLiveBroker is None:
                raise RuntimeSafetyError(
                    "PAPER execution requested but IbkrLiveBroker is unavailable. "
                    "Install ibapi and ensure IBKR adapter dependencies are present."
                )
            paper_port = int(get_ibkr_paper_port())
            submission_enabled = get_ibkr_order_submission_enabled()
            translation_enabled = get_ibkr_order_translation_enabled()
            api_write_allowed = get_ibkr_api_write_allowed()
            if paper_port != 7497:
                raise RuntimeSafetyError(
                    f"PAPER execution requires IBKR_PAPER_PORT=7497 (resolved {paper_port})."
                )
            if not submission_enabled:
                raise RuntimeSafetyError(
                    "PAPER execution enabled but IBKR_ORDER_SUBMISSION_ENABLED=false."
                )
            if not translation_enabled:
                raise RuntimeSafetyError(
                    "PAPER execution enabled but IBKR_ORDER_TRANSLATION_ENABLED=false."
                )
            if not api_write_allowed:
                raise RuntimeSafetyError(
                    "PAPER execution enabled but IBKR_API_WRITE_ALLOWED=false."
                )
            broker = IbkrLiveBroker(
                event_collector=self.event_collector,
                trade_registry=self.trade_registry,
                run_mode=self.run_mode,
            )
            provider = IbkrExecutionProvider(
                broker=broker,
                trade_registry=self.trade_registry,
                run_mode=self.run_mode,
            )
        elif self.run_mode == RunMode.LIVE:
            if IbkrLiveBroker is None:
                raise RuntimeSafetyError(
                    "LIVE execution requested but IbkrLiveBroker is unavailable. "
                    "Install ibapi and ensure IBKR adapter dependencies are present."
                )
            live_port = int(get_config("IBKR_LIVE_PORT"))
            readonly = get_ibkr_readonly_enabled()
            kill_switch = bool(get_config("IBKR_KILL_SWITCH"))
            submission_enabled = get_ibkr_order_submission_enabled()
            translation_enabled = get_ibkr_order_translation_enabled()
            api_write_allowed = get_ibkr_api_write_allowed()
            if live_port != 7496:
                raise RuntimeSafetyError(
                    f"LIVE execution requires IBKR_LIVE_PORT=7496 (resolved {live_port})."
                )
            if readonly:
                raise RuntimeSafetyError("LIVE execution requires IBKR_READONLY_ENABLED=false.")
            if kill_switch:
                raise RuntimeSafetyError("LIVE execution blocked: IBKR_KILL_SWITCH=true.")
            if not submission_enabled:
                raise RuntimeSafetyError(
                    "Execution enabled but IBKR_ORDER_SUBMISSION_ENABLED=false."
                )
            if not translation_enabled:
                raise RuntimeSafetyError(
                    "Execution enabled but IBKR_ORDER_TRANSLATION_ENABLED=false."
                )
            if not api_write_allowed:
                raise RuntimeSafetyError(
                    "Execution enabled but IBKR_API_WRITE_ALLOWED=false."
                )
            broker = IbkrLiveBroker(
                event_collector=self.event_collector,
                trade_registry=self.trade_registry,
                run_mode=self.run_mode,
            )
            provider = IbkrExecutionProvider(
                broker=broker,
                trade_registry=self.trade_registry,
                run_mode=self.run_mode,
            )
        else:
            provider = None
        self.trade_lifecycle_engine = TradeLifecycleEngine()
        self.storage_engine = StorageEngine()
        self.trade_lifecycle_engine.set_persistence_adapter(self.storage_engine)
        self.daily_risk_governor = DailyRiskGovernor(
            event_collector=self.event_collector,
            storage_engine=self.storage_engine,
            trade_lifecycle_engine=self.trade_lifecycle_engine,
            provider=provider,
        )
        self.analytics_authority.storage_engine = self.storage_engine
        self.analytics_authority.trade_lifecycle_engine = self.trade_lifecycle_engine
        self.execution_engine = ExecutionEngine(
            provider=provider,
            trade_registry=self.trade_registry,
            event_collector=self.event_collector,
            price_feed=self.price_feed,
            stop_controller=self.stop_controller,
            trade_lifecycle_engine=self.trade_lifecycle_engine,
            storage_engine=self.storage_engine,
            daily_risk_governor=self.daily_risk_governor,
            autonomous_recovery_authority=self.autonomous_recovery_authority,
            **({"paper_release": self._paper_release} if self._paper_release is not None else {}),
        )
        self.execution_enabled = self.execution_engine.execution_enabled
        self.position_management_engine = PositionManagementEngine()
        self.trade_management_engine = TradeManagementEngine(
            price_lookup=lambda symbol: float(self.price_feed.get_price(symbol)),
            stop_update_callback=lambda **kwargs: self.execution_engine.post_fill_lifecycle.replace_stop(**kwargs),
            cancel_order_callback=lambda **kwargs: self.execution_engine._provider.cancel_order(**kwargs),
            persistence_adapter=self.storage_engine, state_namespace=self.run_mode.value,
        )
        self.trade_management_engine.restore_relationship_state()
        if self._paper_release is None:
            self.trade_management_engine.bind_recovered_protection(self.execution_engine.post_fill_lifecycle)
        elif (self.trade_management_engine.snapshot_positions()
                or self.trade_management_engine._relationship_plans
                or self.trade_management_engine._pending_exit):
            self.execution_engine._mark_capital_recovery_failed("PAPER_RELEASE_RETAINED_MANAGEMENT_STATE")
        self.risk_engine.relationship_manager = self.trade_management_engine
        self.execution_engine.relationship_manager = self.trade_management_engine
        self.execution_engine.finalize_native_startup_recovery(self.trade_management_engine)
        for strategy in getattr(self.strategy_runner, "strategies", []):
            if getattr(strategy, "name", "") == "RossMomentumStrategyV1":
                strategy.relationship_manager = self.trade_management_engine
        self.risk_engine.set_trade_lifecycle_engine(self.trade_lifecycle_engine)
        self._broker_position_adapter = BrokerPositionSnapshotAdapter()
        self.trade_exit_engine = TradeExitEngine(
            trade_registry=self.trade_registry,
            event_collector=self.event_collector,
            price_feed=self.price_feed,
            stop_controller=self.stop_controller,
        )
        self.decision_trace_store = DecisionTraceStore(
            persist_path=os.getenv("DECISION_TRACE_PATH")
        )
        self.learning_scheduler = LearningScheduler()
        self._halted = False
        self._degraded = False
        self._current_cycle_id: Optional[str] = None
        self._last_halt_reason: Optional[dict] = None
        self._halt_emitted = False
        self._pending_connectivity_halt: Optional[dict] = None
        self._latest_position_truth_snapshot: PositionTruthSnapshot | None = None
        self._latest_position_truth_verdict: PositionTruthVerdict = healthy_position_truth_verdict()
        self._latest_fill_authority_verdict: dict[str, object] = {"execution_stalled": False, "stalled_symbols": []}
        self._latest_lifecycle_authority_verdict: dict[str, object] = {
            "critical_exit_anomaly": False,
            "block_exit_progression": False,
            "block_new_entries": False,
        }
        self.trace_bus = TraceBus()
        self._last_intent_validation = {"ok": True, "before": 0, "after": 0, "dropped": 0}
        self._daily_loss_warning_date: Optional[str] = None
        self._daily_loss_hard_stop_date: Optional[str] = None
        self._prep_next_due_at: datetime | None = None
        self._prep_update_thread: Thread | None = None
        self._prep_update_lock = Lock()
        self._clean_start_ready_for_trading = True
        print(f"[BOOT] Event replay mode resolved — mode={self.replay_mode.value}")
        self._run_startup_validations()
        if self.run_mode == RunMode.READ_ONLY and self.primary_strategy_key == "ross_momentum":
            from src.strategies.ross_momentum.session_preparation import RossPreparation
            self._ross_prep = RossPreparation(
                holidays=get_config("MARKET_HOLIDAYS"),
                half_days=get_config("MARKET_HALF_DAYS"),
                early_close=get_config("MARKET_EARLY_CLOSE_TIME"),
            )
        self._ensure_premarket_prep_artifact()
        self._run_force_clean_start_if_enabled()
        self._maybe_force_flatten_all_positions_on_startup()
        try:
            self.learning_scheduler.on_startup()
        except Exception as exc:
            print(f"[LEARNING][SCHEDULER] Startup check failed: {exc}")

    def _run_force_clean_start_if_enabled(self) -> None:
        if not get_force_clean_start():
            return
        timeout_seconds = max(1, int(get_clean_start_timeout_seconds()))
        try:
            client = self.connection_manager.get_ibkr_client(ensure_connected=True)
            result = enforce_clean_start_session(
                enabled=True,
                ibkr_client=client,
                timeout_seconds=timeout_seconds,
            )
            self._clean_start_ready_for_trading = bool(result.ready_for_trading)
        except Exception as exc:
            self._clean_start_ready_for_trading = False
            print(
                "[CLEAN_START][FAILED] "
                f"remaining_positions=UNKNOWN remaining_open_orders=UNKNOWN reason=EXCEPTION:{exc}"
            )
            print("[CLEAN_START][BLOCK] reason=DIRTY_SESSION_AFTER_CLEAN_ATTEMPT")


    def _maybe_force_flatten_all_positions_on_startup(self) -> None:
        flatten_enabled = (
            self.run_mode in {RunMode.PAPER, RunMode.LIVE}
            and str(os.getenv("FLATTEN_ON_STARTUP", "false")).strip().lower() == "true"
        )
        if not flatten_enabled:
            return

        if self.run_mode == RunMode.LIVE:
            live_override = str(os.getenv("DEV_OVERRIDE_LIVE_FLATTEN", "false")).strip().lower() == "true"
            if not live_override:
                print("[DEV][FLATTEN][SKIP] RUN_MODE=LIVE requires DEV_OVERRIDE_LIVE_FLATTEN=true")
                return
        elif self.run_mode != RunMode.PAPER:
            print(f"[DEV][FLATTEN][SKIP] RUN_MODE={self.run_mode.value} not eligible")
            return

        try:
            client = self.connection_manager.optional_client
            if client is None:
                self.connection_manager.ensure_connected()
                client = self.connection_manager.optional_client
            if client is None:
                print("[DEV][FLATTEN][SKIP] IBKR client unavailable")
                return

            timeout_seconds = int(os.getenv("DEV_FORCE_FLATTEN_TIMEOUT_SECONDS", "30") or "30")
            result = force_flatten_all_positions(client, timeout_seconds=timeout_seconds)
            print(
                "[DEV][FLATTEN][SUMMARY] "
                f"positions_detected={result['positions_detected']} "
                f"close_orders_submitted={result['close_orders_submitted']} "
                f"positions_remaining={result['positions_remaining']} "
                f"status={result['status']}"
            )
        except Exception as exc:
            print(f"[DEV][FLATTEN][ERROR] {exc}")

    def _open_position_from_execution(
        self,
        *,
        risk_decision: RiskDecision,
        execution_result: ExecutionResult,
    ) -> ManagedPosition | None:
        status = str(getattr(execution_result, "status", "") or "").upper()
        if status not in {"FILLED", "PARTIAL", "ACKED", "SUBMITTED", "SIMULATED"}:
            return None
        quantity = int(getattr(execution_result, "filled_quantity", 0) or getattr(execution_result, "quantity", 0) or 0)
        if quantity <= 0:
            return None
        entry_price = float(getattr(execution_result, "entry_price", 0.0) or getattr(execution_result, "raw_price", 0.0) or 0.0)
        stop_price = float(getattr(risk_decision, "stop_loss_price", 0.0) or 0.0)
        if entry_price <= 0.0 or stop_price <= 0.0:
            return None

        execution_mode = str(
            getattr(risk_decision, "execution_refinement_mode", None)
            or getattr(execution_result, "execution_refinement_mode", None)
            or "NORMAL"
        )
        timeframe = str(getattr(risk_decision, "execution_primary_timeframe", None) or "1m")
        print(
            "[POSITION][STOP_SET] "
            f"symbol={risk_decision.symbol} entry={entry_price:.4f} stop={stop_price:.4f}"
        )
        return ManagedPosition(
            symbol=str(risk_decision.symbol),
            side=str(getattr(risk_decision, "direction", "LONG") or "LONG"),
            quantity=quantity,
            entry_price=entry_price,
            stop_price=stop_price,
            execution_mode=execution_mode,
            timeframe=timeframe,
        )

    def _build_position_management_market_state(
        self,
        *,
        execution_result: ExecutionResult,
        session_phase: str,
    ) -> dict:
        current_price = float(
            getattr(execution_result, "raw_price", None)
            or getattr(execution_result, "entry_price", None)
            or 0.0
        )
        return {
            "current_price": current_price,
            "breaks_new_level": False,
            "pullback_holds_support": False,
            "higher_low": None,
            "structure_broken": False,
            "vwap_lost": False,
            "false_breakout": False,
            "session_phase": str(session_phase),
        }

    @staticmethod
    def _is_valid_managed_position(position: ManagedPosition | None) -> bool:
        return (
            position is not None
            and str(getattr(position, "symbol", "")).strip() != ""
            and int(getattr(position, "quantity", 0) or 0) > 0
            and float(getattr(position, "entry_price", 0.0) or 0.0) > 0.0
            and float(getattr(position, "stop_price", 0.0) or 0.0) > 0.0
        )

    @staticmethod
    def _float_or_none(value: object) -> float | None:
        try:
            return None if value is None else float(value)
        except (TypeError, ValueError):
            return None

    def _entry_is_price_sane(self, *, symbol: str, entry_price: float | None, stop_price: float | None) -> bool:
        if entry_price is None or entry_price <= 0 or stop_price is None or stop_price <= 0:
            print(f"[ENTRY][PRICE_SANITY_BLOCK] symbol={symbol} reason=missing_or_non_positive_price")
            return False
        if stop_price >= entry_price:
            print(f"[ENTRY][PRICE_SANITY_BLOCK] symbol={symbol} reason=stop_not_below_entry entry={entry_price} stop={stop_price}")
            return False
        if entry_price < 0.2:
            print(f"[ENTRY][PRICE_SANITY_BLOCK] symbol={symbol} reason=sub_penny_like_price entry={entry_price}")
            return False
        return True

    def _entry_spread_is_tradeable(self, *, symbol: str, entry_price: float, spread_pct: float | None) -> bool:
        max_spread_pct = float(get_config("ROSS_MAX_SPREAD_PCT_FOR_ENTRY") or 0.006)
        max_spread_pct_low = float(get_config("ROSS_MAX_SPREAD_PCT_FOR_LOW_PRICE") or 0.012)
        low_price_cutoff = float(get_config("ROSS_LOW_PRICE_SPREAD_CUTOFF") or 5.0)
        threshold = max_spread_pct_low if entry_price <= low_price_cutoff else max_spread_pct
        if spread_pct is None:
            print(f"[ENTRY][SPREAD_BLOCK] symbol={symbol} spread=unknown spread_pct=unknown")
            return False
        if spread_pct > threshold:
            print(f"[ENTRY][SPREAD_BLOCK] symbol={symbol} spread=unknown spread_pct={spread_pct:.4f}")
            return False
        return True

    def _register_trade_lifecycle_on_execution(
        self,
        *,
        execution_result: ExecutionResult,
        managed_position: ManagedPosition | None,
    ) -> str | None:
        status = str(getattr(execution_result, "status", "") or "").upper()
        filled_quantity = int(getattr(execution_result, "filled_quantity", 0) or 0)
        ibkr_order_id = getattr(execution_result, "ibkr_order_id", None)
        is_confirmed_fill = bool(
            ibkr_order_id is not None
            and (status in {"FILLED", "PARTIAL"} or filled_quantity > 0)
        )
        if not is_confirmed_fill:
            print(
                "[LIFECYCLE][SKIP] "
                f"stage=register reason=waiting_for_ibkr_fill status={status} "
                f"order_id={ibkr_order_id} filled_quantity={filled_quantity}"
            )
            return None
        quantity = filled_quantity
        if quantity <= 0:
            print("[LIFECYCLE][SKIP] stage=register reason=invalid_quantity")
            return None
        entry_price = float(getattr(execution_result, "entry_price", 0.0) or getattr(execution_result, "raw_price", 0.0) or 0.0)
        if entry_price <= 0.0:
            print("[LIFECYCLE][SKIP] stage=register reason=invalid_entry_price")
            return None
        if not self._is_valid_managed_position(managed_position):
            print("[LIFECYCLE][SKIP] stage=register reason=invalid_managed_position")
            return None
        stop_price = float(getattr(managed_position, "stop_price", 0.0) or 0.0)
        if stop_price <= 0.0:
            print("[LIFECYCLE][SKIP] stage=register reason=invalid_stop_price")
            return None
        trade_id = str(getattr(execution_result, "client_order_id", None) or f"{execution_result.symbol}:{uuid4()}")
        self.trade_lifecycle_engine.apply_event(
            LifecycleEvent(
                event_id=str(getattr(execution_result, "execution_id", None) or f"entry:{trade_id}:{quantity}:{entry_price}"),
                lifecycle_trade_id=trade_id,
                symbol=str(execution_result.symbol),
                side=str(getattr(managed_position, "side", "LONG") or "LONG").upper(),
                event_type="ENTRY_FILL",
                quantity=quantity,
                price=entry_price,
                timestamp=datetime.now(timezone.utc).isoformat(),
                order_id=str(ibkr_order_id),
                execution_id=str(getattr(execution_result, "execution_id", "") or "") or None,
                source="IBKR_EVENT",
            ),
            strategy_name=str(getattr(execution_result, "strategy_name", "") or "") or None,
            stop_price=stop_price,
        )
        print(
            "[LIFECYCLE][UPDATE] "
            f"symbol={execution_result.symbol} event=ENTRY_FILL source=IBKR_EVENT "
            f"order_id={ibkr_order_id} status={status} qty={quantity}"
        )
        print(f"[LIFECYCLE][REGISTER] symbol={execution_result.symbol} trade_id={trade_id} qty={quantity}")
        return trade_id

    def _reconcile_lifecycle_with_managed_position(
        self,
        *,
        symbol: str,
        lifecycle_trade_id: str | None,
        before_position: ManagedPosition | None,
        after_position: ManagedPosition | None,
    ) -> None:
        if not lifecycle_trade_id:
            print("[LIFECYCLE][SKIP] stage=reconcile reason=missing_trade_id")
            return
        if not self._is_valid_managed_position(before_position):
            print("[LIFECYCLE][SKIP] stage=reconcile reason=invalid_before_position")
            return
        if after_position is None:
            print("[LIFECYCLE][SKIP] stage=reconcile reason=missing_after_position")
            return
        open_trade_id = self.trade_lifecycle_engine.find_open_trade_id_for_symbol(str(symbol))
        if open_trade_id != lifecycle_trade_id:
            print("[LIFECYCLE][SKIP] stage=reconcile reason=no_open_registered_trade")
            return
        before_qty = int(getattr(before_position, "quantity", 0) or 0)
        after_qty = int(getattr(after_position, "quantity", 0) or 0)
        closed = bool(getattr(after_position, "closed", False))
        if before_qty > after_qty:
            exit_qty = before_qty - after_qty
            exit_price = float(
                getattr(after_position, "entry_price", 0.0)
                or getattr(before_position, "entry_price", 0.0)
                or 0.0
            )
            self.trade_lifecycle_engine.apply_event(
                LifecycleEvent(
                    event_id=f"exit:{lifecycle_trade_id}:{before_qty}:{after_qty}:{closed}",
                    lifecycle_trade_id=lifecycle_trade_id,
                    symbol=str(symbol),
                    side=str(getattr(before_position, "side", "LONG") or "LONG").upper(),
                    event_type="STOP_EXIT" if closed else "PARTIAL_EXIT",
                    quantity=exit_qty,
                    price=exit_price,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    source="position_management",
                )
            )
        reconcile_result = self.trade_lifecycle_engine.apply_reconciliation_snapshot(
            symbol=str(symbol),
            runtime_quantity=max(after_qty, 0),
            runtime_avg_entry=float(getattr(after_position, "entry_price", 0.0) or 0.0),
        )
        print(
            "[LIFECYCLE][RECONCILE] "
            f"symbol={symbol} trade_id={lifecycle_trade_id} status={reconcile_result.get('status')}"
        )

    def _mark_open_trades_to_market(self) -> None:
        try:
            open_trades = self.trade_lifecycle_engine.open_trades()
        except Exception as exc:
            print(f"[LIFECYCLE][ERROR] stage=mark_to_market_open_trades error={exc}")
            return
        if not open_trades:
            return
        for trade in open_trades:
            symbol = str(getattr(trade, "symbol", "") or "")
            if not symbol:
                print("[LIFECYCLE][SKIP] stage=mark_to_market reason=missing_symbol")
                continue
            try:
                price = float(self.price_feed.get_price(symbol))
            except Exception as exc:
                print(f"[LIFECYCLE][ERROR] stage=mark_to_market_price symbol={symbol} error={exc}")
                continue
            try:
                marked = self.trade_lifecycle_engine.mark_to_market(
                    trade_id=str(trade.lifecycle_trade_id),
                    price=price,
                )
                if marked is None:
                    print(f"[LIFECYCLE][SKIP] stage=mark_to_market reason=trade_missing symbol={symbol}")
                    continue
                print(
                    "[LIFECYCLE][MARK] "
                    f"symbol={symbol} trade_id={trade.lifecycle_trade_id} price={price:.4f}"
                )
            except Exception as exc:
                print(f"[LIFECYCLE][ERROR] stage=mark_to_market_apply symbol={symbol} error={exc}")

    def _summarize_trade_lifecycle_session(self) -> None:
        summary = self.trade_lifecycle_engine.summarize_session_metrics()
        print(
            "[LIFECYCLE][SUMMARY] "
            f"trades={summary.get('total_lifecycle_trades_seen', 0)} "
            f"open={summary.get('open_lifecycle_trades', 0)} "
            f"partial={summary.get('partially_closed_trades', 0)} "
            f"closed={summary.get('closed_trades', 0)} "
            f"realized={float(summary.get('gross_realized_pnl', 0.0)):.2f} "
            f"open_unrealized_pnl={float(summary.get('open_unrealized_pnl', 0.0)):.2f} "
            f"drifted={summary.get('drifted_trades_count', 0)} "
            f"orphaned={summary.get('orphaned_trades_count', 0)} "
            f"reconcile_events={summary.get('reconciliation_events_count', 0)} "
            f"portfolio_exposure={float(summary.get('portfolio_exposure', 0.0)):.2f} "
            f"portfolio_realized_pnl={float(summary.get('portfolio_realized_pnl', 0.0)):.2f} "
            f"portfolio_unrealized_pnl={float(summary.get('portfolio_unrealized_pnl', 0.0)):.2f} "
            f"broker_mismatch_count={summary.get('broker_mismatch_count', 0)} "
            f"drift_count={summary.get('drift_count', 0)} "
            f"orphan_count={summary.get('orphan_count', 0)}"
        )

    def _run_lifecycle_authority_overlay(self) -> None:
        findings = []
        # Broker-backed cycles already use canonical position truth. The
        # legacy teaching adapter can collapse unavailable or fractional
        # positions into an empty snapshot, which cannot account for an exit.
        if self.run_mode == RunMode.SIM:
            provider = getattr(self.execution_engine, "provider", None)
            broker = getattr(provider, "broker", None)
            connection_manager = getattr(broker, "connection_manager", None)
            if connection_manager is not None and hasattr(connection_manager, "get_client"):
                try:
                    self._broker_position_adapter._broker_client = connection_manager.get_client()
                except Exception as exc:
                    print(f"[LIFECYCLE][BROKER_SNAPSHOT][DEGRADED] reason=client_resolution_failed error={exc}")
            try:
                snapshot = self._broker_position_adapter.fetch_broker_positions()
            except Exception as exc:
                print(f"[LIFECYCLE][ERROR] stage=broker_snapshot_fetch error={exc}")
                snapshot = []
            try:
                findings = self.trade_lifecycle_engine.reconcile_with_broker_snapshot(snapshot)
            except Exception as exc:
                print(f"[LIFECYCLE][ERROR] stage=broker_reconcile error={exc}")
                findings = []
        try:
            portfolio_state = self.trade_lifecycle_engine.build_portfolio_state()
        except Exception as exc:
            print(f"[LIFECYCLE][ERROR] stage=portfolio_build error={exc}")
            portfolio_state = None
        try:
            risk_signals = self.trade_lifecycle_engine.compute_lifecycle_risk_signals()
        except Exception as exc:
            print(f"[LIFECYCLE][ERROR] stage=lifecycle_risk_signals error={exc}")
            risk_signals = None
        if portfolio_state is not None:
            print(
                "[LIFECYCLE][PORTFOLIO] "
                f"open_positions={portfolio_state.total_open_positions} "
                f"exposure={portfolio_state.total_exposure:.2f} "
                f"realized={portfolio_state.total_realized_pnl:.2f} "
                f"unrealized={portfolio_state.total_unrealized_pnl:.2f} "
                f"drifted={len(portfolio_state.drifted_positions)}"
            )
        if risk_signals is not None:
            print(
                "[LIFECYCLE][RISK_SIGNALS] "
                f"max_drawdown_breached={risk_signals.max_drawdown_breached} "
                f"pnl_drop_rate_exceeded={risk_signals.pnl_drop_rate_exceeded} "
                f"too_many_open_positions={risk_signals.too_many_open_positions} "
                f"drift_detected={risk_signals.drift_detected}"
            )
        if self.run_mode == RunMode.SIM:
            print(f"[LIFECYCLE][BROKER_RECONCILE][SUMMARY] findings={len(findings)}")
        else:
            print("[LIFECYCLE][BROKER_RECONCILE][SKIP] reason=canonical_position_truth")

    def _should_enforce_ibkr_runtime(self) -> bool:
        """
        Determine whether IBKR runtime invariants should be enforced.

        Enforcement should ONLY occur when:
        - Execution is enabled
        - System is in LIVE or PAPER mode
        - IBKR connection is actually expected to be used
        """

        from src.config.config_resolver import get_config

        run_mode = str(get_config("RUN_MODE_EFFECTIVE")).upper()
        execution_enabled = bool(get_config("EXECUTION_ENABLED"))

        # Only enforce in real execution scenarios
        if run_mode not in {"LIVE", "PAPER"}:
            return False

        if not execution_enabled:
            return False

        # IMPORTANT:
        # Do NOT enforce based on default IBKR config
        # Only enforce when user explicitly configured IBKR connection

        ibkr_host = os.getenv("IBKR_HOST")
        ibkr_port = os.getenv("IBKR_PORT")

        # Explicit configuration only (ignore defaults like 127.0.0.1 / 7497)
        if ibkr_host not in (None, "", "127.0.0.1"):
            return True

        if ibkr_port not in (None, "", "7497"):
            return True

        return False

    def _enforce_runtime_invariants(self):
        from src.config.config_resolver import get_config
        from src.config.runtime_config import resolve_ibkr_connection

        run_mode = str(get_config("RUN_MODE_EFFECTIVE")).upper()
        execution_enabled = bool(get_config("EXECUTION_ENABLED"))

        if run_mode == "LIVE" and not execution_enabled:
            raise RuntimeError(
                "[FATAL] LIVE mode cannot run with execution disabled (runtime enforcement)"
            )

        _, port, _, _ = resolve_ibkr_connection()

        ibkr_host = os.getenv("IBKR_HOST")
        ibkr_port_env = os.getenv("IBKR_PORT")

        # Only enforce if IBKR connection is explicitly configured
        ibkr_connection_explicit = ibkr_host is not None or ibkr_port_env is not None

        if run_mode == "LIVE" and ibkr_connection_explicit and port != 7496:
            raise RuntimeError(
                "[FATAL] LIVE mode must use IBKR port 7496 (runtime enforcement)"
            )

    @staticmethod
    def _strategy_mode_for_session_phase(session_phase: str) -> str:
        if session_phase in {"PREMARKET", "OPENING_0_30", "MORNING"}:
            return "OPEN_FAST"
        if session_phase in {"LATE", "POWER_HOUR"}:
            return "LATE_SLOW"
        return "MIDDAY_SLOW"

    @staticmethod
    def _build_scanner_policy_for_strategy(
        strategy_key: str,
        session_phase: str,
    ) -> tuple[object, StockSelectionPolicy]:
        selected_strategy = (strategy_key or "ross_momentum").strip().lower() or "ross_momentum"
        if selected_strategy == "statistical_intraday_momentum":
            strategy_policy = StatisticalIntradayMomentumPolicy()
            stock_policy = statistical_stock_selection_spec()
            return strategy_policy, stock_policy
        if selected_strategy == "mean_reversion":
            strategy_policy = MeanReversionScannerPolicy()
            stock_policy = mean_reversion_stock_selection_spec()
            return strategy_policy, stock_policy
        if selected_strategy == "long_horizon_value":
            strategy_policy = RossMomentumPolicy()
            stock_policy = replace(
                strategy_policy.stock_selection,
                policy_name="LONG_HORIZON_VALUE",
                gap_min_pct=3.0,
                rvol_min=1.2,
                min_volume=100_000,
                min_premarket_volume=25_000,
                require_catalyst=False,
                watchlist_limit_k=max(5, int(strategy_policy.stock_selection.watchlist_limit_k)),
                focus_limit_m=max(3, int(strategy_policy.stock_selection.focus_limit_m)),
                ranking_intent="LONG_HORIZON_VALUE",
            )
            return strategy_policy, stock_policy
        strategy_policy = RossMomentumPolicy()
        stock_policy = stock_selection_policy_for_session_phase(strategy_policy, session_phase)
        return strategy_policy, stock_policy

    @classmethod
    def _build_scanner_policy(cls, session_phase: str) -> tuple[object, StockSelectionPolicy]:
        selected_strategy = (str(get_config("SELECTED_STRATEGY") or "").strip().lower() or "ross_momentum")
        return cls._build_scanner_policy_for_strategy(selected_strategy, session_phase)

    @staticmethod
    def _enabled_strategy_keys() -> list[str]:
        enabled: list[str] = []
        if bool(get_config("ROSS_MOMENTUM_STRATEGY_ENABLED")):
            enabled.append("ross_momentum")
        if bool(get_config("STATISTICAL_INTRADAY_MOMENTUM_STRATEGY_ENABLED")):
            enabled.append("statistical_intraday_momentum")
        if bool(get_config("MEAN_REVERSION_STRATEGY_ENABLED")):
            enabled.append("mean_reversion")
        return enabled or ["ross_momentum"]

    @staticmethod
    def _build_scanner_request(
        stock_policy: StockSelectionPolicy,
        *,
        strategy_name: str,
        session_phase: str,
    ) -> ScannerRequest:
        override_symbols = None
        if stock_policy.universe.source == UniverseSource.CONFIG_SYMBOLS:
            override_symbols = get_config("SCANNER_SYMBOLS")
        request = scanner_request_from_policy(
            stock_policy,
            optional_symbols_override=override_symbols,
            strategy_name=strategy_name,
            session_phase=session_phase,
        )
        print(
            "[ORCH][SCANNER_REQUEST] "
            f"strategy={request.strategy_name} policy={request.policy_name} "
            f"instrument={request.instrument} locationCode={request.location_code} "
            f"scanCode={request.ibkr_scan_code} numberOfRows={request.requested_top_n} "
            f"abovePrice={request.above_price} belowPrice={request.below_price}"
        )
        return request

    def _build_strategy_context(
        self,
        *,
        strategy_key: str,
        now: datetime,
        ny_time: datetime,
        uk_time: datetime,
        session_phase: str,
        watchlist_rows: List[object],
        watchlist_k: List[CandidateMetrics],
        focus_m: List[CandidateMetrics],
        snapshots_by_symbol: Optional[Dict[str, MarketSnapshot]] = None,
    ) -> StrategyContext:
        mode = self._strategy_mode_for_session_phase(session_phase)
        symbols: Dict[str, SymbolContext] = {}
        for row in watchlist_rows:
            symbol = getattr(row, "symbol", None)
            if not symbol:
                continue
            snapshot = (snapshots_by_symbol or {}).get(symbol)
            last_price = getattr(row, "last_price", None)
            bid = getattr(row, "bid", None)
            ask = getattr(row, "ask", None)
            spread = getattr(row, "spread", None)
            day_volume = getattr(row, "volume", None)
            if snapshot is not None:
                last_price = snapshot.last or last_price
                bid = snapshot.bid if snapshot.bid is not None else bid
                ask = snapshot.ask if snapshot.ask is not None else ask
                evidence = getattr(snapshot, "volume_evidence", None)
                if evidence is not None:
                    from src.domain.volume_evidence import verified_volume_shares
                    shares = verified_volume_shares(evidence)
                    day_volume = shares if shares is not None else day_volume
                elif snapshot.volume is not None:
                    day_volume = snapshot.volume
            prep_snapshot = self.prep_engine.get_snapshot(symbol)
            data_quality_flags = list(getattr(row, "data_quality_flags", []) or [])
            if prep_snapshot is None:
                data_quality_flags.append("PREP_SNAPSHOT_MODE")
            elif prep_snapshot.data_quality_flags:
                data_quality_flags.extend(prep_snapshot.data_quality_flags)
            authoritative_rvol = self._candidate_rvol_for_strategy(row, strategy_key)
            md = SymbolMarketData(
                last=last_price,
                bid=bid,
                ask=ask,
                spread=spread,
                day_volume=day_volume,
                rel_volume=authoritative_rvol,
            )
            float_shares = getattr(row, "float_shares", None)
            if prep_snapshot and prep_snapshot.float_shares is not None:
                float_shares = prep_snapshot.float_shares
            ind = SymbolIndicators(
                rvol=authoritative_rvol,
                float_shares=float_shares,
                ema50=prep_snapshot.levels.ema50 if prep_snapshot else None,
                ema200=prep_snapshot.levels.ema200 if prep_snapshot else None,
                vwap=prep_snapshot.levels.vwap_anchor if prep_snapshot else None,
            )
            symbols[symbol] = SymbolContext(
                symbol=symbol,
                timestamp=now,
                mode=mode,
                md=md,
                ind=ind,
                premarket_high=(
                    prep_snapshot.levels.prior_high if prep_snapshot else None
                ),
                premarket_low=(
                    prep_snapshot.levels.prior_low if prep_snapshot else None
                ),
                data_quality_flags=data_quality_flags,
            )
        return StrategyContext(
            now=now,
            ny_time=ny_time,
            uk_time=uk_time,
            session_phase=session_phase,
            mode=mode,
            symbols=symbols,
            watchlist_k=watchlist_k,
            focus_m=focus_m,
        )

    def _snapshot_watchlist(
        self,
        watchlist_symbols: List[str],
        watchlist_rows: List[object],
    ) -> Dict[str, MarketSnapshot]:
        """Batch snapshots for the watchlist; this is the orchestrator handoff point."""
        if not watchlist_symbols:
            return {}
        snapshots: Dict[str, MarketSnapshot] = {}
        failures: List[str] = []
        if self.market_data_hub is None:
            now_utc = datetime.now(timezone.utc)
            row_lookup = {
                getattr(row, "symbol", ""): row for row in watchlist_rows if getattr(row, "symbol", None)
            }
            for symbol in watchlist_symbols:
                row = row_lookup.get(symbol)
                if row is None:
                    failures.append(symbol)
                    continue
                snapshots[symbol] = MarketSnapshot(
                    symbol=symbol,
                    bid=getattr(row, "bid", None),
                    ask=getattr(row, "ask", None),
                    last=getattr(row, "last_price", None),
                    volume=getattr(row, "volume", None),
                    asof_utc=now_utc,
                    source="SCANNER_SNAPSHOT",
                    market_data_type="MOCK",
                )
            print("[ORCH][SNAPSHOT] MarketDataHub unavailable; using scanner rows")
        else:
            self.market_data_hub.reset_cycle()
            for symbol in watchlist_symbols:
                try:
                    observation = self.market_data_hub.snapshot(
                        symbol, request_source="Orchestrator"
                    )
                    snapshots[symbol] = observation.snapshot
                except Exception as exc:
                    failures.append(symbol)
                    print(f"[ORCH][SNAPSHOT][WARN] symbol={symbol} err={exc}")
        print(
            "ORCHESTRATOR_SNAPSHOT_BATCH completed "
            f"for K={len(watchlist_symbols)} success={len(snapshots)} failed={len(failures)}"
        )
        return snapshots

    @staticmethod
    def _symbols_from_candidates(candidates: List[object]) -> List[str]:
        symbols: List[str] = []
        for candidate in candidates or []:
            symbol = None
            if isinstance(candidate, str):
                symbol = candidate
            elif isinstance(candidate, dict):
                symbol = candidate.get("symbol")
            else:
                symbol = getattr(candidate, "symbol", None)
            if symbol:
                symbols.append(symbol)
        return symbols

    @staticmethod
    def _setup_detected_symbols_from_current_cycle_traces(
        traces: object,
        *,
        current_cycle_id: str,
        current_strategy_symbols: set[str],
    ) -> tuple[set[str], set[str]]:
        cycle_id_text = str(current_cycle_id or "").strip()
        strategy_symbols = {
            str(symbol or "").strip().upper()
            for symbol in (current_strategy_symbols or set())
            if str(symbol or "").strip()
        }
        if not cycle_id_text or not strategy_symbols:
            return set(), set()

        detected_symbols: set[str] = set()
        invalid_traces: set[str] = set()
        for trace in traces or []:
            symbol = str(getattr(trace, "symbol", "") or "").strip().upper()
            if not symbol or symbol not in strategy_symbols:
                continue
            detected_ids = list(getattr(trace, "detected_pattern_ids", []) or [])
            if not detected_ids:
                continue
            trace_cycle_id = str(getattr(trace, "cycle_id", "") or "").strip()
            if not trace_cycle_id:
                invalid_traces.add(f"{symbol}:missing_trace_cycle_id")
                continue
            if trace_cycle_id != cycle_id_text:
                continue
            detected_symbols.add(symbol)
        return detected_symbols, invalid_traces

    @staticmethod
    def _candidate_symbol(candidate: object) -> str:
        if isinstance(candidate, str):
            return candidate.strip().upper()
        if isinstance(candidate, dict):
            return str(candidate.get("symbol") or "").strip().upper()
        return str(getattr(candidate, "symbol", "") or "").strip().upper()

    @staticmethod
    def _candidate_rvol_for_strategy(candidate: object, strategy_key: str):
        """Keep strict Ross daily RVOL authoritative after Focus selection."""
        if isinstance(candidate, dict):
            strict = candidate.get("rvol_20d")
            strict_reason = candidate.get("rvol_20d_reason")
            fallback = candidate.get("rvol")
        else:
            strict = getattr(candidate, "rvol_20d", None)
            strict_reason = getattr(candidate, "rvol_20d_reason", None)
            fallback = getattr(candidate, "rvol", None)
        if str(strategy_key or "").strip().lower() == "ross_momentum":
            if strict is not None:
                return strict
            if strict_reason is not None:
                return None
        return fallback

    @classmethod
    def _rows_for_symbols(cls, rows: list[object], symbols: list[str]) -> list[object]:
        by_symbol = {
            cls._candidate_symbol(row): row
            for row in rows
            if cls._candidate_symbol(row)
        }
        resolved: list[object] = []
        for symbol in symbols:
            normalized = str(symbol or "").strip().upper()
            if normalized in by_symbol:
                resolved.append(by_symbol[normalized])
        return resolved

    @classmethod
    def _focus_rows_within_watchlist(
        cls,
        focus_rows: list[object],
        watch_rows: list[object],
    ) -> tuple[list[object], list[str]]:
        watch_symbols = {
            cls._candidate_symbol(row)
            for row in watch_rows
            if cls._candidate_symbol(row)
        }
        filtered: list[object] = []
        dropped: list[str] = []
        for row in focus_rows:
            symbol = cls._candidate_symbol(row)
            if not symbol:
                continue
            if symbol in watch_symbols:
                filtered.append(row)
            else:
                dropped.append(symbol)
        return filtered, dropped

    @classmethod
    def _payload_candidate_rows(
        cls,
        payload: dict,
        row_key: str,
        symbol_key: str,
        source_rows: list[object],
    ) -> tuple[list[object], bool]:
        if not isinstance(payload, dict) or not payload:
            return [], False

        has_row_key = row_key in payload
        has_symbol_key = symbol_key in payload
        raw_rows = payload.get(row_key, [])
        rows = list(raw_rows) if isinstance(raw_rows, (list, tuple)) else []
        rows = [row for row in rows if cls._candidate_symbol(row)]
        if rows:
            return rows, True

        raw_symbols = payload.get(symbol_key, [])
        symbols = [
            str(symbol or "").strip().upper()
            for symbol in raw_symbols
            if str(symbol or "").strip()
        ] if isinstance(raw_symbols, (list, tuple)) else []
        if symbols:
            resolved = cls._rows_for_symbols(source_rows, symbols)
            return resolved, bool(resolved)

        if has_row_key or has_symbol_key:
            return [], True
        return [], False

    @staticmethod
    def _cache_age_seconds(cache: StrategyCadenceCache, now: datetime) -> float | None:
        if cache.timestamp_utc is None:
            return None
        return max(0.0, (now - cache.timestamp_utc).total_seconds())

    def _resolve_tha_decisions(
        self,
        *,
        strategy_inputs: List[object],
        now_utc: datetime,
    ) -> dict[str, object]:
        decisions: dict[str, object] = {}
        for candidate in strategy_inputs or []:
            symbol = str(getattr(candidate, "symbol", "") or "").upper()
            if not symbol:
                continue
            trading_hours = (
                getattr(candidate, "trading_hours", None)
                or getattr(candidate, "ibkr_trading_hours", None)
            )
            liquid_hours = (
                getattr(candidate, "liquid_hours", None)
                or getattr(candidate, "ibkr_liquid_hours", None)
            )
            timezone_id = (
                getattr(candidate, "timeZoneId", None)
                or getattr(candidate, "timezone", None)
                or getattr(candidate, "timezone_id", None)
            )
            watchlist_source = str(getattr(candidate, "watchlist_source", "") or "").upper()
            promotion_reason = str(getattr(candidate, "promotion_reason", "") or "").lower()
            is_manual_focus = watchlist_source == "MANUAL_FOCUS" or promotion_reason == "manual_focus"
            if is_manual_focus and not trading_hours and not liquid_hours:
                session_token = str(
                    getattr(candidate, "session_label", None)
                    or getattr(candidate, "session_phase", None)
                    or ""
                ).strip().upper()
                allow_entries = self._session_execution_allowed(session_token)
                tha_decision = TradingWindowDecision(
                    symbol=symbol,
                    source="MANUAL_FOCUS_SESSION_FALLBACK",
                    in_window=allow_entries,
                    allow_entries=allow_entries,
                    force_flat=not allow_entries,
                )
                decisions[symbol] = tha_decision
                print(
                    "[THA][SOURCE] "
                    f"symbol={symbol} source=MANUAL_FOCUS_SESSION_FALLBACK segments=1"
                )
                print(
                    "[PIPELINE][THA_GATE] "
                    f"symbol={symbol} in_window={tha_decision.in_window} "
                    f"allow_entries={tha_decision.allow_entries} force_flat={tha_decision.force_flat}"
                )
                continue

            policy = build_trading_window_policy(
                symbol=symbol,
                now=now_utc,
                run_mode=self.run_mode.value,
                trading_hours=trading_hours,
                liquid_hours=liquid_hours,
                timezone=timezone_id,
            )
            print(
                format_tha_source_log(
                    symbol=symbol,
                    source=policy.source,
                    segments=policy.segments,
                )
            )
            tha_decision = resolve_trading_window_decision(policy=policy, now=now_utc)
            if tha_decision.in_window and not tha_decision.allow_entries:
                raise RuntimeError("THA contradiction: inside window but entries blocked")
            decisions[symbol] = tha_decision
            print(
                "[PIPELINE][THA_GATE] "
                f"symbol={symbol} in_window={tha_decision.in_window} "
                f"allow_entries={tha_decision.allow_entries} force_flat={tha_decision.force_flat}"
            )
        return decisions

    @staticmethod
    def _cap_list(items: List[str], limit: int) -> List[str]:
        if len(items) > limit:
            return items[:limit] + ["..."]
        return items

    @staticmethod
    def _manual_focus_candidate(symbol: str, session_phase: str) -> CandidateMetrics:
        risk_tags = [
            "USER_SELECTED_SYMBOL",
            "MANUAL_BYPASS_PRICE_FILTER",
            "MANUAL_BYPASS_FLOAT_FILTER",
            "MANUAL_BYPASS_RVOL_FILTER",
            "MANUAL_BYPASS_CATALYST_FILTER",
            "MANUAL_BYPASS_STOCK_SELECTION",
            "STOCK_SELECTION_BYPASS",
            "SETUP_DETECTION_REQUIRED",
            "RISK_REQUIRED",
            "EXECUTION_REQUIRED",
        ]
        return CandidateMetrics(
            symbol=symbol,
            con_id=None,
            exchange=None,
            session_label=session_phase,
            session_phase=session_phase,
            last_price=None,
            prev_close=None,
            ref_close_rth=None,
            reference_price=None,
            reference_label=None,
            reference_source=None,
            reference_quality_tier=None,
            reference_resolved=None,
            gap_pct=None,
            pct_change=None,
            pct_change_resolved=None,
            pct_change_qualification_usable=None,
            pct_change_execution_usable=None,
            pct_change_source_quality=None,
            pct_change_degraded=None,
            pct_change_synthetic=None,
            pct_change_failure_reason=None,
            gap_pct_resolved=None,
            gap_source=None,
            context_status=None,
            execution_ready=None,
            prep_only=None,
            live_rvol_deferred=None,
            prep_seeded=None,
            live_confirmation_pending=None,
            watchlist_source="MANUAL_FOCUS",
            promotion_reason="manual_focus",
            ibkr_change_pct=None,
            pct_source=None,
            open_relative_pct_change=None,
            hod_pct=None,
            rvol=None,
            rvol_discovery=None,
            rvol_phase=None,
            phase_volume_ratio=None,
            relative_volume=None,
            avg_volume_20d=None,
            adv20_resolved=None,
            degraded_adv20=None,
            adv20_source=None,
            rvol_status=None,
            rvol_failure_reason=None,
            rvol_degraded=None,
            rvol_qualification_usable=None,
            rvol_execution_usable=None,
            degraded_rvol_gate_bypass=None,
            float_shares=None,
            float_source=None,
            float_asof=None,
            float_cache_hit=None,
            float_millions=None,
            volume=None,
            premarket_volume=None,
            dollar_volume=None,
            bid=None,
            ask=None,
            spread=None,
            spread_pct=None,
            halted=None,
            ssr=None,
            catalyst_present=None,
            catalyst_summary=None,
            news_count=None,
            fresh_news_count=None,
            stale_news_count=None,
            top_news_title=None,
            top_news_age_hours=None,
            top_news_catalyst_tag=None,
            news_source_mode=None,
            news_asof=None,
            data_quality_ok=True,
            watchlist_eligible=True,
            focus_eligible=True,
            execution_eligible=None,
            eligibility_reason_codes=list(risk_tags),
            data_quality_flags=[],
            drop_reasons=[],
            rank_score=None,
            rank_components=None,
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            gate_checks={
                "stock_selection_bypass": True,
                "auto_selection_required": False,
                "setup_detection_required": True,
                "risk_required": True,
                "execution_required": True,
            },
            selection_rationale={
                "source": "MANUAL_FOCUS",
                "stock_selection_bypass": True,
                "user_selected": True,
                "auto_selection_required": False,
                "setup_detection_required": True,
                "risk_required": True,
                "execution_required": True,
                "risk_tags": list(risk_tags),
            },
        )

    def _refresh_manual_focus_if_due(self, now_utc: datetime) -> list[str]:
        due = (
            self._manual_focus_last_loaded_utc is None
            or (now_utc - self._manual_focus_last_loaded_utc).total_seconds() >= self._manual_focus_reload_seconds
        )
        if not due:
            return list(self._manual_focus_symbols)

        cfg = load_manual_focus_config()
        symbols = list(cfg.manual_focus) if cfg.enabled else []
        print(
            "[MANUAL_FOCUS][LOAD] "
            f"enabled={cfg.enabled} source={cfg.effective_source} symbols={symbols} "
            f"max={cfg.max_manual_symbols} reload_seconds={cfg.live_reload_seconds}"
        )
        print(f"[MANUAL_FOCUS][NORMALIZED] symbols={symbols}")
        self._manual_focus_enabled = cfg.enabled
        self._manual_focus_reload_seconds = max(1, int(cfg.live_reload_seconds))
        if symbols != self._manual_focus_symbols:
            print(f"[MANUAL_FOCUS] update_detected symbols={symbols}")
        self._manual_focus_symbols = symbols
        self._manual_focus_last_loaded_utc = now_utc
        return list(self._manual_focus_symbols)

    @classmethod
    def _manual_focus_rejection_reason(cls, symbol: str) -> str | None:
        normalized = str(symbol or "").strip().upper()
        if not normalized:
            return "EMPTY_SYMBOL"
        if not cls._MANUAL_SYMBOL_PATTERN.fullmatch(normalized):
            return "INVALID_SYMBOL_FORMAT"
        return None

    def _resolve_manual_focus_candidates(
        self,
        manual_symbols: list[str],
        session_phase: str,
    ) -> tuple[list[CandidateMetrics], list[tuple[str, str]]]:
        accepted: list[CandidateMetrics] = []
        rejected: list[tuple[str, str]] = []
        seen: set[str] = set()
        for raw_symbol in manual_symbols:
            symbol = str(raw_symbol or "").strip().upper()
            if symbol in seen:
                continue
            seen.add(symbol)
            rejection_reason = self._manual_focus_rejection_reason(symbol)
            if rejection_reason:
                print(f"[MANUAL_FOCUS][REJECT] symbol={symbol or '<EMPTY>'} reason={rejection_reason}")
                print(
                    "[ROSS][MANUAL_FOCUS_AUTHORITY] "
                    f"symbol={symbol or '<EMPTY>'} accepted=false "
                    "stock_selection_bypass=true setup_detection_required=true"
                )
                rejected.append((symbol, rejection_reason))
                continue
            print(
                "[MANUAL_FOCUS][ACCEPT] "
                f"symbol={symbol} reason=USER_SELECTED_WATCH_CANDIDATE "
                "stock_selection_bypass=True setup_detection_required=True"
            )
            print(
                "[ROSS][MANUAL_FOCUS_AUTHORITY] "
                f"symbol={symbol} accepted=true "
                "stock_selection_bypass=true setup_detection_required=true"
            )
            accepted.append(self._manual_focus_candidate(symbol, session_phase))
        return accepted, rejected

    def _merge_focus_candidates(
        self,
        scanner_focus: list[CandidateMetrics],
        manual_candidates: list[CandidateMetrics],
        session_phase: str,
    ) -> list[CandidateMetrics]:
        _ = session_phase
        merged: list[CandidateMetrics] = []
        seen: set[str] = set()
        for row in scanner_focus:
            symbol = getattr(row, "symbol", None)
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            merged.append(row)
        for manual_row in manual_candidates:
            symbol = getattr(manual_row, "symbol", None)
            if symbol in seen:
                continue
            merged.append(manual_row)
            seen.add(symbol)
        return merged

    def _ensure_cycle_id(self) -> str:
        if not self._current_cycle_id:
            self._current_cycle_id = str(uuid4())
        return self._current_cycle_id

    def _trace_event(self, stage: str, payload: dict, summary: Optional[str] = None) -> None:
        cycle_id = self._ensure_cycle_id()
        journal = getattr(self, "_ross_journal", None)
        if journal is not None and stage in {"RISK_APPROVED", "RISK_REJECTED", "EXECUTION_RESULT", "ORDER_SUBMITTED"}:
            journal.record(stage, cycle=cycle_id, **{k: payload[k] for k in (
                "symbol", "decision_id", "status", "attempted", "submitted", "broker_order_id") if k in payload})
        self.trace_bus.trace_event(
            stage,
            payload,
            cycle_id=cycle_id,
            run_mode=self.run_mode.value,
            strategy=self.selected_strategy_key,
            summary=summary,
        )

    def _emit_market_session_state(self, session: str, now: datetime | None = None) -> None:
        if session == self._last_market_session:
            return
        timestamp = now or datetime.now(timezone.utc)
        ny_time = to_ny_time(timestamp)
        payload = {
            "session": session,
            "previous_session": self._last_market_session,
            "timestamp_utc": timestamp.isoformat(),
            "ny_time": ny_time.isoformat(),
        }
        self.event_collector.emit(
            event_type="MARKET_SESSION_STATE",
            source="SystemConfig",
            payload=payload,
        )
        self._trace_event("MARKET_SESSION", payload)
        self._last_market_session = session

    def _emit_canonical_halt(
        self,
        *,
        reason_code: str,
        message: str,
        halt_stage: Optional[str] = None,
        details: Optional[dict] = None,
    ) -> None:
        resolved_details = details or {}
        payload = {
            "stage": "HALT",
            "reason_code": reason_code,
            "reason": str(resolved_details.get("reason") or reason_code).lower(),
            "source": str(resolved_details.get("source") or "core_orchestrator"),
            "message": message,
            "halt_stage": halt_stage,
            "details": resolved_details,
        }
        self._last_halt_reason = payload
        self._halt_emitted = True
        self._trace_event("HALT", payload)

    def _trace_halt(
        self,
        *,
        reason_code: str,
        message: str,
        stage: Optional[str] = None,
        details: Optional[dict] = None,
    ) -> None:
        self._emit_canonical_halt(
            reason_code=reason_code,
            message=message,
            halt_stage=stage,
            details=details,
        )

    def _handle_halt_worthy_failure(
        self,
        *,
        reason_code: str,
        message: str,
        halt_stage: str,
        stop_mode: StopMode,
        stop_reason: str,
        stop_source: str,
        details: Optional[dict] = None,
        set_degraded: bool = False,
        shutdown: bool = False,
        request_stop: bool = True,
    ) -> StopMode:
        if set_degraded:
            self._degraded = True
            system_state = getattr(self, "system_state", None)
            if system_state is not None:
                system_state.set_degraded(reason=message)
        should_emit_halt = (not self._halt_emitted)
        if not should_emit_halt and self._last_halt_reason is not None:
            should_emit_halt = (
                self._last_halt_reason.get("reason_code") != reason_code
                or self._last_halt_reason.get("halt_stage") != halt_stage
                or self._last_halt_reason.get("message") != message
            )
        if should_emit_halt:
            self._emit_canonical_halt(
                reason_code=reason_code,
                message=message,
                halt_stage=halt_stage,
                details=details,
            )
        resolved_mode = self.stop_controller.stop_mode() or stop_mode
        if request_stop and not self.stop_controller.is_stop_requested():
            resolved_mode = self._request_stop(
                stop_mode,
                reason=stop_reason,
                source=stop_source,
            )
        if shutdown:
            self._shutdown(self.stop_controller.stop_mode() or resolved_mode)
        return self.stop_controller.stop_mode() or resolved_mode

    def _emit_pending_connectivity_halt(self) -> None:
        if self._halt_emitted or self._pending_connectivity_halt is None:
            return
        self._emit_canonical_halt(**self._pending_connectivity_halt)

    def _selection_spec_summary(self, policy: StockSelectionPolicy) -> dict:
        base = StockSelectionSpec()
        relaxed_gates: list[str] = []
        if policy.gap_min_pct < base.gap_min_pct:
            relaxed_gates.append("gap_min_pct")
        if policy.rvol_min < base.rvol_min:
            relaxed_gates.append("rvol_min")
        if policy.float_max_millions > base.float_max_millions:
            relaxed_gates.append("float_max_millions")
        if policy.min_volume < base.min_volume:
            relaxed_gates.append("min_volume")
        if policy.min_premarket_volume < base.min_premarket_volume:
            relaxed_gates.append("min_premarket_volume")
        if policy.require_catalyst is False and base.require_catalyst:
            relaxed_gates.append("require_catalyst")
        if policy.price_max > base.price_max:
            relaxed_gates.append("price_max")
        return {
            "policy_name": policy.policy_name,
            "top_gainers_n": policy.top_gainers_n,
            "max_symbols_per_cycle": policy.max_symbols_per_cycle,
            "session_allowlist": list(policy.session_allowlist),
            "relaxed_gates": relaxed_gates,
        }

    def replay_events(self, events):
        self.replay_engine.replay(events)

    def replay_cycle_events(self):
        print("[REPLAY] Initiating cycle-scoped replay")
        self.replay_events(self.event_collector.snapshot_cycle())

    def replay_all_events(self):
        print("[REPLAY] Initiating full-run replay")
        self.replay_events(self.event_collector.snapshot_all())

    def _check_daily_loss_limits(self, ny_date: str) -> None:
        if self.run_mode not in {RunMode.PAPER, RunMode.LIVE}:
            return

        daily_pnl = self.event_collector.daily_realised_pnl()
        warning_limit = abs(get_daily_loss_warning_limit())
        hard_limit = abs(get_daily_loss_hard_limit())

        if warning_limit > 0 and daily_pnl <= -warning_limit:
            if self._daily_loss_warning_date != ny_date:
                self._daily_loss_warning_date = ny_date
                print(
                    "[RISK][WARN] Daily loss warning threshold reached "
                    f"pnl={daily_pnl:.2f} limit=-{warning_limit:.2f}"
                )
                self.event_collector.emit(
                    event_type="DAILY_LOSS_WARNING",
                    source="CoreOrchestrator",
                    payload={
                        "run_mode": self.run_mode.value,
                        "daily_pnl": daily_pnl,
                        "warning_limit": warning_limit,
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                )

        if hard_limit > 0 and daily_pnl <= -hard_limit:
            if self._daily_loss_hard_stop_date != ny_date:
                self._daily_loss_hard_stop_date = ny_date
                breaker_id = "DAILY_MAX_LOSS"
                if not self.stop_controller.is_breaker_tripped(breaker_id):
                    self.stop_controller.trip_breaker(
                        breaker_id=breaker_id,
                        reason=(
                            "Daily loss hard stop reached "
                            f"(pnl={daily_pnl:.2f}, limit=-{hard_limit:.2f})"
                        ),
                        source="RiskEngine",
                        details={
                            "daily_pnl": daily_pnl,
                            "hard_limit": hard_limit,
                            "run_mode": self.run_mode.value,
                        },
                    )
                print(
                    "[CIRCUIT_BREAKER] Daily loss hard stop triggered "
                    f"pnl={daily_pnl:.2f} limit=-{hard_limit:.2f}"
                )
                self.event_collector.emit(
                    event_type="CIRCUIT_BREAKER_TRIGGERED",
                    source="CoreOrchestrator",
                    payload={
                        "run_mode": self.run_mode.value,
                        "breaches": ["DAILY_MAX_LOSS"],
                        "limits": {"daily_loss_hard_limit": hard_limit},
                        "metrics": {"daily_pnl": daily_pnl},
                        "timestamp": datetime.utcnow().isoformat(),
                    },
                )

    def _stop_payload(self, mode: Optional[StopMode] = None) -> dict:
        resolved_mode = mode or self.stop_controller.stop_mode() or StopMode.GRACEFUL
        return {
            "mode": resolved_mode.value,
            "reason": self.stop_controller.stop_reason() or "No reason provided",
            "source": self.stop_controller.stop_source() or "Unknown",
            "run_mode": self.run_mode.value,
            "tick": self.sim_clock.now(),
        }

    def _request_stop(self, mode: StopMode, reason: str, source: str) -> StopMode:
        previous_mode = self.stop_controller.stop_mode()
        self.stop_controller.request_stop(mode, reason, source)
        resolved_mode = self.stop_controller.stop_mode() or mode
        self._halted = True
        if previous_mode is None:
            self.event_collector.emit(
                event_type="SHUTDOWN_REQUESTED",
                source="CoreOrchestrator",
                payload=self._stop_payload(resolved_mode),
                include_cycle=False,
            )
        if resolved_mode == StopMode.PANIC and (
            previous_mode is None or previous_mode == StopMode.GRACEFUL
        ):
            self.event_collector.emit(
                event_type="PANIC_STOP_TRIGGERED",
                source="CoreOrchestrator",
                payload=self._stop_payload(resolved_mode),
                include_cycle=False,
            )
        return resolved_mode

    def _poll_acquisition_stop(self) -> bool:
        stop_file = os.environ.get("PR1090_STOP_FILE")
        if stop_file and Path(stop_file).is_file() and not self.stop_controller.is_stop_requested():
            self._request_stop(StopMode.GRACEFUL, reason="Supervisor stop requested", source="PR1090")
        return self.stop_controller.is_stop_requested()

    def _wait_for_stop(self, seconds: float) -> bool:
        import time
        deadline = time.monotonic() + max(0, seconds)
        while True:
            if self._poll_acquisition_stop():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.1, remaining))

    def _stop_requested_at_boundary(self, stage_label: str) -> bool:
        if self.stop_controller.is_stop_requested():
            mode = self.stop_controller.stop_mode() or StopMode.GRACEFUL
            print(
                f"[STOP] Stop requested at stage boundary '{stage_label}' "
                f"— mode={mode.value}"
            )
            self._halted = True
            self._trace_halt(
                reason_code="STOP_REQUESTED",
                message=f"Stop requested at stage boundary {stage_label}",
                stage=stage_label,
                details={"mode": mode.value},
            )
            return True
        if self._halted:
            print(
                f"[STOP] Orchestrator halted prior to stage '{stage_label}' "
                "— exiting cycle safely."
            )
            self._trace_halt(
                reason_code="HALTED",
                message=f"Orchestrator halted prior to stage {stage_label}",
                stage=stage_label,
            )
            return True
        return False

    def _handle_keyboard_interrupt(self):
        # Own the interval from first-stop publication through shutdown. A
        # nested interrupt never returns to a caller to choose a default mode.
        try:
            mode = self.stop_controller.transition_keyboard_interrupt()
            self._halted = True
            self.event_collector.emit(
                event_type="SHUTDOWN_REQUESTED" if mode == StopMode.GRACEFUL else "PANIC_STOP_TRIGGERED",
                source="CoreOrchestrator",
                payload=self._stop_payload(mode),
                include_cycle=False,
            )
            if self.stop_controller.stop_mode() == StopMode.PANIC:
                self._shutdown(self.stop_controller.stop_mode())
                return
            print(
                "[SUMMARY]\n"
                f"cycles_run={self._pipeline_runtime_counts.get('cycles_run', 0)}\n"
                f"watchlist_count={self._pipeline_runtime_counts.get('watchlist_count', 0)}\n"
                f"setups_detected={self._pipeline_runtime_counts.get('setups_detected', 0)}\n"
                f"triggers_fired={self._pipeline_runtime_counts.get('triggers_fired', 0)}\n"
                f"trade_intents={self._pipeline_runtime_counts.get('trade_intents', 0)}"
            )
            if hasattr(self, "strategy_runner") and self.strategy_runner is not None:
                self.strategy_runner.emit_shutdown_summary()
            print("[SHUTDOWN] KeyboardInterrupt: graceful stop requested.")
            self._shutdown(self.stop_controller.stop_mode())
        except KeyboardInterrupt:
            self.stop_controller.request_stop(
                StopMode.PANIC, reason="KeyboardInterrupt (escalation)", source="Main"
            )
            self._halted = True
            try:
                self.event_collector.emit(
                    event_type="PANIC_STOP_TRIGGERED", source="CoreOrchestrator",
                    payload=self._stop_payload(StopMode.PANIC), include_cycle=False,
                )
            finally:
                self._shutdown(self.stop_controller.stop_mode())

    def run_forever(self, cycle_sleep_seconds=None, max_cycles=None) -> None:
        try:
            self._run_forever_inner(cycle_sleep_seconds, max_cycles)
        except KeyboardInterrupt:
            # Shutdown after a bounded loop is outside its inner try boundary.
            self._handle_keyboard_interrupt()
        finally:
            if not getattr(self, "_shutdown_finished", False):
                try:
                    if not self.stop_controller.is_stop_requested():
                        self._request_stop(StopMode.GRACEFUL, reason="Runtime finalization", source="CoreOrchestrator")
                    self._shutdown(self.stop_controller.stop_mode())
                except KeyboardInterrupt:
                    self._handle_keyboard_interrupt()

    def _run_forever_inner(
        self,
        cycle_sleep_seconds: Optional[int] = None,
        max_cycles: Optional[int] = None,
    ) -> None:
        """
        Continuous orchestrator loop with integrated stop handling.

        - Respects market session gates for LIVE mode.
        - Responds to KeyboardInterrupt with graceful then panic escalation.
        - Executes shutdown sequence when stop is requested.
        """

        from src.config.system_config import (
            ACTIVE_SESSIONS,
            CYCLE_SLEEP_SECONDS,
            get_current_market_session,
        )
        import time

        sleep_seconds = (
            CYCLE_SLEEP_SECONDS if cycle_sleep_seconds is None else cycle_sleep_seconds
        )
        cycles_run = 0
        retry_count = 0
        performed_shutdown = False
        self._halt_emitted = False
        self._pending_connectivity_halt = None

        while True:
            try:
                stop_file = os.environ.get("PR1090_STOP_FILE")
                if stop_file and Path(stop_file).is_file():
                    self._request_stop(StopMode.GRACEFUL, reason="Supervisor stop requested", source="PR1090")
                if not self._clean_start_ready_for_trading:
                    print("[CLEAN_START][BLOCK] reason=DIRTY_SESSION_AFTER_CLEAN_ATTEMPT")
                    self._request_stop(
                        StopMode.GRACEFUL,
                        reason="DIRTY_SESSION_AFTER_CLEAN_ATTEMPT",
                        source="CoreOrchestrator",
                    )
                    self._shutdown(self.stop_controller.stop_mode())
                    performed_shutdown = True
                    break

                if self.stop_controller.is_stop_requested():
                    if self._pending_connectivity_halt and not self._halt_emitted:
                        self._emit_canonical_halt(**self._pending_connectivity_halt)
                    self._shutdown(self.stop_controller.stop_mode())
                    performed_shutdown = True
                    break

                if max_cycles is not None and cycles_run >= max_cycles:
                    self._emit_pending_connectivity_halt()
                    break

                print("[CYCLE] Starting orchestrator cycle.")
                current_session = get_current_market_session()
                detected_session = normalize_session_label(
                    resolve_market_session_context(datetime.now(timezone.utc)).phase
                )
                self._emit_market_session_state(current_session)
                print(f"[SESSION][DETECTED] session={detected_session}")
                print(f"[SESSION] Detected market session: {current_session}")
                if current_session in ACTIVE_SESSIONS:
                    print(
                        "[SESSION] System WOULD consider trading allowed in this session "
                        "(teaching-only)."
                    )
                else:
                    print(
                        "[SESSION] System WOULD treat market as closed (teaching-only)."
                    )
                if current_session in {"PRE", "CLOSED"}:
                    with acquisition_scope(self._poll_acquisition_stop):
                        self.run_preparation_mode()
                if self.run_mode == RunMode.LIVE and current_session == "CLOSED":
                    print(
                        "[GATE] RUN_MODE is LIVE while session is CLOSED. "
                        "Skipping orchestrator.run_once() to maintain teaching-first safety."
                    )
                    print(
                        "[GATE] Teaching note: PAPER would still run for education, "
                        "but LIVE waits for an open session."
                    )
                    if max_cycles is not None:
                        cycles_run += 1
                        if cycles_run >= max_cycles:
                            break
                else:
                    print(
                        "[SAFETY] RUN_MODE and session allow safe progression to orchestrator.run_once()."
                    )
                    with acquisition_scope(self._poll_acquisition_stop):
                        should_continue = self.run_once()
                    cycles_run += 1
                    retry_count = 0
                    if should_continue is False:
                        if not self.stop_controller.is_stop_requested():
                            self._request_stop(
                                StopMode.GRACEFUL,
                                reason="Cycle requested halt",
                                source="CoreOrchestrator",
                            )
                        self._shutdown(self.stop_controller.stop_mode())
                        performed_shutdown = True
                        break

                print(f"[SLEEP] Sleeping for {sleep_seconds} seconds before next cycle.")
                if self._wait_for_stop(sleep_seconds):
                    break
            except AcquisitionCancelled:
                # Leave acquisition scope before executing every shutdown hook.
                break
            except (ProviderConnectionError, ConnectionError, TimeoutError) as exc:
                if self.run_mode == RunMode.LIVE:
                    print(f"[CONNECTIVITY] Provider connectivity failure in LIVE mode: {exc}")
                    self._handle_halt_worthy_failure(
                        reason_code="CONNECTIVITY_FAILURE",
                        message=str(exc),
                        halt_stage="CONNECTIVITY",
                        stop_mode=StopMode.GRACEFUL,
                        stop_reason="Connectivity failure in LIVE mode",
                        stop_source="CoreOrchestrator",
                        shutdown=True,
                    )
                    performed_shutdown = True
                    break

                retry_count += 1
                self._degraded = True
                backoff_seconds = min(60, max(1, int(2 ** (retry_count - 1))))
                next_attempt = datetime.now(timezone.utc) + timedelta(seconds=backoff_seconds)
                if max_cycles is not None:
                    print(
                        "[CONNECTIVITY] "
                        "Max cycles set; aborting after connectivity error."
                    )
                    self._handle_halt_worthy_failure(
                        reason_code="CONNECTIVITY_FAILURE",
                        message=str(exc),
                        halt_stage="CONNECTIVITY",
                        stop_mode=StopMode.GRACEFUL,
                        stop_reason="Connectivity error with max_cycles",
                        stop_source="CoreOrchestrator",
                        details={
                            "retry": retry_count,
                            "reason": "provider_connection_failure",
                            "provider": "IBKR",
                            "abort_reason": "max_cycles",
                        },
                        set_degraded=True,
                        shutdown=True,
                    )
                    performed_shutdown = True
                    break
                self._handle_halt_worthy_failure(
                    reason_code="CONNECTIVITY_FAILURE",
                    message=str(exc),
                    halt_stage="CONNECTIVITY",
                    stop_mode=StopMode.GRACEFUL,
                    stop_reason="Connectivity failure in READ_ONLY mode",
                    stop_source="CoreOrchestrator",
                    details={
                        "reason": "connectivity_failure",
                        "provider": "IBKR",
                        "mode": self.run_mode.value if hasattr(self.run_mode, "value") else str(self.run_mode),
                        "source": "scanner_runner",
                    },
                    set_degraded=True,
                    shutdown=False,
                    request_stop=False,
                )
                self._pending_connectivity_halt = None
                print("STATE=DEGRADED")
                print("reason=provider_connection_failure")
                print("provider=IBKR")
                print(
                    "[TRACEABILITY] "
                    "STATE=DEGRADED reason=provider_connection_failure provider=IBKR"
                )
                print(
                    "[CONNECTIVITY] "
                    f"STATE=DEGRADED retry={retry_count} backoff={backoff_seconds}s "
                    f"next_attempt={next_attempt.isoformat()}"
                )
                self._trace_event(
                    "CONNECTIVITY_RETRY",
                    {
                        "reason_code": "CONNECTIVITY_RETRY",
                        "message": str(exc),
                        "stage": "CONNECTIVITY",
                        "details": {
                            "retry": retry_count,
                            "backoff_seconds": backoff_seconds,
                            "next_attempt": next_attempt.isoformat(),
                            "reason": "provider_connection_failure",
                            "provider": "IBKR",
                        },
                    },
                )
                if self._wait_for_stop(backoff_seconds):
                    break
            except KeyboardInterrupt:
                self._handle_keyboard_interrupt()
                return
        if not performed_shutdown:
            if not self.stop_controller.is_stop_requested():
                self._request_stop(
                    StopMode.GRACEFUL,
                    reason="Run loop complete",
                    source="CoreOrchestrator",
                )
            if self._pending_connectivity_halt and not self._halt_emitted:
                self._emit_canonical_halt(**self._pending_connectivity_halt)
            self._shutdown(self.stop_controller.stop_mode())

    def run_once(self) -> bool:
        """Run a single conceptual system cycle in teaching order."""
        if self._stop_requested_at_boundary("PRE_CYCLE"):
            return False
        try:
            return self._run_once_inner()
        except ProviderConnectionError:
            raise
        except SystemExit:
            raise
        except Exception as exc:
            return self._handle_fault(exc)

    def _require_ross_sim_mode(self):
        if (self.run_mode != RunMode.SIM
                or self.runtime_mode_manager.resolved_mode != RunMode.SIM
                or RunMode(get_config("RUN_MODE_EFFECTIVE")) != RunMode.SIM
                or self.selected_strategy_key != "ross_momentum"
                or self.primary_strategy_key != "ross_momentum"
                or self._enabled_strategy_keys() != ["ross_momentum"]
                or self._paper_release is not None):
            raise RuntimeError("Ross replay requires a dedicated P01 SIM orchestrator")

    def configure_ross_sim(self, *, cash_cents, history, next_frame, setup_workers=1, native_client=None,
                           recovery=None):
        """Dedicated SIM replay. Parallel preparation requires thread-safe, read-only history."""
        from src.strategies.ross_momentum.three_engine_replay import RossSimSession

        self._require_ross_sim_mode()
        if (getattr(self, "_ross_sim_session", None) is not None
                or getattr(self, "_current_cycle_id", None)
                or self.trade_registry.snapshot() or not callable(next_frame)):
            raise RuntimeError("a fresh SIM orchestrator and frame source are required")
        session = RossSimSession(cash=cash_cents, history=history, risk=self.risk_engine,
                                 entry_guard=self._ross_sim_entry_guard, setup_workers=setup_workers,
                                 native_client=native_client)
        session.account.trading_day_for = self.daily_risk_governor.trading_day_for
        if recovery is not None:
            session.restore_checkpoint(**recovery)
        self._ross_sim_next_frame = next_frame
        self._ross_sim_session = session
        return session

    def _ross_sim_entry_guard(self, plan, now):
        self._require_ross_sim_mode()
        session = self._ross_sim_session
        if session.now != now or session.account.risk is not self.risk_engine:
            return "SIM_CONTEXT_CHANGED"
        if self._stop_requested_at_boundary("ROSS_SIM_ENTRY"):
            return "STOP_REQUESTED"
        if self.trade_registry.snapshot() or self.trade_management_engine.snapshot_positions():
            return "SIM_EXTERNAL_EXPOSURE"
        if not self._startup_recovery_complete_for_arbitration():
            return "STARTUP_RECOVERY"
        clock = session.decision_at
        if not self._autonomous_recovery_allows_new_entries(cycle_started_at=clock):
            return "AUTONOMOUS_RECOVERY"
        if not self._daily_risk_allows_new_entries(cycle_started_at=clock):
            return "DAILY_RISK"
        if plan.stock not in session.selection.risk_facts:
            return "ROSS_RISK_EVIDENCE_MISSING"
        return None

    def _run_ross_sim_cycle(self, session):
        self._require_ross_sim_mode()
        self._current_cycle_id = str(uuid4())
        frame = self._ross_sim_next_frame()
        if frame is None:
            return False
        accepted = session.advance(frame)
        self._trace_event("ROSS_SIM_CYCLE", {
            "observed_at": frame.now,
            "decision_at_utc": session.decision_at.isoformat(),
            "watch": [s.key for s in session.selection.watch],
            "focus": [s.key for s in session.selection.focus],
            "prepared": [p.key for p in session.pending.values()],
            "native_receipts": session.native_client is not None,
            "exit_recovery_only": session.account.recovery_only,
            "sim_exits": [{"key": key, "phase": trade.exit_phase, "attempt": trade.exit_attempt,
                           "revision": trade.exit_revision, "owned": trade.owned,
                           "sell_quantity": session.exit_quantities.get(key, 0)}
                          for key, trade in session.account.trades.items() if trade.exit_phase],
            "detected_setups": {stock.key: [r.setup_family_id or r.setup_id for r in results if r.detected]
                                for stock, results in session.observations.items()},
            "accepted": list(accepted),
            "rejected": session.rejected,
            "risk_decisions": [{"key": key, "reasons": codes}
                               for key, codes in session.last_decisions.items()],
            "available_cents": session.account.available,
        })
        return True

    def _run_once_inner(self) -> bool:
        session = getattr(self, "_ross_sim_session", None)
        if session is not None:
            return self._run_ross_sim_cycle(session)
        print("[INFO] Starting orchestrator cycle (teaching-only).")
        reset_pipeline_trace_cycle()
        self._current_cycle_id = str(uuid4())
        self._last_halt_reason = None
        cycle_started_at = datetime.now(timezone.utc)
        ny_time = to_ny_time(cycle_started_at)
        uk_time = to_uk_time(cycle_started_at)
        forced_session = str(os.getenv("FORCE_SESSION") or "").strip().upper()
        forced_session_applied = normalize_session_label(forced_session) if forced_session else ""

        if forced_session:
            if not forced_session_applied:
                forced_session_applied = forced_session

            print(
                "[SESSION][FORCED_OVERRIDE] "
                f"requested={forced_session} applied={forced_session_applied}"
            )
        resolved_session = (
            normalize_session_label(forced_session)
            if forced_session
            else normalize_session_label(market_session_phase(cycle_started_at))
        )
        calendar_session = resolve_calendar_session(cycle_started_at)
        session_phase = resolved_session
        print(f"[SESSION][FINAL] resolved_session={resolved_session}")
        print(
            "[SESSION][CALENDAR] "
            f"symbol=SYSTEM calendar_session={calendar_session}"
        )
        print(
            "[SESSION] "
            f"phase={session_phase} ny_time={ny_time.isoformat()} "
            f"uk_time={uk_time.isoformat()} utc={cycle_started_at.isoformat()}"
        )
        self._maybe_run_scheduled_prep_update(
            cycle_started_at,
            session_phase,
        )
        return self._run_manager_pipeline(
            cycle_started_at=cycle_started_at,
            ny_time=ny_time,
            uk_time=uk_time,
            session_phase=session_phase,
            forced_session_label=forced_session_applied or None,
            forced_session_source="FORCE_SESSION" if forced_session_applied else None,
        )

    def _active_policy_v2(self) -> StrategyPolicyV2 | None:
        policy_v2 = resolve_policy_v2(self.selected_strategy_key)
        if policy_v2 and is_policy_v2_enabled_for_strategy(self.selected_strategy_key):
            return policy_v2
        return None

    def _build_watchlist_focus_v2(
        self,
        policy: StrategyPolicyV2,
        observations: list[CandidateMetrics],
    ) -> tuple[list[CandidateMetrics], list[CandidateMetrics]]:
        adapted = candidates_metrics_to_v2(observations)
        selection = SelectionEngineV2().evaluate(policy, adapted)
        ranking = RankingEngineV2().rank(policy, selection.eligible)
        watchlist_symbols = {item.get("symbol", "") for item in WatchlistBuilderV2().build(policy, ranking.ranked).watchlist}
        focus_symbols = {item.get("symbol", "") for item in FocusBuilderV2().build(policy, ranking.ranked).focus}

        by_symbol = {row.symbol: row for row in observations}
        watchlist = [by_symbol[symbol] for symbol in sorted(watchlist_symbols) if symbol in by_symbol]
        focus = [by_symbol[symbol] for symbol in sorted(focus_symbols) if symbol in by_symbol]
        # keep deterministic ranked order per tie-breakers from builders
        ranked_symbols = [row.candidate.get("symbol", "") for row in sorted(
            ranking.ranked,
            key=lambda row: (
                -row.score,
                -(float(row.candidate.get("pct_change") or 0.0)),
                -(float(row.candidate.get("dollar_volume") or 0.0)),
                str(row.candidate.get("symbol") or ""),
            ),
        )]
        watchlist = [by_symbol[symbol] for symbol in ranked_symbols if symbol in watchlist_symbols and symbol in by_symbol]
        focus = [by_symbol[symbol] for symbol in ranked_symbols if symbol in focus_symbols and symbol in by_symbol]
        return watchlist, focus


    def _startup_recovery_allows_strategy_execution(self) -> bool:
        checker = getattr(self.execution_engine, "startup_recovery_complete", None)
        if callable(checker) and checker():
            return True
        state = getattr(self.execution_engine, "startup_recovery_state", "UNKNOWN")
        reason_getter = getattr(self.execution_engine, "startup_recovery_block_reason", None)
        reason = reason_getter() if callable(reason_getter) else str(state)
        print(
            "[RECOVERY][FAILED] "
            f"state={getattr(state, 'value', state)} reason={reason} action=BLOCK_TRADING"
        )
        return False

    def _startup_recovery_complete_for_arbitration(self) -> bool:
        checker = getattr(self.execution_engine, "startup_recovery_complete", None)
        if callable(checker):
            return bool(checker())
        return True

    def _refresh_required_native_valuations(self) -> None:
        """Acquire qualified marks for existing native roots before entry risk.

        Financial fills, reconciliation and authorized protection/management run
        before this optional valuation path. No client discovery or connection is
        allowed here; unavailable quotes revoke earlier process-local permission.
        """
        if not get_config("DAILY_RISK_INCLUDE_UNREALIZED"):
            return
        lifecycle = self.trade_lifecycle_engine
        requirements = lifecycle.native_valuation_requirements()
        if not requirements:
            return
        for requirement in requirements:
            lifecycle.mark_native_valuation_unavailable(
                requirement["root_order_id"], "NATIVE_VALUATION_REFRESH_REQUIRED")
        try:
            engine = self.execution_engine
            client = engine._native_callback_client()
            scope = engine._native_scope
            if (client is None or scope is None or scope[1] is not client
                    or self.connection_manager.get_ibkr_client(ensure_connected=False) is not client):
                return
            client_id = getattr(client, "client_id", None)
            epoch = getattr(client, "_position_connection_epoch", None)
            if (type(client_id) is not int or type(epoch) is not int
                    or not client.isConnected() or client._stop_event.is_set()):
                return
            from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
            now = datetime.now(timezone.utc)
            truth = getattr(self, "_latest_position_truth_snapshot", None)
            if (truth is None or truth.snapshot_status != "HEALTHY"
                    or not 0 <= (now - scope[2]).total_seconds() <= get_ibkr_snapshot_max_age_seconds()
                    or not lifecycle.native_feedback_snapshot()["available"]):
                return
            quantities = {}
            for row in requirements:
                quantities[row["symbol"]] = quantities.get(row["symbol"], 0) + row["quantity"]
            eligible = []
            for row in requirements:
                broker_position = truth.broker_positions.get(row["symbol"])
                system_position = truth.system_positions.get(row["symbol"])
                if (row["account"] == scope[0] and row["client_id"] == client_id
                        and row["connection_epoch"] == epoch and broker_position is not None
                        and system_position is not None and type(broker_position.con_id) is int
                        and broker_position.con_id == row["con_id"]
                        and broker_position.quantity == system_position.quantity == quantities[row["symbol"]]
                        and engine.post_fill_lifecycle.assess_trade_stop_protection(
                            row["root_order_id"])["protected"]):
                    eligible.append(row)
            if not eligible:
                return
            if self.market_data_snapshot_manager is None:
                self.market_data_snapshot_manager = MarketDataSnapshotManager(
                    self.connection_manager.optional_client)
            values, qualities = self.market_data_snapshot_manager.batch_snapshots(
                sorted({row["symbol"] for row in eligible}), expected_client=client,
                expected_connection_epoch=epoch)
            from src.core.engines.trade_lifecycle_engine import NativeValuationObservation
            from src.domain.quote_freshness import evidence_rejection, quote_evidence
            from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
            for row in eligible:
                quote = MarketDataSnapshotManager.clean_snapshot(values, qualities, row["symbol"])
                now = datetime.now(timezone.utc)
                if (quote is None or engine._native_callback_client() is not client
                        or engine._native_scope != scope
                        or self.connection_manager.get_ibkr_client(ensure_connected=False) is not client
                        or not client.isConnected() or client._stop_event.is_set()
                        or getattr(client, "client_id", None) != client_id
                        or getattr(client, "_position_connection_epoch", None) != epoch
                        or not 0 <= (now - scope[2]).total_seconds() <= get_ibkr_snapshot_max_age_seconds()):
                    continue
                if (quote.source != "IBKR" or quote.market_data_type != "LIVE"
                        or quote.returned_market_data_type != "LIVE"
                        or quote.market_data_type_confirmed is not True
                        or quote.snapshot_complete is not True or quote.broker_errors
                        or quote.field_availability.get("last") is not True
                        or quote.con_id != row["con_id"] or type(quote.con_id) is not int
                        or quote.client_id != client_id or type(quote.client_id) is not int
                        or quote.connection_epoch != epoch or type(quote.connection_epoch) is not int
                        or evidence_rejection(quote_evidence(quote.market_timestamp_utc,
                            quote.timestamp_source, quote.data_quality_flags), now=now)):
                    continue
                binding = {key: row[key] for key in (
                    "root_order_id", "account", "strategy", "symbol", "side", "con_id",
                    "client_id", "connection_epoch", "quantity", "entry_avg_price",
                    "basis_event_ids", "last_fill_timestamp")}
                lifecycle.apply_native_valuation(NativeValuationObservation(**binding,
                    price=quote.last, market_timestamp=quote.market_timestamp_utc.isoformat(),
                    acquisition_completed_at=quote.request_completed_at_utc,
                    request_id=quote.request_id, source=quote.source,
                    timestamp_kind=quote.timestamp_source, market_data_type=quote.returned_market_data_type,
                    completed=quote.snapshot_complete, quality_flags=tuple(quote.data_quality_flags)),
                    now=now, max_age_seconds=get_ibkr_snapshot_max_age_seconds(), source_client=client)
        except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
            raise
        except Exception as exc:
            print(f"[DAILY_RISK][NATIVE_VALUATION_UNAVAILABLE] reason={exc}")

    def _refresh_native_roundtrip_fees(self) -> None:
        """Optionally enroll complete same-day positive native fee evidence.

        Currency acquisition is not a financial write. Unsupported observations
        preserve GROSS; an attempted financial pair has its own irreversible
        lifecycle gate and is never retried through this discovery boundary.
        """
        if self.run_mode != RunMode.PAPER:
            return
        lifecycle = self.trade_lifecycle_engine
        reader = getattr(lifecycle, "native_fee_feedback_snapshot", None)
        candidate_reader = getattr(self.execution_engine, "native_roundtrip_fee_candidates", None)
        if not callable(reader) or not callable(candidate_reader):
            return
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        from src.core.engines.trade_lifecycle_engine import NativeRoundtripFeeObservation
        now = datetime.now(timezone.utc)
        state = reader(now=now, max_age_seconds=get_ibkr_snapshot_max_age_seconds())
        attempted = state.get("states") or {}
        candidates = candidate_reader()
        diagnostics = self.__dict__.setdefault("_latest_native_fee_currency_queries", {})
        for root_id, candidate in candidates.items():
            if root_id in attempted:
                continue
            client = candidate["source_client"]
            scope = self.execution_engine._native_scope
            def current_scope(checked_at):
                truth = getattr(self, "_latest_position_truth_snapshot", None)
                return (scope is not None and self.execution_engine._native_scope == scope
                    and self.execution_engine._native_callback_client() is client and scope[1] is client
                    and self.connection_manager.get_ibkr_client(ensure_connected=False) is client
                    and scope[0] == candidate["account"] and client.isConnected()
                    and not client._stop_event.is_set() and truth is not None
                    and truth.snapshot_status == "HEALTHY"
                    and 0 <= (checked_at - scope[2]).total_seconds() <= get_ibkr_snapshot_max_age_seconds()
                    and getattr(truth.broker_positions.get(self.execution_engine._native_orders[root_id]["symbol"]),
                        "quantity", 0) == 0
                    and getattr(truth.system_positions.get(self.execution_engine._native_orders[root_id]["symbol"]),
                        "quantity", 0) == 0)
            try:
                now = datetime.now(timezone.utc)
                if not current_scope(now):
                    continue
                # Receipt time is never an economic-day substitute.
                days = {self.daily_risk_governor.trading_day_for(row["execution"]["timestamp_utc"])
                        for row in candidate["fee_observations"]}
                if len(days) != 1:
                    continue
                key = (candidate["account"], client, client._position_connection_epoch)
                previous = diagnostics.get(key)
                if previous is not None and previous["unsafe_cleanup"]:
                    continue  # Inspection diagnostic only; grants no money permission.
                result = previous["result"] if previous is not None else None
                if (result is None or result.status != "COMPLETE" or result.completed_at is None
                        or not 0 <= (now-result.completed_at).total_seconds() <= get_ibkr_snapshot_max_age_seconds()):
                    # A raised/control-flow read may leave cleanup unconfirmed.
                    # This diagnostic fences acquisition only, never financial facts.
                    diagnostics[key] = {"result": None, "unsafe_cleanup": True}
                    result = client.account_currency_snapshot(expected_account=candidate["account"])
                    unsafe = result.request_id is not None and result.status in {
                        "CLEANUP_UNCONFIRMED", "OWNERSHIP_LOST", "IDENTITY_CONFLICT", "ERROR", "SCOPE_CHANGED", "DISCONNECTED"}
                    diagnostics[key] = {"result": result, "unsafe_cleanup": unsafe}
                now = datetime.now(timezone.utc)
                current = candidate_reader().get(root_id)
                if (result.status != "COMPLETE" or not current_scope(now) or current is None
                        or current["source_client"] is not client
                        or any(current[name] != candidate[name] for name in (
                            "account", "decision_id", "basis_event_ids", "entry_terminal", "entry_status",
                            "entry_requested_quantity", "entry_filled_quantity"))):
                    continue
                observation = NativeRoundtripFeeObservation(**{name: current[name] for name in (
                    "root_order_id", "basis_event_ids", "entry_terminal", "entry_status",
                    "entry_requested_quantity", "entry_filled_quantity", "fee_observations")},
                    account_currency_result=result)
                lifecycle.apply_native_roundtrip_fees(observation, source_client=client, now=now,
                    max_age_seconds=get_ibkr_snapshot_max_age_seconds(),
                    trading_day_for=self.daily_risk_governor.trading_day_for)
            except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
                raise
            except Exception as exc:
                print(f"[DAILY_RISK][NATIVE_FEE_NO_NET] root={root_id} reason={exc}")

    def _daily_risk_allows_new_entries(self, *, cycle_started_at: datetime) -> bool:
        session = getattr(self, "_ross_sim_session", None) if self.run_mode == RunMode.SIM else None
        replay = {}
        if session is None:
            self._refresh_native_roundtrip_fees()
            self._refresh_required_native_valuations()
        else:
            replay["sim_closes"] = session.account.closed_outcomes(session.now)
        # Acquisition may consume time. Retain the cycle's audit identity, but
        # assess current valuation age against the actual post-acquisition clock.
        decision = self.daily_risk_governor.evaluate(
            run_mode=self.run_mode.value,
            recovery_complete=self._startup_recovery_complete_for_arbitration(),
            now=cycle_started_at if session is not None else datetime.now(timezone.utc),
            **replay,
            is_new_entry=True,
            event_collector=self.event_collector,
            storage_engine=self.storage_engine,
            trade_lifecycle_engine=self.trade_lifecycle_engine,
            provider=getattr(self.execution_engine, "provider", None),
            audit_payload={
                "cycle_id": self._ensure_cycle_id(),
                "source": "CoreOrchestrator",
                "stage": "PRE_STRATEGY",
            },
        )
        if not decision.blocks_new_entries:
            return True
        print(
            "[DAILY_RISK][BLOCK_NEW_ENTRIES] "
            f"status={decision.status.value} reason={decision.reason} day={decision.trading_day}"
        )
        self._trace_halt(
            reason_code=f"DAILY_RISK_{decision.status.value}",
            message=decision.reason,
            stage="DAILY_RISK",
        )
        return False

    def _autonomous_recovery_allows_new_entries(self, *, cycle_started_at: datetime) -> bool:
        authority = getattr(self, "autonomous_recovery_authority", None)
        if authority is None:
            return True
        evidence = self._autonomous_recovery_pre_strategy_evidence(cycle_started_at=cycle_started_at)
        current = authority.evaluate(
            run_mode=self.run_mode.value,
            event_collector=self.event_collector,
            **evidence,
        )
        if not current.blocks_new_entries:
            return True
        print(
            "[AUTONOMOUS_RECOVERY][BLOCK_NEW_ENTRIES] "
            f"status={current.recovery_status.value} reason={current.rationale}"
        )
        self._trace_halt(
            reason_code=f"AUTONOMOUS_RECOVERY_{current.recovery_status.value}",
            message=current.rationale,
            stage="AUTONOMOUS_RECOVERY",
        )
        return False

    def _autonomous_recovery_pre_strategy_evidence(self, *, cycle_started_at: datetime) -> dict:
        evidence_provider = getattr(self, "autonomous_recovery_evidence_provider", None)
        provided: dict = {}
        if callable(evidence_provider):
            try:
                provided = dict(evidence_provider(cycle_started_at=cycle_started_at) or {})
            except TypeError:
                provided = dict(evidence_provider() or {})
        audit_payload = {
            "cycle_id": self._ensure_cycle_id(),
            "source": "CoreOrchestrator",
            "stage": "PRE_STRATEGY",
            "cycle_started_at": cycle_started_at.isoformat(),
        }
        audit_payload.update(dict(provided.pop("audit_payload", {}) or {}))
        evidence = {
            "broker_connected": True,
            "broker_truth_available": True,
            "storage_available": True,
            "storage_replay_required": False,
            "event_replay_complete": True,
            "daily_risk_recovered": True,
            "lifecycle_recovered": True,
            "order_state_known": True,
            "position_state_matches": True,
            "fill_state_matches": True,
            "stop_protection_missing": False,
            "target_state_unknown": False,
            "trailing_state_unknown": False,
            "market_data_stale": False,
            "config_valid": True,
            "clock_or_session_valid": True,
            "audit_payload": audit_payload,
        }
        evidence.update(provided)
        return evidence

    def _run_analytics_authority(
        self,
        *,
        cycle_started_at: datetime,
        cycle_ended_at: datetime,
        execution_output: list,
    ):
        authority = getattr(self, "analytics_authority", None)
        if authority is None:
            return None
        try:
            snapshot = authority.evaluate(
                run_id=getattr(self.storage_engine, "run_id", None),
                trading_day=cycle_started_at.date().isoformat(),
                run_mode=self.run_mode.value,
                now=cycle_ended_at,
                event_collector=self.event_collector,
                storage_engine=self.storage_engine,
                trade_lifecycle_engine=self.trade_lifecycle_engine,
                execution_results=execution_output,
                event_replay_complete=True,
            )
            print(
                "[ANALYTICS] "
                f"trades={snapshot.trade_count} attempted={snapshot.attempted_trade_count} "
                f"blocked={snapshot.blocked_trade_count} realized_pnl={snapshot.realized_pnl:.2f} "
                f"data_quality_issues={snapshot.data_quality_issue_count}"
            )
            return snapshot
        except Exception as exc:
            self._degraded = True
            print(f"[ANALYTICS][DEGRADED] reason={type(exc).__name__}:{exc}")
            try:
                self.event_collector.emit(
                    event_type="ANALYTICS_DATA_QUALITY_ISSUE",
                    source="CoreOrchestrator",
                    payload={
                        "issue_id": f"analytics-dq-{uuid4().hex[:12]}",
                        "code": "ANALYTICS_EVALUATION_FAILED",
                        "severity": "ERROR",
                        "source": "CoreOrchestrator",
                        "trade_identity": "SYSTEM",
                        "field_name": "analytics_authority",
                        "detail": f"{type(exc).__name__}:{exc}",
                        "timestamp": cycle_ended_at.isoformat(),
                    },
                )
            except Exception as emit_exc:
                print(f"[ANALYTICS][DEGRADED][AUDIT_FAILED] reason={emit_exc}")
            return None

    def run_autonomous_certification(
        self,
        *,
        now: datetime | None = None,
        emit_audit_event: bool = True,
    ):
        authority = getattr(self, "autonomous_certification_authority", None)
        if authority is None:
            authority = AutonomousLiveCertificationAuthority(event_collector=self.event_collector)
            self.autonomous_certification_authority = authority
        certification_time = now or datetime.now(timezone.utc)
        return authority.run_autonomous_certification(
            run_mode=self.run_mode.value,
            now=certification_time,
            event_collector=self.event_collector,
            orchestrator=self,
            execution_engine=self.execution_engine,
            storage_engine=self.storage_engine,
            analytics_authority=self.analytics_authority,
            daily_risk_governor=self.daily_risk_governor,
            autonomous_recovery_authority=self.autonomous_recovery_authority,
            evidence={
                "startup": {
                    "strategy_registry_loaded": self._strategy_registry_available(),
                },
                "recovery": {
                    "recovery_decisions_emitted": self.event_collector.count(
                        "AUTONOMOUS_RECOVERY_DECISION"
                    )
                    > 0,
                },
            },
            emit_audit_event=emit_audit_event,
            read_only=self.run_mode == RunMode.READ_ONLY,
        )

    @staticmethod
    def _strategy_registry_available() -> bool:
        try:
            return build_orchestrator_strategy_registry() is not None
        except Exception:
            return False

    def _apply_p9_strategy_arbitration(
        self,
        intents: List[TradeIntent],
    ) -> tuple[List[TradeIntent], StrategyArbitrationDecision]:
        decision = self.strategy_arbitration_authority.arbitrate(
            intents,
            run_mode=self.run_mode.value,
            now=datetime.now(timezone.utc),
            recovery_complete=self._startup_recovery_complete_for_arbitration(),
            audit_payload={
                "cycle_id": self._ensure_cycle_id(),
                "authority": "P9_STRATEGY_ARBITRATION",
            },
        )
        selected_ids = set(decision.selected_intent_ids)
        selected_intents = [
            intent
            for intent in intents
            if str(getattr(intent, "intent_id", "") or "") in selected_ids
        ]
        return selected_intents, decision

    @staticmethod
    def _mock_scanner_mode_enabled() -> bool:
        return str(get_config("SCANNER_DATA_SOURCE") or "").strip().upper() == "MOCK"

    @staticmethod
    def _session_execution_allowed(session_label: str) -> bool:
        token = (
            str(session_label or "")
            .strip()
            .upper()
            .replace("-", "_")
            .replace(" ", "_")
            .replace("/", "_")
        )
        if token in {
            "",
            "NONE",
            "UNKNOWN",
            "NA",
            "N_A",
            "CLOSED",
            "MARKET_CLOSED",
            "WEEKEND",
            "HOLIDAY",
            "OVN",
            "OVERNIGHT",
            "AH",
            "AFTER",
            "AFTER_HOURS",
        }:
            return False
        if token in {
            "PRE",
            "PREMARKET",
            "RTH_OPEN",
            "OPENING_0_30",
            "RTH_MID",
            "REGULAR",
            "RTH_LATE",
            "POWER_HOUR",
        }:
            return True
        normalized = normalize_session_label(token)
        if normalized in {"AH", "OVN", "WEEKEND"}:
            return False
        return normalized in {"PRE", "RTH_OPEN", "RTH_MID", "RTH_LATE"}

    def _ross_focus_authority_required(self, strategy_key: str | None = None) -> bool:
        selected_key = str(strategy_key or self.selected_strategy_key or "").strip().lower()
        return selected_key == "ross_momentum" and self.run_mode in {
            RunMode.READ_ONLY,
            RunMode.PAPER,
            RunMode.LIVE,
        }

    def _runtime_news_maintenance(self):
        # Ownership is pinned for this runtime. Never fall back to a competing
        # synchronous acquirer after workers have started (including after stop).
        owner = getattr(self, "_news_maintenance", None)
        if owner is not None:
            return owner
        if not bool(get_config("NEWS_ENABLED")) or not bool(get_config("NEWS_MAINTENANCE_ENABLED")):
            return None
        from src.news.maintenance import NewsMaintenance
        owner = NewsMaintenance(stop_requested=lambda: (
            self.stop_controller.is_stop_requested() or not bool(get_config("NEWS_ENABLED"))
        ))
        self._news_maintenance = owner
        return owner

    def _strategy_cadence(self, strategy_key: str) -> StrategyCadenceState:
        if strategy_key not in self._strategy_cadence_state:
            self._strategy_cadence_state[strategy_key] = StrategyCadenceState()
        return self._strategy_cadence_state[strategy_key]

    @staticmethod
    def _is_stale(cache: StrategyCadenceCache, now: datetime, refresh_seconds: int) -> bool:
        if cache.timestamp_utc is None:
            return True
        return (now - cache.timestamp_utc).total_seconds() >= max(1, refresh_seconds)

    @staticmethod
    def _pattern_reason_line(symbol: str, emitted_intent: bool, risk_blocked: bool = False) -> str:
        if emitted_intent:
            return f"[FOCUS][REASON] {symbol} intent_emitted"
        if risk_blocked:
            return f"[FOCUS][REASON] {symbol} pattern_detected_but_risk_blocked"
        return f"[FOCUS][REASON] {symbol} no_pattern"

    def _run_position_management_tick(self, now: datetime) -> None:
        tick_seconds = int(get_config("POSITION_MANAGEMENT_TICK_SECONDS"))
        if tick_seconds <= 0:
            return
        if self._last_position_management_tick_utc is not None:
            elapsed = (now - self._last_position_management_tick_utc).total_seconds()
            if elapsed < tick_seconds:
                return
        open_positions = self.trade_registry.snapshot()
        self._detect_unprotected_positions(open_positions, stage="runtime")
        for trade in open_positions:
            self._trace_event(
                "POSITION_MANAGE",
                {
                    "symbol": trade.symbol,
                    "strategy": trade.strategy_name,
                    "state": getattr(trade.state, "value", str(trade.state)),
                },
                summary=f"symbol={trade.symbol}",
            )
            print(f"[POSITION_MANAGE] symbol={trade.symbol} state={getattr(trade.state, 'value', trade.state)}")
        self._last_position_management_tick_utc = now

    @staticmethod
    def _is_near_whole_or_half_dollar(price: float) -> bool:
        cents = float(price) % 1
        return abs(cents - 0.0) < 0.02 or abs(cents - 0.5) < 0.02

    def _get_trade_management_recent_candles(self, symbol: str, lookback: int, *, timeframe: str = "1m") -> tuple[list, str]:
        client = self.connection_manager.optional_client
        if client is None:
            print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason=missing_market_data_client")
            return [], "none"
        try:
            bars = client.intraday_bars_from_history(
                symbol,
                timeframe=timeframe,
                lookback_bars=max(int(lookback), 2),
                use_rth=False,
            )
        except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
            raise
        except Exception as exc:
            print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason={exc}")
            return [], "none"
        from src.ibkr.market_data_client import historical_result
        history = historical_result(bars)
        if not history.completed:
            print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason=history_{history.status}")
            return [], "none"
        intraday_bars = list(history)
        if not intraday_bars:
            print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason=empty_intraday_history")
            return [], "none"
        print(
            "[DATA][INTRADAY_CANDLE_SOURCE] "
            f"symbol={symbol} source=market_data_client.intraday_bars_from_history timeframe={timeframe} count={len(intraday_bars)}"
        )
        return intraday_bars, "market_data_client.intraday_bars_from_history"

    def _build_trade_management_market_state(self, *, symbols: set[str] | None = None,
                                             observed_at_utc: datetime | None = None) -> dict[str, dict]:
        market_state: dict[str, dict] = {}
        positions = self.trade_management_engine.snapshot_positions()
        for symbol in sorted(positions.keys()):
            if symbols is not None and symbol not in symbols:
                continue
            recent_candles, intraday_source = self._get_trade_management_recent_candles(symbol, lookback=10)
            if observed_at_utc is not None:
                from src.strategies.common.candles.candle_types import Candle
                from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
                from src.strategies.ross_momentum.patterns.pattern_inputs import normalize_timestamp_utc
                from src.strategies.ross_momentum.policy.pattern_input_policy import PatternInputPolicy
                try:
                    normalized = []
                    for bar in recent_candles:
                        values = [getattr(bar, key, None) for key in ("open", "high", "low", "close", "volume")]
                        if any(isinstance(value, bool) for value in values):
                            raise ValueError("invalid_candle_data")
                        stamp = getattr(bar, "timestamp", None)
                        if stamp is None:
                            stamp = getattr(bar, "date", None)
                        normalized.append(Candle(*[float(value) for value in values],
                            timestamp=normalize_timestamp_utc(stamp, symbol=symbol, timeframe="1m")))
                    reason = abcd_candle_rejection(normalized, observed_at_utc=observed_at_utc, require_clock=True)
                    if reason:
                        raise ValueError(reason)
                    # Management already uses the latest historical close as
                    # current price, including a forming bar; do not invent a
                    # close-confirmation rule for the approved 2R milestone.
                    recent_candles = normalized
                    freshness = PatternInputPolicy.from_policy_v2().candle_freshness_seconds["1m"]
                    if not recent_candles or any((observed_at_utc - bar.timestamp).total_seconds() > freshness
                                                for bar in recent_candles[-2:]):
                        raise ValueError("stale_management_candles")
                except (ValueError, TypeError, AttributeError, OverflowError):
                    print(f"[TRADE_MANAGEMENT][BLOCK] symbol={symbol} reason=INVALID_MARKET_EVIDENCE")
                    continue
            if len(recent_candles) < 2:
                print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason=insufficient_candles count={len(recent_candles)}")
                print(f"[ROSS][EXIT_INTELLIGENCE][SKIP] symbol={symbol} reason=MISSING_INTRADAY_CANDLES")
                continue

            latest_candle = recent_candles[-1]
            previous_candle = recent_candles[-2]

            try:
                open_price = float(getattr(latest_candle, "open"))
                high_price = float(getattr(latest_candle, "high"))
                low_price = float(getattr(latest_candle, "low"))
                close_price = float(getattr(latest_candle, "close"))
                current_volume = float(getattr(latest_candle, "volume"))
                previous_close = float(getattr(previous_candle, "close"))
            except (TypeError, ValueError, AttributeError) as exc:
                print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason=invalid_candle_fields error={exc}")
                print(f"[ROSS][EXIT_INTELLIGENCE][SKIP] symbol={symbol} reason=MISSING_INTRADAY_CANDLES")
                continue

            journal = getattr(self, "_ross_journal", None)
            if journal is not None:
                journal.record("MANAGEMENT_BAR", symbol=symbol, timeframe="1m",
                               bar_time=getattr(latest_candle, "timestamp", None),
                               open=open_price, high=high_price, low=low_price, close=close_price,
                               volume=current_volume, previous_close=previous_close)
            candle_range = high_price - low_price
            if candle_range <= 0:
                print(f"[DATA][MISSING_INTRADAY_CANDLES] symbol={symbol} reason=invalid_range range={candle_range}")
                print(f"[ROSS][EXIT_INTELLIGENCE][SKIP] symbol={symbol} reason=MISSING_INTRADAY_CANDLES")
                continue

            body = abs(close_price - open_price)
            upper_wick = high_price - max(open_price, close_price)
            lower_wick = min(open_price, close_price) - low_price
            continuation = close_price > previous_close
            is_green = close_price > open_price
            near_key_level = self._is_near_whole_or_half_dollar(close_price)
            position = positions.get(symbol)
            entry_price = float(getattr(position, "entry_price", close_price) or close_price)

            volume_sample = [float(getattr(bar, "volume", 0.0) or 0.0) for bar in recent_candles[-5:]]
            rolling_avg_volume = (
                sum(volume_sample) / len(volume_sample)
                if volume_sample
                else None
            )
            recent_green_volume = [
                float(getattr(bar, "volume", 0.0) or 0.0)
                for bar in recent_candles[-5:]
                if float(getattr(bar, "close", 0.0) or 0.0) > float(getattr(bar, "open", 0.0) or 0.0)
            ]
            recent_red_volume = [
                float(getattr(bar, "volume", 0.0) or 0.0)
                for bar in recent_candles[-5:]
                if float(getattr(bar, "close", 0.0) or 0.0) < float(getattr(bar, "open", 0.0) or 0.0)
            ]

            green_volume = current_volume if is_green else 0.0
            red_volume = current_volume if not is_green else 0.0
            if rolling_avg_volume is not None and rolling_avg_volume > 0:
                green_volume_ratio = green_volume / rolling_avg_volume
                red_volume_ratio = red_volume / rolling_avg_volume
            else:
                green_volume_ratio = 0.0
                red_volume_ratio = 0.0

            low_window = [
                float(getattr(bar, "low", 0.0) or 0.0)
                for bar in recent_candles[-3:]
            ]
            pullback_low = min(low_window) if low_window else low_price
            print(
                "[ROSS][EXIT_INPUT_PROXY] "
                f"symbol={symbol} pullback_low={pullback_low:.6f} method=recent_3bar_low"
            )
            recent_lows = [float(getattr(bar, "low", 0.0) or 0.0) for bar in recent_candles[-4:]]
            higher_lows = [
                curr_low
                for prev_low, curr_low in zip(recent_lows[:-1], recent_lows[1:])
                if curr_low > prev_low
            ]
            last_higher_low = higher_lows[-1] if higher_lows else low_price
            min_progress_threshold = max(entry_price * 0.001, 0.01)
            recent_close_max = max(float(getattr(bar, "close", close_price) or close_price) for bar in recent_candles[-3:])
            no_progress = bool(close_price <= entry_price or recent_close_max <= (entry_price + min_progress_threshold))

            market_state[symbol] = {
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "close": close_price,
                "current_price": close_price,
                "current_volume": current_volume,
                "rolling_avg_volume": rolling_avg_volume,
                "body": body,
                "candle_range": candle_range,
                "upper_wick": upper_wick,
                "lower_wick": lower_wick,
                "continuation": continuation,
                "no_continuation": not continuation,
                "green_volume": green_volume,
                "red_volume": red_volume,
                "green_volume_ratio": green_volume_ratio,
                "red_volume_ratio": red_volume_ratio,
                "recent_green_volume": recent_green_volume,
                "recent_red_volume": recent_red_volume,
                "structure_intact": True,
                "near_resistance": near_key_level,
                "key_level_hit": near_key_level,
                "last_higher_low": last_higher_low,
                "pullback_low": pullback_low,
                "no_progress": no_progress,
            }
            print(
                "[DATA][MARKET_STATE_READY] "
                f"symbol={symbol} timeframe=1m source={intraday_source} close={close_price:.6f} "
                f"range={candle_range:.6f} upper_wick={upper_wick:.6f} volume={current_volume:.2f}"
            )
        return market_state

    def _apply_execution_results_to_trade_management(self, execution_output: list[ExecutionResult]) -> None:
        for result in execution_output:
            context = getattr(result, "relationship_context", None) or {}
            if context.get("coordination_preflight_blocked") is True:
                # This is a local no-write decision about an already working
                # protective identity, never a broker status for that order.
                reason = getattr(result, "rejection_reason", None)
                status = getattr(result, "status", None)
                relationship_id = context.get("relationship_id")
                action_id = context.get("management_action_id")
                exact_no_write = (
                    getattr(result, "attempted", None) is False
                    and type(status) is str and status == "BLOCKED"
                    and getattr(result, "client_order_id", None) is None
                    and getattr(result, "ibkr_order_id", None) is None
                    and type(getattr(result, "filled_quantity", None)) is int
                    and getattr(result, "filled_quantity", None) == 0
                    and type(getattr(result, "direction", None)) is str
                    and getattr(result, "direction", None) == "SELL"
                    and type(getattr(result, "quantity", None)) is int
                    and getattr(result, "quantity", None) == 1
                    and type(getattr(result, "requested_quantity", None)) is int
                    and getattr(result, "requested_quantity", None) == 1
                    and type(getattr(result, "remaining_quantity", None)) is int
                    and getattr(result, "remaining_quantity", None) == 1
                    and type(getattr(result, "fill_status", None)) is str
                    and getattr(result, "fill_status", None) == "NONE"
                    and type(context.get("action")) is str
                    and context.get("action") == "REDUCE"
                    and type(relationship_id) is str and bool(relationship_id.strip())
                    and type(action_id) is str and bool(action_id.strip())
                    and type(reason) is str
                    and reason in {"RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID",
                        "RELATIONSHIP_ONE_SHARE_2R_COORDINATION_BLOCKED"}
                    and type(getattr(result, "rationale", None)) is str
                    and getattr(result, "rationale", None) == reason
                )
                if not exact_no_write:
                    raise RuntimeError("RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID")
                continue
            native_processor = getattr(getattr(self, "execution_engine", None), "process_native_result", None)
            if callable(native_processor) and native_processor(result,
                    result_processor=lambda value: self._apply_execution_results_to_trade_management([value])):
                continue
            if context:
                order_id = str(getattr(result, "client_order_id", "") or "")
                plan = self.trade_management_engine._relationship_plans.get(context.get("relationship_id"))
                if plan is not None and order_id in plan.orders:
                    status = str(getattr(result, "status", "") or "").upper()
                    self.trade_management_engine.on_relationship_order_update(
                        relationship_id=plan.relationship_id, order_id=order_id,
                        cumulative_quantity=getattr(result, "filled_quantity", None),
                        # The entry reference cannot substantiate a relationship fill.
                        average_price=getattr(result, "average_fill_price", None),
                        terminal=(bool(context.get("deterministic_attempt_terminal"))
                            or status in {"FILLED", "CANCELLED", "CANCELED", "REJECTED", "INACTIVE"}
                            or (status in {"SIMULATED", "NOT_FILLED"} and not bool(getattr(result, "retry_scheduled", False)))), status=status)
                continue
            filled_qty = int(getattr(result, "filled_quantity", 0) or 0)
            if filled_qty <= 0:
                continue
            symbol = str(getattr(result, "symbol", "") or "").upper()
            if not symbol:
                continue
            entry_price = float(
                getattr(result, "average_fill_price", None)
                or getattr(result, "entry_price", None)
                or getattr(result, "raw_price", None)
                or 0.0
            )
            if entry_price <= 0:
                continue
            exec_id = str(
                getattr(result, "execution_id", None)
                or f"{symbol}:{getattr(result, 'ibkr_order_id', 'na')}:{filled_qty}:{entry_price}"
            )
            direction = str(getattr(result, "direction", "") or "").upper()
            signed_shares = -filled_qty if direction in {"SELL", "SHORT"} else filled_qty
            self.trade_management_engine.on_exec_details(
                symbol=symbol,
                shares=signed_shares,
                price=entry_price,
                exec_id=exec_id,
                strategy_name=getattr(result, "strategy_name", None),
                setup_family=getattr(result, "setup_family_id", None),
                stop_loss_price=getattr(result, "stop_loss_price", None),
                take_profit_price=getattr(result, "take_profit_price", None),
                reference_order_id=getattr(result, "client_order_id", None),
                target_model=getattr(result, "target_model", None),
                apply_partial_management=not bool(getattr(getattr(self, "execution_engine", None), "_native_orders", {}).get(
                    str(getattr(result, "client_order_id", "") or ""), {}).get("protection_parent_order_id")),
            )

    def _expire_selected_failure_enrollment(self, observed_at, session_plan):
        """Observe phase/date transitions even when discretionary exits are gated."""
        from datetime import datetime as DateTimeType
        from src.utils.time_utils import to_ny_time
        engine = self.execution_engine
        from src.strategies.ross_momentum.strategy_policy import selected_completed_failure_profile, selected_relationship_unit_profit_profile
        for order_id, order in engine._selected_order_records().items():
            request = order.get("request", {})
            if not (selected_completed_failure_profile(request) or selected_relationship_unit_profit_profile(request)) or order.get("pmh_management_expired"):
                continue
            expired = bool(request.get("management_session_plan")
                and request["management_session_plan"] != session_plan)
            try:
                origin = DateTimeType.fromisoformat(request["setup_metadata"]["execution_stream"]["observed_at_utc"])
                expired = expired or (origin.tzinfo is not None
                    and to_ny_time(origin).date() != to_ny_time(observed_at).date())
            except (KeyError, TypeError, ValueError):
                pass  # Missing source facts remain HOLD, never enrollment authority.
            if expired:
                order["pmh_management_expired"] = True
                engine._save_selected_orders(order_id)

    def inspect_stop_revision_prerequisite(self, order_id, *, micro_tighten=False, bull_tighten=False):
        """Explicit internal inspection, NOT an enrolled automatic repricing policy.

        Generic inspection selects no strategy price. The separately enrolled
        synthetic standalone Bull/Micro adopters reuse these immutable guards; no
        operational BE/trailing/add/resumption permission is granted.
        """
        if micro_tighten and bull_tighten:
            return None
        tightening = micro_tighten or bull_tighten
        from copy import deepcopy
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        engine = self.execution_engine
        order = engine._selected_order_records().get(order_id)
        if order is None:
            return None
        request = order["request"]
        life = engine.post_fill_lifecycle.get_trade(order_id)
        if tightening:
            from src.strategies.ross_momentum.strategy_policy import standalone_cost_tightening_basis
            if life is None or not standalone_cost_tightening_basis(order,life.avg_fill_price):
                return None
        def evaluate(owner, candles, as_of, plan):
            if micro_tighten:
                return self.trade_management_engine.evaluate_selected_micro_cost_tightening(owner,candles,
                    observed_at=as_of,session_plan=plan,entry_fill_price=life.avg_fill_price)
            if bull_tighten:
                return self.trade_management_engine.evaluate_selected_bull_cost_tightening(owner,candles,
                    observed_at=as_of,session_plan=plan,entry_fill_price=life.avg_fill_price)
            return self.trade_management_engine.inspect_stop_revision_prerequisite(owner,candles,observed_at=as_of,session_plan=plan)
        evaluate_risk = (self.risk_engine.evaluate_micro_cost_tightening if micro_tighten
            else self.risk_engine.evaluate_bull_cost_tightening if bull_tighten
            else self.risk_engine.evaluate_stop_revision_prerequisite)
        if self.run_mode != RunMode.PAPER or self._stop_requested_at_boundary("STOP_REVISION_PREREQUISITE"):
            return None
        timeframe = request.get("setup_metadata", {}).get("execution_stream", {}).get("execution_trigger_timeframe")
        if timeframe not in {"10s", "1m"}:
            return None
        bars, _ = self._get_trade_management_recent_candles(order["symbol"],10,timeframe=timeframe)
        values, quality_by_symbol = self.market_data_snapshot_manager.batch_snapshots([order["symbol"]])
        quote = MarketDataSnapshotManager.clean_snapshot(values, quality_by_symbol, order["symbol"])
        if quote is None:
            return None
        now = datetime.now(timezone.utc)
        plan = normalize_session_label(market_session_phase(now))
        self._expire_selected_failure_enrollment(now,plan)
        proposal = evaluate(order,bars,now,plan)
        if not proposal:
            return None
        life = engine.post_fill_lifecycle.get_trade(order_id)
        snapshot = self._latest_position_truth_snapshot
        position = self.trade_management_engine.snapshot_positions().get(order["symbol"])
        registered = self.trade_registry.get_trade(order["symbol"],request.get("trader_type"))
        decision = evaluate_risk(order_id=order_id,order=order,
            position=position,registered=registered,life=life,snapshot=snapshot,observed_at=now,**({"quote":quote} if tightening else {}))
        if not decision.allowed or decision.execution_blocked:
            return None
        frozen_order,frozen_bars,frozen_proposal = deepcopy(order),deepcopy(bars),deepcopy(proposal)
        frozen_truth = deepcopy(snapshot)
        truth_as_of, authorized_at = snapshot.as_of, now
        def guard(as_of):
            current_plan = normalize_session_label(market_session_phase(as_of))
            self._expire_selected_failure_enrollment(as_of,current_plan)
            if (engine.post_fill_lifecycle.get_trade(order_id) is not life
                    or as_of < authorized_at or self._latest_position_truth_snapshot is not snapshot or snapshot != frozen_truth
                    or self._stop_requested_at_boundary("STOP_REVISION_FINAL_WRITE") or order.get("pmh_management_expired")
                    or not 0 <= (as_of-truth_as_of).total_seconds() <= get_ibkr_snapshot_max_age_seconds()):
                return False
            current = evaluate(frozen_order,frozen_bars,as_of,current_plan)
            check = evaluate_risk(order_id=order_id,order=frozen_order,
                position=self.trade_management_engine.snapshot_positions().get(order["symbol"]),
                registered=self.trade_registry.get_trade(order["symbol"],request.get("trader_type")),
                life=life,snapshot=frozen_truth,observed_at=as_of,**({"quote":quote} if tightening else {}))
            return current == frozen_proposal and check.allowed and not check.execution_blocked
        return proposal,quote,decision,guard

    def _run_selected_cost_tightening(self):
        """Default-off synthetic standalone adopter; existing failure pass runs first."""
        from copy import deepcopy
        from src.strategies.ross_momentum.strategy_policy import selected_cost_tightening_profile, STANDALONE_BULL_COST_TIGHTENING_PROFILE
        if self._stop_requested_at_boundary("SELECTED_COST_TIGHTENING"):
            return False
        engine = self.execution_engine
        for order_id, order in list(engine._selected_order_records().items()):
            if (order.get("side") not in {"LONG","BUY"} or order.get("stop_price_revision")
                    or not selected_cost_tightening_profile(order.get("request",{}))):
                continue
            bull = selected_cost_tightening_profile(order["request"]) == STANDALONE_BULL_COST_TIGHTENING_PROFILE
            inspected = self.inspect_stop_revision_prerequisite(order_id,micro_tighten=not bull,bull_tighten=bull)
            if inspected is None:
                continue
            proposal, quote, decision, guard = inspected
            client = engine._native_callback_client()
            # Actual complete native inventory supplies the retained contract/route;
            # price_rule_snapshot reuses ONLY the real completed qualification owner.
            rows = client.openOrders(require_complete=True)
            life = engine.post_fill_lifecycle.get_trade(order_id)
            identities = {str(leg.broker_order_id) for leg in life.stop_legs if leg.quantity>leg.filled_quantity}
            remaining = [row for row in rows if str(row.orderId) in identities]
            if len(remaining) != len(identities) or not remaining:
                continue
            contract = deepcopy(remaining[0].contract)
            if (contract.conId != order.get("security_id") or contract.symbol != order["symbol"]
                    or any(client._price_contract_key(row.contract) != client._price_contract_key(contract)
                        or row.contract.exchange != contract.exchange for row in remaining)):
                continue
            rule = client.price_rule_snapshot(contract,route=contract.exchange)
            engine.request_stop_revision_prerequisite(order_id,proposal=proposal,
                proposed_price=proposal["entry_fill_price"],price_rule=rule,contract=contract,
                route=contract.exchange,quote=quote,decision=decision,authorization_guard=guard)
        return True

    def _run_selected_failure_management(self, observed_at, session_plan):
        """Explicit selected-family failure policies; no generic exit defaults."""
        from src.strategies.ross_momentum.strategy_policy import selected_completed_failure_profile, selected_relationship_unit_profit_profile
        if self._stop_requested_at_boundary("SELECTED_FAILURE_MANAGEMENT"):
            return False
        engine = self.execution_engine
        snapshot = self._latest_position_truth_snapshot
        for order_id, order in list(engine._selected_order_records().items()):
            if (order.get("side") not in {"LONG", "BUY"} or not order.get("terminal")
                    or not (order.get("protection_confirmed") or order.get("unit_close_coverage_confirmed")) or order.get("quarantine")
                    or order.get("cached_update_in_progress") or order.get("pmh_failure_exit")):
                continue
            request = order.get("request", {})
            if not (selected_completed_failure_profile(request) or selected_relationship_unit_profit_profile(request)) or order.get("pmh_management_expired"):
                continue
            from src.strategies.ross_momentum.strategy_policy import selected_unit_management_profile
            units = bool(selected_unit_management_profile(request))
            if request.get("selected_stop_units") and not units:
                continue
            stream = (request.get("setup_metadata") or {}).get("execution_stream") or {}
            timeframe = stream.get("execution_trigger_timeframe")
            if timeframe not in {"10s", "1m"}:
                continue
            bars, _ = self._get_trade_management_recent_candles(order["symbol"], 10, timeframe=timeframe)
            failure = self.trade_management_engine.evaluate_selected_completed_failure(
                order, bars, observed_at=observed_at, session_plan=session_plan)
            life = engine.post_fill_lifecycle.get_trade(order_id)
            profit = False
            micro_cost = False
            quote = None
            evaluation_at = observed_at
            from src.strategies.ross_momentum.strategy_policy import selected_micro_cost_failure_profile
            cost_enrolled = bool(units and selected_micro_cost_failure_profile(request) and order.get("unit_profit_exit"))
            if (not failure and self.run_mode == RunMode.PAPER and life
                    and (cost_enrolled or (not request.get("selected_stop_units") and life.filled_qty == 1)
                        or (units and life.filled_qty > 1 and not order.get("unit_profit_exit")))):
                evaluator = (self.trade_management_engine.evaluate_selected_micro_cost_failure if cost_enrolled
                    else self.trade_management_engine.evaluate_selected_completed_profit)
                failure = evaluator(order, bars, observed_at=observed_at,
                    session_plan=session_plan, entry_fill_price=life.avg_fill_price)
                if failure:
                    from src.strategies.ross_momentum.strategy_policy import (standalone_profit_quote_evidence,
                        standalone_micro_cost_quote_evidence)
                    try:
                        values, quality_by_symbol = self.market_data_snapshot_manager.batch_snapshots([order["symbol"]])
                        quote = MarketDataSnapshotManager.clean_snapshot(values, quality_by_symbol, order["symbol"])
                    except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
                        raise
                    except Exception:
                        quote = None  # Missing external quote facts HOLD; never an exit default.
                    # Acquisition can finish after cycle start. Recheck the
                    # original bar/truth ages at the actual decision clock;
                    # never renew their timestamps or reject a current quote
                    # merely because it arrived during this cycle.
                    evaluation_at = datetime.now(timezone.utc)
                    forced = str(os.getenv("FORCE_SESSION") or "").strip().upper()
                    current_plan = normalize_session_label(forced or market_session_phase(evaluation_at)) or forced
                    self._expire_selected_failure_enrollment(evaluation_at, current_plan)
                    failure = (evaluator(order, bars, observed_at=evaluation_at,
                        session_plan=current_plan, entry_fill_price=life.avg_fill_price)
                        if evaluation_at >= observed_at else None)
                    if cost_enrolled and self.trade_management_engine.evaluate_selected_completed_failure(
                            order, bars, observed_at=evaluation_at, session_plan=current_plan):
                        failure = None  # Ordinary family failure retains priority.
                    evidence = ((standalone_micro_cost_quote_evidence(quote, symbol=order["symbol"],
                        entry_price=failure["entry_fill_price"], observed_at=evaluation_at) if cost_enrolled else
                        standalone_profit_quote_evidence(quote, symbol=order["symbol"],
                            milestone=failure["milestone"], observed_at=evaluation_at)) if failure else None)
                    if evidence:
                        failure["profit_quote"] = evidence
                        profit, micro_cost = not cost_enrolled, cost_enrolled
                    else:
                        failure = None
            if failure:
                life = engine.post_fill_lifecycle.get_trade(order_id)
                registered = self.trade_registry.get_trade(order["symbol"], request.get("trader_type") or "UNKNOWN")
                position = self.trade_management_engine.snapshot_positions().get(order["symbol"])
                decision = self.risk_engine.evaluate_selected_failure_exit(order_id=order_id, order=order,
                    position=position, registered=registered, life=life, snapshot=snapshot, observed_at=evaluation_at,
                    profit=profit, quote=quote, micro_cost=micro_cost)
                self._trace_event("SELECTED_PROFIT_EXIT_RISK" if profit else "SELECTED_FAILURE_EXIT_RISK", {"decision_id": decision.decision_id,
                    "order_id": order_id, "allowed": decision.allowed, "quantity": decision.max_position_size,
                    "reason": decision.rationale})
                if decision.allowed and not decision.execution_blocked:
                    if self._stop_requested_at_boundary("SELECTED_FAILURE_MANAGEMENT_EXECUTION"):
                        return False
                    from copy import deepcopy
                    frozen_order, frozen_bars = deepcopy(order), deepcopy(bars)
                    frozen_rule, frozen_quote = deepcopy(failure), deepcopy(quote)
                    def authorization_guard(now, owner=order, retained_order=frozen_order,
                            retained_bars=frozen_bars, retained_rule=frozen_rule, retained_quote=frozen_quote,
                            truth_as_of=snapshot.as_of, authorized_at=evaluation_at, profit=profit, micro_cost=micro_cost):
                        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
                        forced = str(os.getenv("FORCE_SESSION") or "").strip().upper()
                        plan = normalize_session_label(forced or market_session_phase(now)) or forced
                        self._expire_selected_failure_enrollment(now, plan)
                        if (owner.get("pmh_management_expired") or now < authorized_at
                                or not 0 <= (now-truth_as_of).total_seconds() <= get_ibkr_snapshot_max_age_seconds()):
                            return False
                        if micro_cost and self.trade_management_engine.evaluate_selected_completed_failure(
                                retained_order, retained_bars, observed_at=now, session_plan=plan):
                            return False
                        current = (self.trade_management_engine.evaluate_selected_micro_cost_failure(
                            retained_order, retained_bars, observed_at=now, session_plan=plan,
                            entry_fill_price=retained_rule["entry_fill_price"]) if micro_cost else
                            self.trade_management_engine.evaluate_selected_completed_profit(
                            retained_order, retained_bars, observed_at=now, session_plan=plan,
                            entry_fill_price=retained_rule["entry_fill_price"]) if profit else
                            self.trade_management_engine.evaluate_selected_completed_failure(
                                retained_order, retained_bars, observed_at=now, session_plan=plan))
                        if not current:
                            return False
                        if micro_cost:
                            current["profit_quote"] = standalone_micro_cost_quote_evidence(retained_quote,
                                symbol=retained_order["symbol"], entry_price=current["entry_fill_price"], observed_at=now)
                        if profit:
                            current["profit_quote"] = standalone_profit_quote_evidence(retained_quote,
                                symbol=retained_order["symbol"], milestone=current["milestone"], observed_at=now)
                        return current == retained_rule  # No newer bar/quote or timestamp renewal.
                    engine.request_selected_failure_exit(order_id, failure, decision=decision,
                        authorization_guard=authorization_guard)
        return True

    _expire_pmh_failure_enrollment = _expire_selected_failure_enrollment
    _run_pmh_failure_management = _run_selected_failure_management

    def _run_trade_management_engine(
        self, execution_output: list[ExecutionResult], *, updates_processed: bool = False,
        bull_micro_only: bool = False, observed_at_utc: datetime | None = None,
    ) -> list[object]:
        if not updates_processed:
            self._apply_execution_results_to_trade_management(execution_output)
            self._apply_execution_results_to_trade_management(self.execution_engine.collect_relationship_updates())
        symbols = None
        if bull_micro_only:
            from src.strategies.ross_momentum.strategy_policy import BULL_FLAG_MICRO_MANAGEMENT_PROFILE
            symbols = set()
            for symbol, position in self.trade_management_engine.snapshot_positions().items():
                plan = self.trade_management_engine._relationship_plans.get(position.relationship_id)
                from src.strategies.ross_momentum.strategy_policy import native_multi_relationship_initial
                if (self.run_mode == RunMode.PAPER and self.execution_engine._provider.is_live()
                        and native_multi_relationship_initial(plan)):
                    continue  # Initial protection only; no native multi-share coordination grant.
                if (position.target_model != BULL_FLAG_MICRO_MANAGEMENT_PROFILE or plan is None
                        or not plan.reconciled or plan.paused or plan.pending_stop_resize or plan.pending_stop_cancel
                        or any(order.get("cached_update_in_progress") for order in plan.orders.values())):
                    continue
                protection_id = plan.protection_trade_id or plan.initial_order_id
                protection = self.execution_engine.post_fill_lifecycle.get_trade(protection_id)
                if (protection is None or protection.filled_qty != position.quantity or protection.stop is None
                        or protection.stop.quantity != position.quantity
                        or not self.execution_engine.post_fill_lifecycle._is_open_trade_state(protection.state)
                        or not self.execution_engine.post_fill_lifecycle._has_active_stop_for_trailing(protection)
                        or not self.execution_engine.relationship_protection_confirmed(plan)
                        or not self.execution_engine.post_fill_lifecycle.assess_trade_stop_protection(protection_id)["protected"]):
                    continue
                symbols.add(symbol)
        market_state = (self._build_trade_management_market_state(symbols=symbols, observed_at_utc=observed_at_utc)
                        if bull_micro_only else self._build_trade_management_market_state())
        intents = self.trade_management_engine.evaluate_cycle(market_state)
        for intent in intents:
            print(
                "[TRADE_MANAGEMENT][INTENT] "
                f"action={getattr(intent, 'action', 'UNKNOWN')} symbol={getattr(intent, 'symbol', 'UNKNOWN')} "
                f"qty={getattr(intent, 'quantity', 0)} reason={getattr(intent, 'reason', 'UNKNOWN')}"
            )
            journal = getattr(self, "_ross_journal", None)
            if journal is not None:
                journal.record("MANAGEMENT_INTENT", cycle=self._ensure_cycle_id(),
                               symbol=getattr(intent, "symbol", None), action=getattr(intent, "action", None),
                               quantity=getattr(intent, "quantity", None), reason=getattr(intent, "reason", None))
            self.event_collector.emit(
                event_type="TRADE_MANAGEMENT_INTENT",
                source="TradeManagementEngine",
                payload={
                    "action": getattr(intent, "action", "UNKNOWN"),
                    "symbol": getattr(intent, "symbol", "UNKNOWN"),
                    "quantity": int(getattr(intent, "quantity", 0) or 0),
                    "reason": getattr(intent, "reason", "UNKNOWN"),
                },
            )
        return intents

    def _detect_unprotected_positions(self, open_positions: list[ActiveTrade], *, stage: str) -> None:
        for trade in open_positions:
            if getattr(trade, "stop_loss_price", None) is not None:
                continue
            print(
                "[CRITICAL][UNPROTECTED_POSITION] "
                f"stage={stage} symbol={trade.symbol} trader_type={trade.trader_type} "
                f"strategy={trade.strategy_name} quantity={trade.quantity}"
            )

    def _log_broker_cycle_diagnostics(self, *, provider: str) -> None:
        health = self.connection_manager.healthcheck()
        connection = "ACTIVE" if health.get("connected") else "FAILED"
        market_data_type = str(health.get("market_data_type") or "UNKNOWN").upper()
        host = health.get("host")
        port = health.get("port")
        client_id = health.get("client_id")
        print(f"[BROKER] provider={provider}")
        print(f"[BROKER] connection={connection}")
        print(f"[BROKER] market_data_type={market_data_type}")
        print(f"[BROKER] host={host}")
        print(f"[BROKER] port={port}")
        print(f"[BROKER] client_id={client_id}")

    @staticmethod
    def _apply_position_truth_entry_guard(
        intents: list[TradeIntent],
        verdict: PositionTruthVerdict,
    ) -> list[TradeIntent]:
        if not verdict.block_new_entries:
            return intents
        if intents:
            print("[POSITION][TRUTH][BLOCK] reason=block_new_entries")
            for intent in intents:
                print(
                    f"[TRADE_PATH][EXECUTION] symbol={intent.symbol.upper()} "
                    "verdict=SKIPPED_MODE_OR_SESSION_POLICY reason=POSITION_TRUTH_BLOCK_NEW_ENTRIES"
                )
        return []

    def _collect_and_bind_position_scope(self, *, as_of, broker_connection_ready):
        client = (self.connection_manager.get_ibkr_client(ensure_connected=False)
                  if broker_connection_ready else None)
        broker_positions = collect_broker_position_snapshot(
            client, as_of=as_of,
            config=PositionTruthConfig(
                broker_required=self.run_mode in {RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY},
                run_mode=self.run_mode,
            ),
        )
        self.execution_engine.bind_native_order_scope(
            account=broker_positions.account, client=client, as_of=broker_positions.completed_at,
            scope_identity=broker_positions.scope_identity)
        return broker_positions

    def _resolve_position_truth_cycle(
        self,
        *,
        as_of: datetime,
        broker_connection_ready: bool = True,
    ) -> PositionTruthVerdict:
        print("[POSITION][TRUTH][START]")
        if self.run_mode == RunMode.SIM:
            print(f"[POSITION][TRUTH][SKIP] run_mode={self.run_mode.value}")
            manager = getattr(self, "trade_management_engine", None)
            if manager is not None:
                confirmed = collect_system_position_snapshot(self.trade_registry.snapshot(), as_of=as_of)
                records = self.execution_engine.position_records
                for plan in manager._relationship_plans.values():
                    pending = {}
                    complete = True
                    for order_id, order in plan.orders.items():
                        if order["terminal"]:
                            continue
                        record = records.get(order_id)
                        if record is None or "remaining_qty" not in record:
                            complete = False
                        else:
                            pending[order_id] = int(record["remaining_qty"])
                    manager.reconcile_relationship(plan.relationship_id,
                        confirmed_quantity=confirmed[plan.symbol].quantity if plan.symbol in confirmed else 0,
                        pending_orders=pending, complete=complete)
            self._latest_position_truth_snapshot = empty_position_truth_snapshot(as_of=as_of)
            self._latest_position_truth_verdict = healthy_position_truth_verdict()
            return self._latest_position_truth_verdict

        checkpoint()
        broker_required = self.run_mode in {RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY}
        relationship_manager = getattr(self, "trade_management_engine", None)
        if broker_connection_ready and relationship_manager is not None and relationship_manager._relationship_plans:
            self.execution_engine.refresh_relationship_order_snapshot()
            as_of = max(as_of, datetime.now(timezone.utc))
        broker_positions = self._collect_and_bind_position_scope(
            as_of=as_of, broker_connection_ready=broker_connection_ready)
        system_positions = collect_system_position_snapshot(
            self.trade_registry.snapshot(),
            as_of=as_of,
        )
        release = getattr(self, "_paper_release", None)
        managed_positions = broker_positions
        if release is not None and release.external_inventory is not None:
            managed_positions, baseline_matches = release.external_inventory.partition(broker_positions)
        snapshot, verdict = reconcile_position_truth(
            broker_positions=managed_positions,
            system_positions=system_positions,
            as_of=as_of,
            live_broker_mode=broker_required,
        )
        if managed_positions is not broker_positions:
            # Keep all exposure visible. Only the strategy's owned position
            # projection participates in the managed match and stop sizing.
            if managed_positions.status == "COMPLETE":
                snapshot.broker_positions = broker_positions
                if not baseline_matches or release.external_activity:
                    snapshot.snapshot_status = "MISMATCH"
                    verdict.healthy = False
                    verdict.block_new_entries = True
                    verdict.require_reconciliation = True
                    verdict.critical_mismatch_count += 1
                    verdict.rationale = "PAPER_RELEASE_EXTERNAL_INVENTORY_MISMATCH"
                    release.last_gate = verdict.rationale
        if snapshot.snapshot_status == "UNKNOWN":
            previous = getattr(self, "_latest_position_truth_snapshot", None)
            if previous is not None:
                snapshot.broker_positions = previous.broker_positions
        self._latest_position_truth_snapshot = snapshot
        self._latest_position_truth_verdict = verdict
        manager = getattr(self, "trade_management_engine", None)
        order_time = getattr(self.execution_engine, "_relationship_orders_asof", None)
        if manager is not None:
            # Reuse prior canonical order query, but only within the current position snapshot.
            from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
            coherent = bool(order_time and 0 <= (snapshot.as_of - order_time).total_seconds() <= get_ibkr_snapshot_max_age_seconds())
            manager.reconcile_broker_snapshot(positions=(snapshot.broker_positions if managed_positions is broker_positions
                                                         else managed_positions),
                open_orders=getattr(self.execution_engine, "_relationship_open_orders", []),
                complete=verdict.healthy and coherent, as_of=snapshot.as_of, orders_as_of=order_time)

        print(
            "[POSITION][TRUTH][VERDICT] "
            f"healthy={verdict.healthy} block_new_entries={verdict.block_new_entries} "
            f"block_exits={verdict.block_exits}"
        )
        if verdict.require_reconciliation:
            self._degraded = True
        if verdict.block_exits:
            print("[POSITION][TRUTH][BLOCK] reason=block_exits")
        blocked = verdict.block_new_entries or verdict.block_exits
        print(
            "[POSITION][TRUTH][CYCLE_SUMMARY] "
            f"broker={len(snapshot.broker_positions)} system={len(snapshot.system_positions)} "
            f"matched={len(snapshot.matched_symbols)} mismatches={len(snapshot.mismatches)} "
            f"critical={verdict.critical_mismatch_count} warning={verdict.warning_mismatch_count} "
            f"blocked={blocked}"
        )
        return verdict

    def _resolve_fill_authority_cycle(self) -> dict[str, object]:
        try:
            from src.execution.order_router import runtime_lifecycle_snapshot
        except Exception as exc:
            print(f"[EXECUTION][FILL_AUTHORITY][ERROR] reason=import_failed error={exc}")
            verdict = {"execution_stalled": False, "stalled_symbols": []}
            self._latest_fill_authority_verdict = verdict
            return verdict

        snapshot = runtime_lifecycle_snapshot()
        stalled = bool(
            int(snapshot.get("submitted_no_ack_timeouts", 0) or 0) > 0
            or int(snapshot.get("working_no_fill_timeouts", 0) or 0) > 0
            or int(snapshot.get("partial_fill_stalls", 0) or 0) > 0
        )
        verdict = {
            "execution_stalled": stalled,
            "stalled_symbols": [],
        }
        self._latest_fill_authority_verdict = verdict
        print(f"[EXECUTION][FILL_AUTHORITY][VERDICT] execution_stalled={stalled}")
        return verdict

    def _resolve_lifecycle_authority_cycle(self) -> dict[str, object]:
        try:
            from src.execution.order_router import runtime_lifecycle_snapshot
        except Exception as exc:
            print(f"[LIFECYCLE][AUTHORITY][ERROR] reason=import_failed error={exc}")
            verdict = {
                "critical_exit_anomaly": False,
                "block_exit_progression": False,
                "block_new_entries": False,
            }
            self._latest_lifecycle_authority_verdict = verdict
            return verdict

        snapshot = runtime_lifecycle_snapshot()
        anomalies = set(snapshot.get("anomalies", []) or [])
        open_position_count = int(snapshot.get("open_position_count", 0) or 0)
        working_exit_orders = int(snapshot.get("working_exit_orders", 0) or 0)

        critical_exit_anomaly = (
            "EXIT_STALLED" in anomalies
            and open_position_count <= 0
            and working_exit_orders <= 0
        )
        verdict = {
            "critical_exit_anomaly": critical_exit_anomaly,
            "block_exit_progression": critical_exit_anomaly,
            "block_new_entries": critical_exit_anomaly,
        }
        self._latest_lifecycle_authority_verdict = verdict
        print(
            "[LIFECYCLE][AUTHORITY][VERDICT] "
            f"critical_exit_anomaly={verdict['critical_exit_anomaly']} "
            f"block_exit_progression={verdict['block_exit_progression']} "
            f"block_new_entries={verdict['block_new_entries']}"
        )
        return verdict

    def attach_broker_position_from_recovery(self, *, symbol: str) -> None:
        # Compatibility boundary for retained callers/plans. Position evidence
        # confirms exposure, not permission to adopt pre-existing inventory.
        print(f"[RECOVERY][MANUAL_REQUIRED] symbol={symbol.upper()} reason=OWNERSHIP_NOT_CONFIRMED")

    def _run_manager_pipeline(
        self,
        *,
        cycle_started_at: datetime,
        ny_time: datetime,
        uk_time: datetime,
        session_phase: str,
        forced_session_label: str | None = None,
        forced_session_source: str | None = None,
    ) -> bool:
        release = getattr(self, "_paper_release", None)
        if release is not None and not self._startup_recovery_allows_strategy_execution():
            release.last_gate = self.execution_engine.startup_recovery_block_reason()
            return False
        self._expire_selected_failure_enrollment(cycle_started_at, str(session_phase))
        self.runtime_mode_manager = RuntimeModeManager.resolve()
        mode_manager = self.runtime_mode_manager
        print(f"[RUNTIME] {mode_manager.describe()}")
        # Initialize the existing session owner before position truth/recovery.
        # Connectivity permits a query, never certifies its completion.
        connectivity_failed = False
        force_mock_provider = self.run_mode == RunMode.SIM
        if force_mock_provider:
            print(
                "[CONNECTIVITY][SKIP] "
                f"run_mode={self.run_mode.value} forcing MOCK scanner provider."
            )
        else:
            if self.run_mode == RunMode.PAPER:
                print("[CONNECTIVITY][PAPER] broker-connected validation path enabled")
            elif self.run_mode == RunMode.LIVE:
                print("[CONNECTIVITY][LIVE] broker-connected production path enabled")
            try:
                checkpoint()
                self.connection_manager.ensure_connected()
                checkpoint()
            except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
                raise
            except Exception as exc:
                connectivity_failed = True
                print("STATE=DEGRADED")
                print(f"[CONNECTIVITY] IBKR connection failed: {exc}")
                self._trace_halt(reason_code="CONNECTIVITY_FAILURE", message=str(exc), stage="CONNECTIVITY")
                if self.run_mode == RunMode.LIVE:
                    print("[CRITICAL] IBKR connection lost in LIVE mode")
                    print("[CRITICAL] trading halted")
                else:
                    fallback_enabled = bool(get_config("IBKR_FALLBACK_ENABLED"))
                    force_mock_provider = fallback_enabled or str(get_config("SCANNER_DATA_SOURCE") or "").upper() == "MOCK"

        if self.run_mode == RunMode.PAPER:
            if self._stop_requested_at_boundary("CACHED_EXECUTION_UPDATES"):
                return False
            try:
                engine = self.execution_engine
                if (getattr(engine, "paper_entry_capital_required", False)
                        and (engine._native_orders or self.trade_management_engine._relationship_plans)):
                    # Refresh the native scope for delayed fills, then reconcile
                    # positions below after callback accounting has run.
                    self._collect_and_bind_position_scope(
                        as_of=datetime.now(timezone.utc), broker_connection_ready=not connectivity_failed)
                # Non-consuming cumulative callback facts belong to the existing
                # execution owner. Apply them before reconciling broker positions
                # against the registry; acknowledgement is not a fill.
                self.execution_engine.collect_relationship_updates(
                    result_processor=lambda result: self._apply_execution_results_to_trade_management([result]))
            except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
                raise
            except Exception:
                self.execution_engine.execution_integrity_flag = True
                self._degraded = True
                # Preserve cached facts/owner ledgers for reconciliation/replay;
                # never admit entries or release uncertainty after a failed pass.
                raise

        position_truth_verdict = self._resolve_position_truth_cycle(
            as_of=cycle_started_at, broker_connection_ready=not connectivity_failed)
        fill_verdict = self._resolve_fill_authority_cycle()
        self._resolve_lifecycle_authority_cycle()
        recovery_plan = build_recovery_plan(
            self._latest_position_truth_snapshot or empty_position_truth_snapshot(as_of=cycle_started_at),
            position_truth_verdict,
            fill_verdict,
        )
        apply_recovery_actions(recovery_plan, self)
        if connectivity_failed and self.run_mode == RunMode.LIVE:
            return False

        if not self._startup_recovery_allows_strategy_execution():
            release = getattr(self, "_paper_release", None)
            if release is not None:
                release.last_gate = self.execution_engine.startup_recovery_block_reason()
            return False
        self._run_position_management_tick(cycle_started_at)
        # Owned reductions are separate from discovery/new-entry eligibility.
        # Cached fills have already been processed and reconciled above.
        if (self.run_mode == RunMode.PAPER and self.execution_enabled and mode_manager.allow_orders
                and self.trade_management_engine.snapshot_positions()
                and not position_truth_verdict.block_exits
                and not self._latest_lifecycle_authority_verdict.get("block_exit_progression", True)):
            if self._stop_requested_at_boundary("BULL_MICRO_MANAGEMENT"):
                return False
            management_intents = self._run_trade_management_engine([], updates_processed=True, bull_micro_only=True,
                observed_at_utc=cycle_started_at)
            for intent in management_intents:
                if self._stop_requested_at_boundary("BULL_MICRO_MANAGEMENT_EXECUTION"):
                    return False
                results = self.execution_engine.execute([intent])
                for result in results:
                    self._apply_execution_results_to_trade_management([result])
                    self._trace_event("MANAGEMENT_EXECUTION_RESULT", {
                        "symbol": result.symbol, "relationship_id": getattr(intent, "relationship_id", None),
                        "management_action_id": getattr(intent, "management_action_id", None),
                        "status": result.status, "attempted": result.attempted,
                        "submitted": self.execution_engine.submission_confirmed(result),
                        "filled_quantity": int(result.filled_quantity or 0),
                    })
        if (self.run_mode == RunMode.PAPER and self.execution_enabled and mode_manager.allow_orders
                and not position_truth_verdict.block_exits
                and not self._latest_lifecycle_authority_verdict.get("block_exit_progression", True)):
            if not self._run_selected_failure_management(cycle_started_at, str(session_phase)):
                return False
            if not self._run_selected_cost_tightening():
                return False
        paper_release = getattr(self, "_paper_release", None)
        if paper_release is not None:
            if paper_release.attempted:
                return True
            try:
                paper_release.check_start(
                    self.connection_manager.get_ibkr_client(ensure_connected=False),
                    self.execution_engine, datetime.now(timezone.utc))
            except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
                raise
            except RuntimeError as exc:
                paper_release.last_gate = str(exc)
                print(f"[PAPER_RELEASE][BLOCK] reason={exc}")
                return True
        if not self._autonomous_recovery_allows_new_entries(cycle_started_at=cycle_started_at):
            return True
        if not self._daily_risk_allows_new_entries(cycle_started_at=cycle_started_at):
            return True
        active_strategy_keys = self._enabled_strategy_keys()
        strategy_key = self.primary_strategy_key

        if self.market_data_snapshot_manager is None:
            self.market_data_snapshot_manager = MarketDataSnapshotManager(self.connection_manager.optional_client)
        provider_override = MockScannerProvider() if force_mock_provider else None
        self._log_broker_cycle_diagnostics(provider="MOCK" if provider_override is not None else "IBKR")

        top_refresh = int(get_config("TOPN_REFRESH_SECONDS"))
        watch_refresh = int(get_config("WATCHLIST_REFRESH_SECONDS"))
        focus_refresh = int(get_config("FOCUS_REFRESH_SECONDS"))
        top_limit = int(get_config("TOPN_MAX_SYMBOLS_PER_STRATEGY"))
        watch_limit = int(get_config("WATCHLIST_MAX_SYMBOLS_PER_STRATEGY"))
        focus_limit_max = int(get_config("FOCUS_MAX_SYMBOLS_PER_STRATEGY"))

        selected_watchlist: list[CandidateMetrics] = []
        selected_focus: list[CandidateMetrics] = []
        selected_observations: list[CandidateMetrics] = []
        research_ranks = []
        selected_candidates: list[object] = []

        pipeline_trace("SCAN")
        for active_strategy in active_strategy_keys:
            _, active_scanner_policy = self._build_scanner_policy_for_strategy(active_strategy, session_phase)
            active_request = self._build_scanner_request(active_scanner_policy, strategy_name=active_strategy, session_phase=session_phase)
            cadence = self._strategy_cadence(active_strategy)
            strategy_payload: dict = {}
            scanner_payload_fresh = False

            top_stale = self._is_stale(cadence.top_n, cycle_started_at, top_refresh)
            watch_stale = self._is_stale(cadence.watchlist, cycle_started_at, watch_refresh)
            focus_stale = self._is_stale(cadence.focus, cycle_started_at, focus_refresh)

            if cadence.scanner_cooldown_until_utc and cycle_started_at < cadence.scanner_cooldown_until_utc:
                top_stale = False

            if top_stale:
                try:
                    strategy_payload = run_scanner_cycle(
                        mode="integrated",
                        policy=active_scanner_policy,
                        scanner_request=active_request,
                        event_collector=self.event_collector,
                        provider=provider_override,
                        market_data_client=self.connection_manager.optional_client,
                        disconnect_provider=provider_override is not None,
                        forced_session_label=forced_session_label,
                        forced_session_source=forced_session_source,
                        **({"news_maintenance": self._runtime_news_maintenance()}
                           if active_strategy == "ross_momentum" and provider_override is None else {}),
                    )
                    scanner_payload_fresh = bool(strategy_payload)
                    observations = list(strategy_payload.get("candidate_metrics", []))
                    universe_entries = list(strategy_payload.get("universe_top_n", []))
                    new_symbols = [entry.get("symbol") for entry in universe_entries if isinstance(entry, dict) and entry.get("symbol")][:top_limit]
                    if not new_symbols:
                        new_symbols = [
                            str(symbol or "").strip().upper()
                            for symbol in list(strategy_payload.get("top_n_symbols") or [])
                            if str(symbol or "").strip()
                        ][:top_limit]
                    if not new_symbols and observations:
                        new_symbols = self._symbols_from_candidates(observations)[:top_limit]
                    changed = new_symbols != cadence.top_n.symbols
                    if changed:
                        added = sorted(set(new_symbols) - set(cadence.top_n.symbols))
                        removed = sorted(set(cadence.top_n.symbols) - set(new_symbols))
                        print(f"[TOPN_REFRESH] strategy={active_strategy} added={added} removed={removed}")
                    else:
                        print(f"[TOPN_REFRESH] strategy={active_strategy} unchanged")
                    cadence.top_n.symbols = list(new_symbols)
                    cadence.top_n.rows = observations
                    cadence.top_n.timestamp_utc = cycle_started_at
                    cadence.top_n.authority = "SCANNER_PAYLOAD"
                    cadence.top_n.authority_reason = "FULL_TOPN_REFRESH"
                    cadence.scanner_payload = dict(strategy_payload)
                    cadence.scanner_payload_timestamp_utc = cycle_started_at
                    if self._payload_candidate_rows(strategy_payload, "watchlist_k", "watchlist_k_symbols", observations)[1]:
                        watch_stale = True
                        focus_stale = True
                    self._trace_event("TOPN_REFRESH", {"strategy": active_strategy, "size": len(cadence.top_n.symbols), "changed": changed})
                except ProviderConnectionError:
                    raise
                except Exception as exc:
                    message = str(exc)
                    if "162" in message or "cancel" in message.lower():
                        cooldown = cycle_started_at + timedelta(seconds=30)
                        cadence.scanner_cooldown_until_utc = cooldown
                        print(f"[SCANNER_ERROR_162] strategy={active_strategy} cooldown_until={cooldown.isoformat()} err={message}")
                        self._trace_event("SCANNER_ERROR_162", {"strategy": active_strategy, "error": message, "cooldown_until_utc": cooldown.isoformat()})
                    else:
                        print(f"[SCANNER][WARN] strategy={active_strategy} err={message}")

            observations = list(cadence.top_n.rows)
            payload_source_rows = list(strategy_payload.get("candidate_metrics") or []) or observations
            cached_payload = cadence.scanner_payload if isinstance(cadence.scanner_payload, dict) else {}
            cached_source_rows = list(cached_payload.get("candidate_metrics") or []) or observations
            payload_watch_rows, payload_watch_authority = self._payload_candidate_rows(
                strategy_payload,
                "watchlist_k",
                "watchlist_k_symbols",
                payload_source_rows,
            )
            payload_focus_rows, payload_focus_authority = self._payload_candidate_rows(
                strategy_payload,
                "focus_m",
                "focus_m_symbols",
                payload_source_rows,
            )
            cached_watch_rows, cached_watch_authority = self._payload_candidate_rows(
                cached_payload,
                "watchlist_k",
                "watchlist_k_symbols",
                cached_source_rows,
            )
            cached_focus_rows, cached_focus_authority = self._payload_candidate_rows(
                cached_payload,
                "focus_m",
                "focus_m_symbols",
                cached_source_rows,
            )
            top_n_age_seconds = self._cache_age_seconds(cadence.top_n, cycle_started_at)
            top_n_cache_fresh = top_n_age_seconds is not None and top_n_age_seconds <= max(1, top_refresh)
            ross_focus_authority_required = self._ross_focus_authority_required(active_strategy)

            if watch_stale:
                scanner_candidates = list(observations)
                enriched_candidates = list(strategy_payload.get("candidate_metrics") or []) or list(scanner_candidates)
                pre_gate = list(enriched_candidates)
                post_gate = [
                    candidate
                    for candidate in pre_gate
                    if str(getattr(candidate, "symbol", "")).strip()
                ]
                print(f"[DEBUG][SCANNER_OUTPUT] count={len(scanner_candidates)}")
                print(f"[DEBUG][POST_ENRICHMENT] count={len(enriched_candidates)}")
                print(f"[GATE][RESULT] before={len(pre_gate)} after={len(post_gate)}")
                if not post_gate and pre_gate:
                    print("[ERROR][GATE_WIPED_ALL] post_gate_empty_fallback_to_pre_gate")
                    post_gate = list(pre_gate)
                candidates_for_watchlist = list(post_gate)
                print(f"[DEBUG][PRE_WATCHLIST] count={len(candidates_for_watchlist)}")
                if not candidates_for_watchlist and scanner_candidates:
                    print("[ERROR][PIPELINE_BREAK] scanner produced symbols but watchlist input empty")
                    candidates_for_watchlist = list(scanner_candidates)

                watch_rows: list[object]
                focus_rows: list[object]
                watch_authority = "UNINITIALIZED"
                watch_reason = "UNSPECIFIED"
                watch_drop_reasons: object = {}
                if payload_watch_authority:
                    watch_rows = list(payload_watch_rows)
                    focus_rows = list(payload_focus_rows) if payload_focus_authority else []
                    watch_authority = "SCANNER_PAYLOAD"
                    watch_reason = "FULL_TOPN_REFRESH"
                    watch_drop_reasons = strategy_payload.get("drop_reason_summary") or strategy_payload.get("drop_ledger") or {}
                elif cached_watch_authority and top_n_cache_fresh:
                    watch_rows = list(cached_watch_rows)
                    focus_rows = list(cached_focus_rows) if cached_focus_authority else []
                    watch_authority = "CACHED_SCANNER_PAYLOAD"
                    watch_reason = "WITHIN_TOPN_REFRESH_WINDOW"
                    watch_drop_reasons = cached_payload.get("drop_reason_summary") or cached_payload.get("drop_ledger") or {}
                elif not candidates_for_watchlist:
                    watch_rows = []
                    focus_rows = []
                    watch_authority = "NO_COMPATIBLE_INPUT"
                    watch_reason = "EMPTY_SCANNER_CANDIDATE_CACHE"
                else:
                    policy_v2 = resolve_policy_v2(active_strategy)
                    if policy_v2 and is_policy_v2_enabled_for_strategy(active_strategy) and not ross_focus_authority_required:
                        watch_rows, focus_rows = self._build_watchlist_focus_v2(policy_v2, candidates_for_watchlist)
                        watch_authority = "POLICY_V2_RECOMPUTE"
                        watch_reason = "CURRENT_CACHED_TOPN_POLICY_RECOMPUTE"
                    elif not ross_focus_authority_required:
                        selector = resolve_watchlist_selector(active_scanner_policy.ranking_intent)
                        watch_rows = (
                            selector(candidates_for_watchlist, active_scanner_policy)
                            if selector
                            else self._select_watchlist_for_policy(
                                candidates_for_watchlist,
                                active_scanner_policy,
                                enforce_session_allowlist=False,
                            )
                        )
                        focus_rows = watch_rows[: max(0, active_scanner_policy.focus_limit_m)]
                        watch_authority = "SCANNER_POLICY_RECOMPUTE"
                        watch_reason = "CURRENT_CACHED_TOPN_POLICY_RECOMPUTE"
                    elif cadence.watchlist.rows:
                        watch_rows = list(cadence.watchlist.rows)
                        focus_rows = []
                        watch_authority = "DEGRADED_STALE_MONITORING"
                        watch_reason = "MISSING_COMPATIBLE_SCANNER_LIST_AUTHORITY"
                        print(
                            "[WATCHLIST][CONTINUITY_BLOCK] "
                            f"strategy={active_strategy} reason={watch_reason} "
                            "preserving_visible_watchlist=true trade_authority=false"
                        )
                    else:
                        watch_rows = []
                        focus_rows = []
                        watch_authority = "NO_COMPATIBLE_INPUT"
                        watch_reason = "ROSS_REQUIRES_SCANNER_LIST_AUTHORITY"
                cadence.watchlist.rows = list(watch_rows[:watch_limit])
                cadence.watchlist.symbols = self._symbols_from_candidates(cadence.watchlist.rows)
                cadence.watchlist.timestamp_utc = cycle_started_at
                cadence.watchlist.authority = watch_authority
                cadence.watchlist.authority_reason = watch_reason
                print(
                    "[WATCHLIST][AUTHORITY] "
                    f"strategy={active_strategy} source={watch_authority} reason={watch_reason} "
                    f"topn_age_seconds={top_n_age_seconds} watchlist_count={len(cadence.watchlist.symbols)} "
                    f"focus_payload_count={len(focus_rows)} scanner_payload_fresh={scanner_payload_fresh} "
                    f"drop_reasons={watch_drop_reasons}"
                )
                self._trace_event("WATCHLIST_CREATED", {"strategy": active_strategy, "size": len(cadence.watchlist.symbols), "authority": watch_authority})
                if not focus_stale and not cadence.focus.rows:
                    focus_stale = True

            if focus_stale:
                focus_authority_required = ross_focus_authority_required
                if payload_focus_authority:
                    base = list(payload_focus_rows)
                    focus_authority = "SCANNER_PAYLOAD"
                    focus_reason = "FULL_TOPN_REFRESH"
                elif cached_focus_authority and top_n_cache_fresh:
                    base = list(cached_focus_rows)
                    focus_authority = "CACHED_SCANNER_PAYLOAD"
                    focus_reason = "WITHIN_TOPN_REFRESH_WINDOW"
                    maintenance = getattr(self, "_news_maintenance", None)
                    if active_strategy == "ross_momentum" and maintenance is not None and provider_override is None:
                        try:
                            reassessed = reassess_ross_watchlist(
                                cached_payload, cadence.watchlist.symbols, news_maintenance=maintenance, policy=active_scanner_policy,
                                market_data_client=self.connection_manager.optional_client,
                                forced_session_label=forced_session_label, forced_session_source=forced_session_source,
                                deadline_s=time.monotonic() + max(1, focus_refresh),
                            )
                            if reassessed is not None:
                                base = list(reassessed)
                                focus_authority = "CANONICAL_WATCHLIST_REASSESSMENT"
                                focus_reason = "CURRENT_NEWS_AND_STRICT_MARKET_GATES"
                        except Exception as exc:
                            base = []
                            focus_authority = "BLOCKED_WATCHLIST_REASSESSMENT"
                            focus_reason = type(exc).__name__
                            print(f"[ROSS][REASSESS][FAILED] error={type(exc).__name__} focus_count=0")
                elif cadence.watchlist.authority == "DEGRADED_STALE_MONITORING":
                    base = []
                    focus_authority = "BLOCKED_DEGRADED_WATCHLIST"
                    focus_reason = "MISSING_COMPATIBLE_SCANNER_LIST_AUTHORITY"
                elif focus_authority_required:
                    base = []
                    focus_authority = "ROSS_FOCUS_AUTHORITY_REQUIRED"
                    focus_reason = "FOCUS_M_MISSING_OR_EMPTY"
                else:
                    base = list(cadence.watchlist.rows)[:focus_limit_max]
                    focus_authority = "WATCHLIST_FALLBACK"
                    focus_reason = "NON_ROSS_OR_NON_EXECUTION_MODE"
                if focus_authority in {"SCANNER_PAYLOAD", "CACHED_SCANNER_PAYLOAD", "CANONICAL_WATCHLIST_REASSESSMENT"}:
                    base, focus_not_in_watchlist = self._focus_rows_within_watchlist(
                        list(base),
                        list(cadence.watchlist.rows),
                    )
                    if focus_not_in_watchlist:
                        focus_reason = f"{focus_reason}|FOCUS_NOT_IN_CURRENT_WATCHLIST"
                        print(
                            "[FOCUS][AUTHORITY_REJECT] "
                            f"strategy={active_strategy} source={focus_authority} "
                            f"reason=FOCUS_NOT_IN_CURRENT_WATCHLIST symbols={focus_not_in_watchlist} "
                            f"watchlist_symbols={cadence.watchlist.symbols}"
                        )
                cadence.focus.rows = list(base[:focus_limit_max])
                cadence.focus.symbols = self._symbols_from_candidates(cadence.focus.rows)
                cadence.focus.timestamp_utc = cycle_started_at
                cadence.focus.authority = focus_authority
                cadence.focus.authority_reason = focus_reason
                print(
                    "[FOCUS][AUTHORITY] "
                    f"strategy={active_strategy} source={focus_authority} reason={focus_reason} "
                    f"watchlist_source={cadence.watchlist.authority} focus_count={len(cadence.focus.symbols)}"
                )
                self._trace_event("FOCUS_LIST_CREATED", {"strategy": active_strategy, "size": len(cadence.focus.symbols), "authority": focus_authority})

            print(
                f"[STRATEGY_AUDIT] strategy={active_strategy} topn_size={len(cadence.top_n.symbols)} "
                f"watchlist_size={len(cadence.watchlist.symbols)} focus_size={len(cadence.focus.symbols)} "
                f"open_positions={self.trade_registry.count_active()}"
            )

            if self._ross_focus_authority_required(active_strategy):
                from src.strategies.ross_momentum.policy.catalyst_lifecycle import filter_catalyst_rows
                cadence.focus.rows = filter_catalyst_rows(cadence.focus.rows, stage="cached_focus", mode=self.run_mode)
                from src.domain.quote_freshness import filter_quote_rows
                cadence.focus.rows = filter_quote_rows(cadence.focus.rows, stage="cached_focus")
                cadence.focus.symbols = self._symbols_from_candidates(cadence.focus.rows)
                if cadence.focus.authority == "CANONICAL_WATCHLIST_REASSESSMENT":
                    # Later setup assembly indexes the Watchlist by symbol. Carry
                    # the newly verified facts/quote there, not the old scan row.
                    current_focus = {row.symbol: row for row in cadence.focus.rows}
                    cadence.watchlist.rows = [current_focus.get(row.symbol, row)
                                              for row in cadence.watchlist.rows]
            if active_strategy == strategy_key:
                selected_watchlist = list(cadence.watchlist.rows)
                selected_focus = list(cadence.focus.rows)
                selected_observations = observations
                if (active_strategy == "ross_momentum" and getattr(self, "_ross_journal", None) is not None
                        and self.run_mode == RunMode.PAPER and top_n_cache_fresh
                        and cadence.top_n.authority == "SCANNER_PAYLOAD" and provider_override is None
                        and cadence.top_n.timestamp_utc <= cycle_started_at):
                    payload = cadence.scanner_payload or {}
                    universe = payload.get("universe_top_n") or []
                    research_ranks = ([x.get("symbol") if isinstance(x, dict) else None for x in universe]
                                      if universe else list(payload.get("top_n_symbols") or []))
                selected_candidates = list(strategy_payload.get("candidates", [])) or selected_candidates
                # Save the current scan before mock fallback and manual focus merging.
                # Cached cadence rows must not renew yesterday's preparation history.
                prep = getattr(self, "_ross_prep", None)
                if (prep is not None and active_strategy == "ross_momentum"
                        and self.run_mode == RunMode.READ_ONLY and scanner_payload_fresh
                        and cadence.top_n.timestamp_utc == cycle_started_at and cadence.top_n.symbols
                        and not self._mock_scanner_mode_enabled()):
                    ranked = list(cadence.top_n.symbols)
                    prep.observe(
                        cycle_started_at, ranked,
                        [s for s in cadence.watchlist.symbols if s in ranked],
                        [s for s in cadence.focus.symbols if s in ranked],
                    )

        mock_scanner_mode = self._mock_scanner_mode_enabled()
        if mock_scanner_mode and not selected_watchlist:
            fallback_candidates = list(selected_observations) or list(selected_candidates)
            fallback_limit = max(1, min(5, len(fallback_candidates))) if fallback_candidates else 0
            selected_watchlist = list(fallback_candidates[:fallback_limit])
            selected_focus = list(selected_watchlist[: max(1, min(3, len(selected_watchlist)))])
            print(
                "[WATCHLIST][FALLBACK] "
                f"mock_mode=True reason=EMPTY_STRATEGY_WATCHLIST source_count={len(fallback_candidates)} selected={len(selected_watchlist)}"
            )

        maintenance = getattr(self, "_news_maintenance", None)
        if maintenance is not None:
            maintenance.set_active(self._symbols_from_candidates(selected_watchlist),self._symbols_from_candidates(selected_focus))
        pipeline_trace("CONTEXT")
        manual_focus_symbols = self._refresh_manual_focus_if_due(cycle_started_at)
        manual_focus_session_phase = session_phase
        if selected_watchlist:
            manual_focus_session_phase = str(
                getattr(selected_watchlist[0], "session_label", None)
                or getattr(selected_watchlist[0], "session_phase", None)
                or session_phase
            )
        elif selected_observations:
            manual_focus_session_phase = str(
                getattr(selected_observations[0], "session_label", None)
                or getattr(selected_observations[0], "session_phase", None)
                or session_phase
            )
        manual_focus_rows, manual_focus_rejections = self._resolve_manual_focus_candidates(
            manual_symbols=manual_focus_symbols,
            session_phase=manual_focus_session_phase,
        )
        watchlist_symbols = self._symbols_from_candidates(selected_watchlist)
        auto_focus_symbols = self._symbols_from_candidates(selected_focus)
        merged = list(selected_focus)
        manual_allowed = bool(getattr(self, "_manual_focus_enabled", True))
        selected_focus = self._merge_focus_candidates(
            scanner_focus=merged,
            manual_candidates=manual_focus_rows if manual_allowed else [],
            session_phase=session_phase,
        )
        research_rows, research_audit = [], {}
        if (self.run_mode == RunMode.PAPER and strategy_key == "ross_momentum"
                and not mock_scanner_mode and getattr(self, "_ross_journal", None) is not None):
            from src.core.ross_research_routes import ranked_focus
            research_rows, research_audit = ranked_focus(
                os.environ.get("ROSS_PAPER_TOP5_MODE", "OFF"), paper_release, self._ross_journal,
                research_ranks, selected_observations, selected_focus, auto_focus_symbols, fresh=bool(research_ranks))
            selected_focus.extend(research_rows)
        if paper_release is not None and paper_release.external_inventory is not None:
            occupied = self._latest_position_truth_snapshot.broker_positions
            occupied_contracts = {con_id for con_id, _ in paper_release.external_inventory.quantities}
            selected_focus = [row for row in selected_focus
                              if str(getattr(row, "symbol", "")).upper() not in occupied
                              and getattr(row, "con_id", None) not in occupied_contracts]
        # Warm the first supervised focus while Engine 2 prepares its inputs.
        if getattr(self, "_ross_journal", None) is not None:
            pool = getattr(paper_release, "focus_streams", None)
            if pool is not None and not pool.active:
                pool.refresh(selected_focus)
        final_evaluation_symbols = self._symbols_from_candidates(selected_focus)
        print(f"[PIPELINE][WATCHLIST] count={len(watchlist_symbols)} symbols={watchlist_symbols}")
        print(f"[PIPELINE][FOCUS] count={len(final_evaluation_symbols)} symbols={final_evaluation_symbols}")
        manual_focus_accepted_symbols = self._symbols_from_candidates(manual_focus_rows)
        manual_focus_symbol_set = {symbol.upper() for symbol in manual_focus_accepted_symbols}
        print(
            "[FINAL_EVAL][MERGE] "
            f"auto_focus={auto_focus_symbols} manual_focus={manual_focus_accepted_symbols} final={final_evaluation_symbols}"
        )
        focus_source = "MANUAL" if manual_focus_accepted_symbols and not auto_focus_symbols else "MIXED" if manual_focus_accepted_symbols and auto_focus_symbols else "AUTO"
        ross_focus_authority_required = self._ross_focus_authority_required(strategy_key)
        diagnostic_focus_symbols = (
            watchlist_symbols[: min(focus_limit_max, len(watchlist_symbols))]
            if ross_focus_authority_required and not auto_focus_symbols and watchlist_symbols
            else []
        )
        if ross_focus_authority_required:
            authority_source = "FOCUS_M" if auto_focus_symbols else "WATCHLIST_DIAGNOSTIC"
            print(
                "[ROSS][FOCUS_AUTHORITY] "
                f"official_focus_count={len(auto_focus_symbols)} "
                f"diagnostic_focus_count={len(diagnostic_focus_symbols)} "
                f"source={authority_source}"
            )
        if len(final_evaluation_symbols) == 0 and len(watchlist_symbols) > 0:
            if not ross_focus_authority_required:
                fallback_symbols = watchlist_symbols[:3]
                print("[FALLBACK][FOCUS_EMPTY] using_watchlist_candidates")
                print(
                    "[FALLBACK][ENGAGED] "
                    f"reason=EMPTY_FOCUS fallback_symbols={fallback_symbols}"
                )
                final_evaluation_symbols = list(fallback_symbols)
                focus_source = "FALLBACK_FROM_WATCHLIST"
        if not auto_focus_symbols and manual_focus_accepted_symbols:
            print(f"[FINAL_EVAL][MANUAL_ONLY] symbols={manual_focus_accepted_symbols} reason=manual_override_only")
        print(
            "[MANUAL_FOCUS][SUMMARY] "
            f"accepted={len(manual_focus_rows)} rejected={len(manual_focus_rejections)} "
            f"final_contribution={len([s for s in final_evaluation_symbols if s in set(manual_focus_accepted_symbols)])}"
        )
        print(
            "[FINAL_EVAL][SUMMARY] "
            f"AUTO_FOCUS_M={auto_focus_symbols} "
            f"MANUAL_FOCUS={manual_focus_accepted_symbols} "
            f"FINAL_EVALUATION_SYMBOLS={final_evaluation_symbols}"
        )
        scanner_keep_symbols = self._symbols_from_candidates(selected_observations)
        scanner_kept_count = len(scanner_keep_symbols)
        pipeline_audit = PipelineAudit(
            self._current_cycle_id or str(uuid4()),
            runtime_mode=self.run_mode.value,
            strategy_key=strategy_key,
        )
        pipeline_audit.mark_kept(scanner_keep_symbols)
        print(
            "[TRADE_PATH][START] "
            f"cycle_id={pipeline_audit.cycle_id} runtime_mode={self.run_mode.value} "
            f"strategy_key={strategy_key} scanner_seen={len(scanner_keep_symbols)}"
        )
        focus_rvol_threshold = float(get_config("FOCUS_RVOL_MIN") or 0.0)
        print(f"[FOCUS][RVOL_THRESHOLD] value={focus_rvol_threshold}")
        print(f"[WATCHLIST][FINAL] size={len(watchlist_symbols)} symbols={watchlist_symbols}")
        print(f"[FOCUS][CANDIDATES] symbols={watchlist_symbols}")
        print(f"[FOCUS][SELECTED] symbols={final_evaluation_symbols}")
        final_focus_set = {s.upper() for s in final_evaluation_symbols}
        watchlist_set = {s.upper() for s in watchlist_symbols}
        rvol_by_symbol = {
            str(getattr(candidate, "symbol", "")).upper(): self._candidate_rvol_for_strategy(
                candidate,
                strategy_key,
            )
            for candidate in selected_observations
            if str(getattr(candidate, "symbol", "")).strip()
        }
        for symbol in scanner_keep_symbols:
            symbol_upper = symbol.upper()
            pipeline_audit.mark_stage(symbol_upper, "SCANNER", scanner_seen=True)
            symbol_rvol = rvol_by_symbol.get(symbol_upper)
            focus_result = "PASS" if symbol_upper in final_focus_set else "FAIL"
            print(
                "[FOCUS][SYMBOL] "
                f"symbol={symbol} result={focus_result} rvol={symbol_rvol} threshold={focus_rvol_threshold}"
            )
            if symbol_upper not in watchlist_set:
                print(f"[FOCUS][REJECT] symbol={symbol} reason=SCANNER_KEEP_NOT_IN_WATCHLIST")
                print(f"[TRADE_PATH][WATCHLIST] symbol={symbol_upper} verdict=WATCHLIST_REJECTED reason=SCANNER_KEEP_NOT_IN_WATCHLIST")
                pipeline_audit.mark_stage(symbol_upper, "WATCHLIST", watchlist_seen=False)
                pipeline_audit.record(symbol, TerminalOutcome.WATCHLIST_REJECTED, "SCANNER_KEEP_NOT_IN_WATCHLIST", "watchlist")
            elif symbol_upper not in final_focus_set:
                print(f"[FOCUS][REJECT] symbol={symbol} reason=NOT_SELECTED_FOR_FOCUS")
                print(f"[TRADE_PATH][FOCUS] symbol={symbol_upper} verdict=FOCUS_REJECTED reason=NOT_SELECTED_FOR_FOCUS")
                pipeline_audit.mark_stage(symbol_upper, "WATCHLIST", watchlist_seen=True)
                pipeline_audit.mark_stage(symbol_upper, "FOCUS", focus_seen=False)
                pipeline_audit.record(symbol, TerminalOutcome.FOCUS_REJECTED, "NOT_SELECTED_FOR_FOCUS", "focus")
            else:
                pipeline_audit.mark_stage(symbol_upper, "WATCHLIST", watchlist_seen=True)
                pipeline_audit.mark_stage(symbol_upper, "FOCUS", focus_seen=True)
        self._trace_event("UNIVERSE", {"universe": [{"symbol": s} for s in self._symbols_from_candidates(selected_observations)]})
        if watchlist_symbols:
            print(f"[WATCHLIST] size={len(watchlist_symbols)} symbols={watchlist_symbols}")
        else:
            print("[WATCHLIST][EMPTY] reason=no_scanner_candidates_after_gating")
        self._trace_event("WATCHLIST", {"watchlist_symbols": watchlist_symbols})
        if final_evaluation_symbols:
            print(f"[FOCUS] size={len(final_evaluation_symbols)} symbols={final_evaluation_symbols}")
        else:
            print("[FOCUS][EMPTY] reason=no_focus_symbols_after_selection")
        self._trace_event("FOCUS", {"focus": [{"symbol": s} for s in final_evaluation_symbols]})
        if not watchlist_symbols and not manual_focus_accepted_symbols and not research_rows:
            print("[PIPELINE][SKIP] empty watchlist")
            final_evaluation_symbols = []
        elif not watchlist_symbols:
            print("[PIPELINE][MANUAL_FOCUS_ONLY] scanner_watchlist_empty=True manual_focus_present=True")
        no_focus_execution_block = ross_focus_authority_required and not final_evaluation_symbols
        if no_focus_execution_block:
            strategy_watchlist = []
        else:
            strategy_watchlist = list(selected_watchlist or selected_focus)
            if manual_allowed and manual_focus_rows:
                strategy_watchlist = self._merge_focus_candidates(
                    scanner_focus=strategy_watchlist,
                    manual_candidates=manual_focus_rows,
                    session_phase=session_phase,
                )
            if research_rows and final_evaluation_symbols:
                # Keep the original scanner evidence on the extra Engine 2 inputs.
                extras = {x.symbol:x for x in research_rows if x.symbol in final_evaluation_symbols}
                strategy_watchlist = [x for x in strategy_watchlist if x.symbol not in extras] + list(extras.values())
        if not strategy_watchlist:
            fallback_candidates = [] if no_focus_execution_block else (list(selected_watchlist) or list(selected_observations))
            strategy_watchlist = [
                candidate
                for candidate in fallback_candidates
                if getattr(candidate, "symbol", None)
            ]
            print(
                "[RECOVERY] strategy_watchlist rebuilt "
                f"count={len(strategy_watchlist)}"
            )
        if final_evaluation_symbols:
            focus_only = {symbol.upper() for symbol in final_evaluation_symbols}
            strategy_watchlist = [
                candidate
                for candidate in strategy_watchlist
                if str(getattr(candidate, "symbol", "")).upper() in focus_only
            ]
        if final_evaluation_symbols and not strategy_watchlist:
            lookup_candidates = (
                list(selected_focus)
                + list(manual_focus_rows)
                + list(selected_watchlist)
                + list(selected_observations)
            )
            lookup_by_symbol = {
                str(getattr(candidate, "symbol", "")).upper(): candidate
                for candidate in lookup_candidates
                if str(getattr(candidate, "symbol", "")).strip()
            }
            strategy_watchlist = [
                lookup_by_symbol[symbol.upper()]
                for symbol in final_evaluation_symbols
                if symbol.upper() in lookup_by_symbol
            ]
            print(
                "[FOCUS][HANDOFF_RECOVERY] "
                f"requested={len(final_evaluation_symbols)} recovered={len(strategy_watchlist)}"
            )
        strategy_evaluation_symbols = self._symbols_from_candidates(strategy_watchlist)
        print(
            "[PIPELINE][HANDOFF] "
            f"watchlist={len(watchlist_symbols)} "
            f"focus={len(final_evaluation_symbols)} "
            f"strategy_input={len(strategy_evaluation_symbols)}"
        )
        if ross_focus_authority_required:
            diagnostic_only = bool(watchlist_symbols) and not final_evaluation_symbols
            print(
                "[ROSS][FOCUS_HANDOFF] "
                f"watchlist={len(watchlist_symbols)} "
                f"official_focus_count={len(auto_focus_symbols)} "
                f"executable_focus_count={len(strategy_evaluation_symbols)} "
                f"diagnostic_only={str(diagnostic_only).lower()} "
                f"execution_ineligible={str(len(strategy_evaluation_symbols) == 0).lower()}"
            )
            if diagnostic_only and not strategy_evaluation_symbols:
                print("[ROSS][NO_TRADE] reason=NO_FOCUS_CANDIDATES")
        if watchlist_symbols and not strategy_evaluation_symbols and not no_focus_execution_block:
            print("[ERROR] WATCHLIST_WITHOUT_STRATEGY_INPUT")
            strategy_evaluation_symbols = watchlist_symbols[:5]
            lookup_candidates = (
                list(selected_watchlist)
                + list(selected_focus)
                + list(manual_focus_rows)
                + list(selected_observations)
            )
            lookup_by_symbol = {
                str(getattr(candidate, "symbol", "")).upper(): candidate
                for candidate in lookup_candidates
                if str(getattr(candidate, "symbol", "")).strip()
            }
            strategy_watchlist = [
                lookup_by_symbol[symbol.upper()]
                for symbol in strategy_evaluation_symbols
                if symbol.upper() in lookup_by_symbol
            ]
            print(
                "[RECOVERY] Using watchlist as strategy input "
                f"symbols={strategy_evaluation_symbols}"
            )
        if watchlist_symbols and not strategy_evaluation_symbols and not no_focus_execution_block:
            raise Exception("PIPELINE_BREAK_FOCUS_TO_STRATEGY")
        print(
            "[PIPELINE] "
            f"scanner_count={scanner_kept_count} "
            f"focus_count={len(final_evaluation_symbols)} "
            f"strategy_input_count={len(strategy_evaluation_symbols)}"
        )
        print(f"[STRATEGY_RUNNER][RECEIVE] symbols={strategy_evaluation_symbols}")
        print(f"[ORCHESTRATOR][DISPATCH] passing {len(strategy_evaluation_symbols)} symbols to strategy")
        strategy_inputs = strategy_watchlist
        if not final_evaluation_symbols and strategy_evaluation_symbols:
            if ross_focus_authority_required:
                strategy_inputs = []
                strategy_watchlist = []
                strategy_evaluation_symbols = []
            else:
                print(
                    "[FOCUS][FALLBACK_TO_WATCHLIST] "
                    f"reason=focus_empty_using_watchlist symbols={strategy_evaluation_symbols}"
                )
                fallback_symbols = list(strategy_evaluation_symbols[:3])
                print(
                    "[FALLBACK][ENGAGED] "
                    f"reason=EMPTY_FOCUS fallback_symbols={fallback_symbols}"
                )
                final_evaluation_symbols = fallback_symbols
                focus_source = "FALLBACK_FROM_WATCHLIST"
        print(f"[FOCUS_FINAL] count={len(final_evaluation_symbols)} symbols={final_evaluation_symbols}")
        if not final_evaluation_symbols:
            print(
                "[FOCUS][EMPTY_REASON] "
                f"watchlist_count={len(watchlist_symbols)} auto_focus_count={len(auto_focus_symbols)} "
                f"manual_focus_count={len(manual_focus_accepted_symbols)}"
            )
        scanner_payload = locals().get("scanner_watchlist_payload") or {}
        focus_evaluated = int(scanner_payload.get("focus_evaluated", 0))
        focus_passed = int(scanner_payload.get("focus_passed", len(final_evaluation_symbols)) or 0)
        focus_rejected = int(scanner_payload.get("focus_rejected", 0))
        focus_dominant_reasons = dict(scanner_payload.get("focus_dominant_reasons", {}) or {})
        snapshots_by_symbol, _ = self.market_data_snapshot_manager.batch_snapshots(final_evaluation_symbols)
        session_gate_label = (
            forced_session_label
            or (selected_watchlist[0].session_label if selected_watchlist else session_phase)
        )
        session_label = canonical_session_label(session_gate_label)
        session_execution_allowed = self._session_execution_allowed(session_gate_label)
        session_prep_only = not session_execution_allowed
        ross_strategy = next(
            (
                strategy
                for strategy in getattr(self.strategy_runner, "strategies", [])
                if getattr(strategy, "name", "") == "RossMomentumStrategyV1"
            ),
            None,
        )
        manual_focus_strategy_symbols = [
            symbol
            for symbol in self._symbols_from_candidates(strategy_inputs)
            if symbol.upper() in manual_focus_symbol_set
        ]
        manual_focus_only_strategy = bool(manual_focus_strategy_symbols) and (
            len(manual_focus_strategy_symbols) == len(strategy_evaluation_symbols)
        )
        if manual_focus_only_strategy and not session_execution_allowed:
            if ross_strategy is not None:
                ross_strategy.last_evaluated_symbols = list(manual_focus_strategy_symbols)
            for symbol in manual_focus_strategy_symbols:
                print(
                    "[MANUAL_FOCUS][PREP_ONLY] "
                    f"symbol={symbol} session={session_label or session_phase or 'UNKNOWN'} "
                    "reason=MARKET_NOT_EXECUTABLE_BUT_USER_WATCH_ACCEPTED"
                )
                print(
                    "[ROSS][MANUAL_FOCUS_NO_SETUP] "
                    f"symbol={symbol} reason=MARKET_NOT_EXECUTABLE_BUT_USER_WATCH_ACCEPTED"
                )
            strategy_inputs = []
            strategy_watchlist = []
            strategy_evaluation_symbols = []
            print(
                "[ROSS][FOCUS_HANDOFF] "
                f"watchlist={len(watchlist_symbols)} "
                f"official_focus_count={len(auto_focus_symbols)} "
                "executable_focus_count=0 diagnostic_only=true execution_ineligible=true"
            )
        elif manual_focus_strategy_symbols:
            if ross_strategy is not None:
                ross_strategy.last_evaluated_symbols = list(manual_focus_strategy_symbols)
            print(
                "[MANUAL_FOCUS][HANDOFF] "
                f"symbols={manual_focus_strategy_symbols} source=MANUAL_FOCUS "
                "stock_selection_bypass=True setup_detection_required=True"
            )
            for symbol in manual_focus_strategy_symbols:
                print(
                    "[ROSS][EVALUATION_SOURCE] "
                    f"symbol={symbol} source=MANUAL_FOCUS path=USER_SELECTED_TO_SETUP_EVAL"
                )
        if self._ross_focus_authority_required(strategy_key):
            from src.strategies.ross_momentum.policy.catalyst_lifecycle import filter_catalyst_rows
            catalyst_handoff_rejections = {}
            strategy_inputs = filter_catalyst_rows(strategy_inputs, stage="setup_handoff", mode=self.run_mode,
                                                  rejection_reasons=catalyst_handoff_rejections)
            from src.domain.quote_freshness import filter_quote_rows
            strategy_inputs = filter_quote_rows(strategy_inputs, stage="setup_handoff",
                                                rejection_reasons=catalyst_handoff_rejections, snapshots=snapshots_by_symbol)
            if catalyst_handoff_rejections:
                permitted = set(self._symbols_from_candidates(strategy_inputs))
                strategy_watchlist = list(strategy_inputs)
                strategy_evaluation_symbols = self._symbols_from_candidates(strategy_inputs)
                final_evaluation_symbols = [symbol for symbol in final_evaluation_symbols if symbol in permitted]
                selected_focus = [row for row in selected_focus if self._candidate_symbol(row) in permitted]
                focus_state = self._strategy_cadence(strategy_key).focus
                focus_state.rows = [row for row in focus_state.rows if self._candidate_symbol(row) in permitted]
                focus_state.symbols = self._symbols_from_candidates(focus_state.rows)
                focus_passed = len(final_evaluation_symbols)
                focus_rejected += len(catalyst_handoff_rejections)
                for reason in catalyst_handoff_rejections.values():
                    key = "CATALYST_HANDOFF:" + reason
                    focus_dominant_reasons[key] = focus_dominant_reasons.get(key, 0) + 1
                no_focus_execution_block = not final_evaluation_symbols
                print(f"[ROSS][FOCUS_HANDOFF_RECONCILED] focus={final_evaluation_symbols} "
                      f"strategy_input_count={len(strategy_inputs)} rejections={catalyst_handoff_rejections}")
        self.strategy_runner.receive_watchlist_snapshot(
            watchlist_symbols=final_evaluation_symbols,
            snapshots={symbol: snapshot for symbol, snapshot in snapshots_by_symbol.items() if symbol in final_evaluation_symbols},
            session_label=session_label,
            timestamp_utc=cycle_started_at.isoformat(),
        )
        tha_decisions = self._resolve_tha_decisions(
            strategy_inputs=strategy_inputs,
            now_utc=cycle_started_at,
        )
        if tha_decisions:
            allowed_by_tha = {
                symbol for symbol, decision in tha_decisions.items()
                if bool(getattr(decision, "allow_entries", False))
            }
            strategy_inputs = [
                candidate
                for candidate in strategy_inputs
                if str(getattr(candidate, "symbol", "") or "").upper() in allowed_by_tha
            ]

            if self.execution_enabled:
                for symbol, tha_decision in tha_decisions.items():
                    if bool(getattr(tha_decision, "force_flat", False)):
                        self.execution_engine.force_flatten_symbol(
                            symbol,
                            reason="THA_OUTSIDE_WINDOW",
                        )
            else:
                print("[PIPELINE][THA_POLICY] execution_disabled=True flatten_skipped=True")
        if mock_scanner_mode and not session_execution_allowed:
            session_execution_allowed = True
            print("[SESSION][MOCK_OVERRIDE] execution_allowed=True")
        if getattr(self, "_ross_journal", None) is not None:
            from src.core.ross_paper_focus import focus_evidence, identities
            contracts = identities(strategy_inputs)
            selection_evidence = focus_evidence(strategy_inputs, contracts)
            pool = paper_release.focus_streams
            if pool is not None:
                pool.refresh(strategy_inputs)
        for symbol in self._symbols_from_candidates(strategy_watchlist):
            print(f"[STRATEGY] runner=ross_momentum symbol={symbol} stage=evaluate")
            print(f"[ROSS][SYMBOL_EVAL][START] symbol={symbol} source=orchestrator_handoff")
        trace_collector = getattr(ross_strategy, "_failure_trace_collector", None)
        # The collector retains previous invocations, which may share the
        # same market timestamp. Only rows emitted by this run can fail it.
        trace_start = len(getattr(trace_collector, "_symbols", ()))
        if strategy_watchlist:
            if session_execution_allowed:
                print("[STRATEGY][EXECUTION] invoking StrategyRunner")
            else:
                print(
                    "[STRATEGY][DIAGNOSTIC] "
                    "invoking StrategyRunner reason=SESSION_RESTRICTED execution_ineligible=true"
                )
            print("[ROSS][PROCESS_START]")
            print("[ROSS][PATTERN_PIPELINE] ACTIVE")
            print("[ROSS][TRIGGER_PIPELINE] ACTIVE")
            pipeline_trace("STRUCTURE")
            print("[STRATEGY_RUNNER] invoking RossMomentumStrategyV1")
            # Both statistical strategies revalidate quote time after acquisition.
            quote_assessed_at = (
                datetime.now(timezone.utc) if strategy_key in {"statistical_intraday_momentum", "mean_reversion"}
                else cycle_started_at
            )
            strategy_output = self.strategy_runner.process(
                strategy_key=strategy_key,
                watchlist=strategy_inputs,
                snapshots=snapshots_by_symbol,
                session_label=session_label,
                timestamp_utc=quote_assessed_at.isoformat(),
                mode=self.run_mode,
                session_phase=session_phase,
                execution_allowed=session_execution_allowed,
                execution_ready=session_execution_allowed,
                prep_only=session_prep_only,
            )
        else:
            _report_strategy_input_skip(watchlist_symbols, final_evaluation_symbols)
            strategy_output = []
        from src.domain.quote_freshness import filter_ross_quote_intents, ross_intent_quote_rejection
        print(f"[PIPELINE][STRATEGY_OUTPUT] count={len(strategy_output or [])}")
        print(
            "[PIPELINE][INTENTS] "
            f"count={len(strategy_output or [])} symbols={[getattr(intent, 'symbol', None) for intent in (strategy_output or [])]}"
        )
        for symbol, tha_decision in tha_decisions.items():
            symbol_upper = str(symbol).upper()
            trigger_ready = any(
                str(getattr(intent, "symbol", "")).upper() == symbol_upper
                and bool(getattr(intent, "trigger_ready", False))
                for intent in (strategy_output or [])
            )
            intent_created = any(
                str(getattr(intent, "symbol", "")).upper() == symbol_upper
                for intent in (strategy_output or [])
            )
            print(
                "[PIPELINE][TRIGGER_TO_INTENT] "
                f"symbol={symbol_upper} trigger_ready={trigger_ready} intent_created={intent_created}"
            )
            if trigger_ready and bool(getattr(tha_decision, "in_window", False)) and not intent_created:
                raise RuntimeError("Trigger passed but no intent — pipeline broken")
        self._pipeline_runtime_counts["cycles_run"] += 1
        self._pipeline_runtime_counts["watchlist_count"] += len(watchlist_symbols)
        self._pipeline_runtime_counts["trade_intents"] += len(strategy_output or [])
        evaluated_symbols = set(getattr(ross_strategy, "last_evaluated_symbols", []) or [])
        for symbol in final_evaluation_symbols:
            if symbol.upper() not in evaluated_symbols:
                print(f"[ROSS][CONTRACT_VIOLATION] symbol={symbol} reason=FOCUS_SELECTED_BUT_NOT_EVALUATED")
                print(
                    f"[TRADE_PATH][PATTERN] symbol={symbol.upper()} "
                    "verdict=PATTERN_DETECTED_BUT_SUPPRESSED reason=FOCUS_SELECTED_BUT_NOT_EVALUATED"
                )
                pipeline_audit.mark_stage(symbol.upper(), "PATTERN", pattern_inputs_ready=True, pattern_detected=True)
                pipeline_audit.record(
                    symbol,
                    TerminalOutcome.PATTERN_DETECTED_BUT_SUPPRESSED,
                    "FOCUS_SELECTED_BUT_NOT_EVALUATED",
                    "strategy",
                )

        emitted_symbols = {
            str(getattr(intent, "symbol", "") or "").upper()
            for intent in (strategy_output or [])
            if getattr(intent, "symbol", None)
        }
        for symbol in final_evaluation_symbols:
            print(f"[ROSS][EVALUATE][START] symbol={symbol}")
            emitted = str(symbol or "").upper() in emitted_symbols
            if emitted:
                no_trade_reason = "INTENT_EMITTED"
            elif symbol in set(manual_focus_accepted_symbols) and symbol not in set(auto_focus_symbols):
                no_trade_reason = "MANUAL_ONLY_NO_SETUP"
            else:
                no_trade_reason = "NO_SETUP:no_valid_setup_from_runner"
            print(f"[NO_TRADE_REASON] symbol={symbol} reason={no_trade_reason}")
            print(self._pattern_reason_line(symbol, emitted))
            self._trace_event("PATTERN_EVAL", {"strategy": strategy_key, "symbol": symbol, "intent_emitted": emitted})
            if emitted:
                pipeline_audit.mark_stage(symbol.upper(), "PATTERN", pattern_inputs_ready=True, pattern_detected=True)
                pipeline_audit.mark_stage(symbol.upper(), "TRIGGER", trigger_fired=True)
                pipeline_audit.mark_stage(symbol.upper(), "INTENT", intent_emitted=True)
                self._trace_event("SETUP_DETECTED", {"strategy": strategy_key, "symbol": symbol})
                self._trace_event("CONFIRMATION_PASS", {"strategy": strategy_key, "symbol": symbol})
                self._trace_event("TRIGGER_READY", {"strategy": strategy_key, "symbol": symbol})
                self._trace_event("INTENT_EMITTED", {"strategy": strategy_key, "symbol": symbol})
                quote_rejection = next((reason for intent in (strategy_output or [])
                                        if str(getattr(intent, "symbol", "")).upper() == symbol.upper()
                                        if (reason := ross_intent_quote_rejection(intent, self.run_mode))), None)
                if quote_rejection is None and self.run_mode != RunMode.READ_ONLY:
                    self._trace_event("RISK_APPROVED", {"strategy": strategy_key, "symbol": symbol, "decision": "PASS"})
                elif quote_rejection is not None:
                    self._trace_event("QUOTE_REJECTED" if self.run_mode == RunMode.READ_ONLY else "RISK_REJECTED",
                                      {"strategy": strategy_key, "symbol": symbol, "reason": quote_rejection})
            else:
                print(f"[STRATEGY][NO_SIGNAL] symbol={symbol} reason=no_valid_setup_from_runner")
                self._trace_event("NO_SETUP", {"strategy": strategy_key, "symbol": symbol})
                print(f"[TRADE_PATH][PATTERN] symbol={symbol.upper()} verdict=NO_PATTERN_DETECTED reason=NO_SETUP:no_valid_setup_from_runner")
                pipeline_audit.mark_stage(symbol.upper(), "PATTERN", pattern_inputs_ready=True, pattern_detected=False)
                pipeline_audit.record(symbol, TerminalOutcome.NO_PATTERN_DETECTED, "NO_SETUP:no_valid_setup_from_runner", "strategy")

        raw_strategy_output = strategy_output or []
        pre_arbitration_intents = list(raw_strategy_output)
        print(
            "[PIPELINE][ARBITRATION_INPUT] "
            f"input_intents_count={len(pre_arbitration_intents)}"
        )
        emitted_intent_symbols = {
            str(getattr(intent, "symbol", "") or "").upper()
            for intent in raw_strategy_output
            if getattr(intent, "symbol", None)
        }
        current_cycle_id = cycle_started_at.isoformat()
        current_strategy_symbols = {
            str(symbol or "").strip().upper()
            for symbol in self._symbols_from_candidates(strategy_inputs)
            if str(symbol or "").strip()
        }
        setup_detected_symbols = set(emitted_intent_symbols)
        trace_identity_failures: set[str] = set()
        traces = ()
        if strategy_watchlist and trace_collector is not None:
            traces = getattr(trace_collector, "_symbols", ())[trace_start:]
            trace_setup_symbols, trace_identity_failures = self._setup_detected_symbols_from_current_cycle_traces(
                traces,
                current_cycle_id=current_cycle_id,
                current_strategy_symbols=current_strategy_symbols,
            )
            setup_detected_symbols.update(trace_setup_symbols)
        journal = getattr(self, "_ross_journal", None)
        if journal is not None:
            from src.core.ross_research_routes import pattern_evidence
            journal.record("SELECTION", cycle=self._ensure_cycle_id(), watchlist=list(watchlist_symbols),
                           measurements=selection_evidence,
                           scan_time=cycle_started_at.isoformat(),
                           patterns=pattern_evidence(traces,current_cycle_id,current_strategy_symbols),
                           top5=research_audit, engine2_inputs=self._symbols_from_candidates(strategy_inputs),
                           contracts=contracts, streams=pool.bindings(contracts) if pool else {},
                           automatic=list(auto_focus_symbols), manual=list(manual_focus_accepted_symbols),
                           evaluated=list(final_evaluation_symbols), setups=sorted(setup_detected_symbols))
            for candidate in raw_strategy_output:
                symbol = getattr(candidate, "symbol", None)
                if pool and symbol in contracts and getattr(candidate, "trigger_ready", None) is not False:
                    pool.pin(symbol, contracts[symbol])
                meta = getattr(candidate, "setup_metadata", None)
                meta = meta if isinstance(meta, dict) else {}
                stream = meta.get("execution_stream")
                stream = stream if isinstance(stream, dict) else {}
                journal.record("SIGNAL", cycle=self._ensure_cycle_id(),
                               timeframe=stream.get("execution_trigger_timeframe"),
                               trigger_level=meta.get("trigger_level"),
                               bar_close_utc=stream.get("bar_close_utc") or meta.get("bar_close_utc"),
                               occurrence_id=meta.get("occurrence_id"), **{key: getattr(candidate, key, None)
                               for key in ("symbol", "setup_family_id", "trigger_id", "trigger_ready", "entry_price",
                                           "stop_loss_price", "confidence", "gap_percent", "rvol", "float_millions")})
        self._pipeline_runtime_counts["setups_detected"] += len(setup_detected_symbols)
        self._pipeline_runtime_counts["triggers_fired"] += sum(
            1
            for intent in raw_strategy_output
            if bool(getattr(intent, "trigger_ready", False))
        )
        no_intent_setup_symbols = {
            symbol for symbol in setup_detected_symbols if symbol and symbol not in emitted_intent_symbols
        }
        if watchlist_symbols and (no_intent_setup_symbols or trace_identity_failures):
            terminal_outcomes = getattr(ross_strategy, "last_symbol_terminal_outcomes", {}) if ross_strategy is not None else {}
            allowed_terminal_outcomes = {
                "SETUP_FOUND_BUT_NO_TRIGGER",
                "SETUP_FOUND_TRIGGER_NOT_READY",
                "SETUP_FOUND_DECISION_REJECTED",
                "SETUP_FOUND_CONFIRMATION_BLOCKED",
                "SETUP_TRIGGER_MAPPING_MISSING",
                "SETUP_FOUND_TRADEABILITY_BLOCKED",
                "SETUP_FOUND_TRADE_STRUCTURE_BLOCKED",
                "SETUP_FOUND_CAPACITY_BLOCKED",
                "SETUP_FOUND_CYCLE_SELECTION_BLOCKED",
            }
            ready_without_intent_allowed_stages = {
                "SETUP_FOUND_TRADEABILITY_BLOCKED": {"tradeability"},
                "SETUP_FOUND_TRADE_STRUCTURE_BLOCKED": {"trade_structure"},
                "SETUP_FOUND_CAPACITY_BLOCKED": {"capacity"},
                "SETUP_FOUND_CYCLE_SELECTION_BLOCKED": {"cycle_selection"},
            }
            unterminated_setup_symbols = sorted(trace_identity_failures)
            for symbol in sorted(no_intent_setup_symbols):
                terminal = terminal_outcomes.get(symbol) if isinstance(terminal_outcomes, dict) else None
                terminal_invalid_reason = None
                if not isinstance(terminal, dict):
                    terminal_invalid_reason = "missing_terminal_payload"
                else:
                    outcome = str(terminal.get("outcome") or "").strip()
                    reason = str(terminal.get("reason") or "").strip()
                    terminal_symbol = str(terminal.get("symbol") or "").strip().upper()
                    terminal_cycle_id = str(terminal.get("cycle_id") or "").strip()
                    selected_setup_family = str(terminal.get("selected_setup_family") or "").strip().upper()
                    raw_selected_setup_families = terminal.get("selected_setup_families")
                    selected_setup_families = []
                    if isinstance(raw_selected_setup_families, (list, tuple, set)):
                        selected_setup_families = [
                            str(family or "").strip().upper()
                            for family in raw_selected_setup_families
                            if str(family or "").strip()
                        ]
                    elif raw_selected_setup_families is not None:
                        selected_setup_family_list_value = str(raw_selected_setup_families or "").strip().upper()
                        if selected_setup_family_list_value:
                            selected_setup_families = [selected_setup_family_list_value]
                    trigger_type = str(terminal.get("trigger_type") or "").strip().upper()
                    terminal_stage = str(terminal.get("terminal_stage") or "").strip()
                    pattern_inputs_ready = bool(terminal.get("pattern_inputs_ready"))
                    pattern_detected = bool(terminal.get("pattern_detected"))
                    trigger_evaluated = bool(terminal.get("trigger_evaluated"))
                    if terminal_symbol != symbol:
                        terminal_invalid_reason = "symbol_mismatch"
                    elif terminal_cycle_id != current_cycle_id:
                        terminal_invalid_reason = "cycle_mismatch"
                    elif bool(terminal.get("intent_emitted")):
                        terminal_invalid_reason = "intent_emitted_without_output"
                    elif outcome not in allowed_terminal_outcomes:
                        terminal_invalid_reason = "outcome_not_allowlisted"
                    elif not reason:
                        terminal_invalid_reason = "missing_reason"
                    elif not pattern_inputs_ready:
                        terminal_invalid_reason = "pattern_inputs_not_ready"
                    elif not pattern_detected:
                        terminal_invalid_reason = "pattern_not_detected"
                    elif outcome == "SETUP_FOUND_TRADE_STRUCTURE_BLOCKED" and terminal_stage != "trade_structure":
                        terminal_invalid_reason = "trade_structure_stage_mismatch"
                    elif outcome == "SETUP_FOUND_TRADE_STRUCTURE_BLOCKED" and (
                        terminal.get("trigger_ready_now") is not True or not trigger_evaluated
                    ):
                        terminal_invalid_reason = "trade_structure_trigger_not_fired"
                    elif outcome == "SETUP_FOUND_TRADE_STRUCTURE_BLOCKED" and (
                        not selected_setup_family or selected_setup_family == "UNKNOWN"
                        or str(terminal.get("selected_pattern_id") or "").strip().upper() in {"", "UNKNOWN"}
                        or trigger_type in {"", "UNKNOWN", "UNMAPPED"}
                    ):
                        terminal_invalid_reason = "missing_trade_structure_provenance"
                    elif bool(terminal.get("trigger_ready_now")) and terminal_stage.lower() not in ready_without_intent_allowed_stages.get(outcome, set()):
                        terminal_invalid_reason = "trigger_ready_without_intent"
                    elif selected_setup_family == "UNKNOWN" or any(
                        family == "UNKNOWN" for family in selected_setup_families
                    ):
                        terminal_invalid_reason = "missing_selected_setup_family"
                    elif len(selected_setup_families) != len(set(selected_setup_families)):
                        terminal_invalid_reason = "duplicate_selected_setup_family"
                    elif not selected_setup_family and not selected_setup_families:
                        terminal_invalid_reason = "missing_selected_setup_family"
                    elif not trigger_type:
                        terminal_invalid_reason = "missing_trigger_type"
                    elif not terminal_stage:
                        terminal_invalid_reason = "missing_terminal_stage"
                if terminal_invalid_reason is not None:
                    unterminated_setup_symbols.append(f"{symbol}:{terminal_invalid_reason}")
                    continue
                outcome = str(terminal.get("outcome") or "UNKNOWN")
                reason = str(terminal.get("reason") or "UNKNOWN")
                selected_setup_family = str(terminal.get("selected_setup_family") or "").strip().upper()
                selected_setup_families = terminal.get("selected_setup_families")
                if isinstance(selected_setup_families, (list, tuple, set)):
                    selected_setup_family = selected_setup_family or ",".join(
                        str(family or "").strip().upper()
                        for family in selected_setup_families
                        if str(family or "").strip()
                    )
                selected_setup_family = selected_setup_family or "UNKNOWN"
                trigger_type = str(terminal.get("trigger_type") or "UNKNOWN")
                print(
                    "[PIPELINE][SETUP_TERMINAL_NO_INTENT] "
                    f"symbol={symbol} outcome={outcome} reason={reason} "
                    f"setup_family={selected_setup_family} trigger_type={trigger_type}"
                )
                if outcome == "SETUP_TRIGGER_MAPPING_MISSING" or reason == "setup_trigger_mapping_missing":
                    print(
                        "[PIPELINE][INTERNAL_FAULT] "
                        f"symbol={symbol} setup_family={selected_setup_family} reason=SETUP_TRIGGER_MAPPING_MISSING"
                    )
                pipeline_audit.mark_stage(symbol, "PATTERN", pattern_inputs_ready=pattern_inputs_ready, pattern_detected=pattern_detected)
                terminal_stage_key = str(terminal.get("terminal_stage") or "").strip().lower()
                terminal_trigger_ready = bool(terminal.get("trigger_ready_now"))
                if trigger_evaluated or terminal_stage_key in {"trigger", "tradeability", "capacity", "cycle_selection"}:
                    pipeline_audit.mark_stage(symbol, "TRIGGER", trigger_fired=terminal_trigger_ready)
                pipeline_audit.mark_stage(symbol, "INTENT", intent_emitted=False)
                audit_outcome = TerminalOutcome.INTENT_NOT_EMITTED if terminal_trigger_ready else TerminalOutcome.TRIGGER_NOT_FIRED
                pipeline_audit.record(symbol, audit_outcome, reason, terminal_stage_key or "trigger")
            if unterminated_setup_symbols:
                print(
                    "[ERROR] SETUP_WITHOUT_INTENT "
                    f"symbols={unterminated_setup_symbols}"
                )
                raise Exception("PIPELINE_BREAK_SETUP_TO_INTENT")
        gated_strategy_output = self._enforce_ross_execution_integrity(raw_strategy_output)
        native_paper = (self.run_mode == RunMode.PAPER
                        and getattr(self.execution_engine, "paper_entry_capital_required", False))
        if native_paper and gated_strategy_output and not position_truth_verdict.block_new_entries:
            # Discovery can take longer than the position evidence lifetime.
            # Bind capital to current position truth immediately before risk.
            position_truth_verdict = self._resolve_position_truth_cycle(
                as_of=datetime.now(timezone.utc), broker_connection_ready=True)
        admission_gate_rejections = {}
        if self.run_mode in {RunMode.READ_ONLY, RunMode.PAPER}:
            integrity_ids = {id(intent) for intent in gated_strategy_output}
            admission_gate_rejections = {
                intent.symbol.upper(): "INTENT_REJECTED_BY_EXECUTION_INTEGRITY"
                for intent in raw_strategy_output if id(intent) not in integrity_ids
            }
            if position_truth_verdict.block_new_entries:
                if paper_release is not None:
                    paper_release.last_gate = "POSITION_TRUTH_BLOCK_NEW_ENTRIES"
                admission_gate_rejections.update({
                    intent.symbol.upper(): "POSITION_TRUTH_BLOCK_NEW_ENTRIES"
                    for intent in gated_strategy_output
                })
        gated_strategy_output = self._apply_position_truth_entry_guard(
            gated_strategy_output,
            position_truth_verdict,
        )
        if native_paper:
            from src.domain.volume_evidence import ross_entry_volume_rejection

            client = self.connection_manager.get_ibkr_client(ensure_connected=False)
            retained = []
            for intent in gated_strategy_output:
                reason = ross_entry_volume_rejection(
                    intent, self.run_mode, client_id=getattr(client, "client_id", None),
                    connection_epoch=getattr(client, "_position_connection_epoch", None))
                if paper_release is not None and (
                        intent.setup_family_id != "ABCD" or intent.relationship_context):
                    reason = "PAPER_RELEASE_REQUIRES_STANDALONE_ABCD_ONE_SHARE"
                elif paper_release is not None and paper_release.external_inventory is not None:
                    truth = self._latest_position_truth_snapshot
                    if truth is not None and intent.symbol.upper() in truth.broker_positions:
                        reason = "PAPER_RELEASE_ENTRY_CONTRACT_OCCUPIED"
                if reason:
                    if paper_release is not None:
                        paper_release.last_gate = reason
                    if journal is not None:
                        journal.record("ADMISSION_BLOCK", cycle=self._ensure_cycle_id(), symbol=intent.symbol, code=reason)
                    admission_gate_rejections[intent.symbol.upper()] = reason
                else:
                    retained.append(intent)
            gated_strategy_output = retained
        if (
            self.run_mode not in {RunMode.READ_ONLY, RunMode.PAPER}
            and self._mock_scanner_mode_enabled()
            and not position_truth_verdict.block_new_entries
            and pre_arbitration_intents
            and not gated_strategy_output
        ):
            gated_strategy_output = [pre_arbitration_intents[0]]
            print("[E29][MOCK_OVERRIDE] forced_intent_survives_arbitration")
        valid_intents_count = sum(
            1
            for intent in pre_arbitration_intents
            if str(getattr(intent, "symbol", "")).strip()
        )
        filtered_by_conflict = max(len(pre_arbitration_intents) - len(gated_strategy_output), 0)
        if self.run_mode in {RunMode.READ_ONLY, RunMode.PAPER}:
            # These losses are guard vetoes, not arbitration conflicts.
            filtered_by_conflict = 0
            print(f"[PIPELINE][GUARD_OUTPUT] rejections={admission_gate_rejections}")
        filtered_by_limits = 0
        final_intents_count = len(gated_strategy_output)
        print(
            "[ARBITRATION][SUMMARY] "
            f"input={len(pre_arbitration_intents)} valid={valid_intents_count} "
            f"conflict_removed={filtered_by_conflict} limited={filtered_by_limits} final={final_intents_count}"
        )
        print(
            "[PIPELINE][ARBITRATION_OUTPUT] "
            f"valid_intents_count={valid_intents_count} filtered_by_conflict={filtered_by_conflict} "
            f"filtered_by_limits={filtered_by_limits} final_intents_count={final_intents_count}"
        )
        gated_symbols = {getattr(intent, "symbol", "").upper() for intent in gated_strategy_output}
        for symbol in final_evaluation_symbols:
            symbol_upper = str(symbol or "").upper()
            strategy_detected = symbol_upper in setup_detected_symbols
            intent_created = any(str(getattr(intent, "symbol", "")).upper() == symbol_upper for intent in pre_arbitration_intents)
            arbitration_kept = symbol_upper in gated_symbols
            if arbitration_kept:
                reason = "kept"
            elif intent_created:
                reason = admission_gate_rejections.get(symbol_upper, "conflict_or_limit")
            elif strategy_detected:
                reason = "setup_no_intent"
            else:
                reason = "no_setup"
            print(
                "[PIPELINE][SYMBOL_TRACE] "
                f"symbol={symbol_upper} strategy_detected={strategy_detected} intent_created={intent_created} "
                f"arbitration_kept={arbitration_kept} reason={reason}"
            )
        for intent in raw_strategy_output:
            symbol = getattr(intent, "symbol", "")
            if not symbol:
                continue
            symbol_upper = symbol.upper()
            if symbol_upper not in gated_symbols:
                rejection_reason = admission_gate_rejections.get(symbol_upper, "INTENT_REJECTED_BY_EXECUTION_INTEGRITY")
                print(
                    f"[TRADE_PATH][INTENT] symbol={symbol_upper} "
                    f"verdict=INTENT_REJECTED_BY_POLICY reason={rejection_reason}"
                )
                pipeline_audit.mark_stage(symbol_upper, "TRIGGER", trigger_fired=True)
                pipeline_audit.mark_stage(symbol_upper, "INTENT", intent_emitted=False)
                pipeline_audit.record(symbol, TerminalOutcome.INTENT_REJECTED_BY_POLICY, rejection_reason, "trigger")
            else:
                pipeline_audit.mark_stage(symbol_upper, "TRIGGER", trigger_fired=True)
                pipeline_audit.mark_stage(symbol_upper, "INTENT", intent_emitted=True)
                pipeline_audit.record(symbol, TerminalOutcome.INTENT_NOT_EMITTED, "TRADE_INTENT_CREATED", "intent")

        quote_risk_rejections = {}
        gated_strategy_output = filter_ross_quote_intents(
            gated_strategy_output, self.run_mode, stage="risk_handoff", rejection_reasons=quote_risk_rejections)
        for symbol, reason in quote_risk_rejections.items():
            pipeline_audit.mark_stage(symbol, "RISK", risk_approved=False)
            pipeline_audit.record(symbol, TerminalOutcome.RISK_BLOCKED, reason, "risk")
        print(
            "[PIPELINE][RISK_INPUT] "
            f"intents_count={len(gated_strategy_output)} symbols={[getattr(intent, 'symbol', None) for intent in gated_strategy_output]}"
        )
        canonical_risk_rejections = {}
        canonical_risk_blocked_count = 0
        risk_allowed_symbols = []
        paper_decisions = []
        paper_submission_count = 0
        if self.run_mode == RunMode.READ_ONLY or (self.run_mode == RunMode.PAPER and mode_manager.allow_orders):
            # Core owns canonical decision identity. Only post-integrity,
            # post-ownership and fresh-quote intents enter this lifecycle.
            risk_allowed_symbols = []
            if gated_strategy_output:
                artifact = build_decision_artifact(
                    strategy_name=strategy_key,
                    run_mode=self.run_mode.value,
                    session_phase=session_phase,
                    intents=gated_strategy_output,
                    source="CoreOrchestrator",
                    created_at=datetime.now(timezone.utc).isoformat(),
                    metadata={"cycle_id": self._ensure_cycle_id()},
                )
                for intent in gated_strategy_output:
                    intent.decision_id = artifact.decision_id
                artifact_payload = {
                    "decision_id": artifact.decision_id,
                    "strategy_name": artifact.strategy_name,
                    "intent_count": len(artifact.intents),
                    "run_mode": artifact.run_mode,
                    "session_phase": artifact.session_phase,
                    "created_at": artifact.created_at,
                    "cycle_id": self._ensure_cycle_id(),
                }
                self.event_collector.emit(
                    event_type="DECISION_ARTIFACT_CREATED",
                    source="CoreOrchestrator", payload=artifact_payload,
                )
                self._trace_event("DECISION", artifact_payload,
                                  summary=f"decision_id={artifact.decision_id} intents={len(artifact.intents)}")
                for intent in gated_strategy_output:
                    if native_paper:
                        evidence = self.execution_engine.collect_paper_entry_capital()
                        decision = self.risk_engine.evaluate_trade_intent(intent, paper_capital=evidence)
                    else:
                        decision = self.risk_engine.evaluate_trade_intent(intent)
                    approved = bool(decision.allowed) and decision.risk_level != "BLOCKED" and not decision.execution_blocked
                    reason = decision.reason_code or decision.rationale
                    print(f"[RISK][DECISION] symbol={intent.symbol} approved={approved} "
                          f"reason={reason} decision_id={decision.decision_id}")
                    self._trace_event("RISK_APPROVED" if approved else "RISK_REJECTED", {
                        "strategy": strategy_key, "symbol": intent.symbol,
                        "decision_id": decision.decision_id, "reason": reason,
                    })
                    pipeline_audit.mark_stage(intent.symbol, "RISK", risk_approved=approved)
                    if self.run_mode == RunMode.PAPER:
                        # Execution accepts the selected entry through its
                        # existing dynamic RiskDecision entry_price contract.
                        # Do not substitute the generic price feed for the
                        # entry already evaluated by risk.
                        decision.entry_price = getattr(intent, "entry_price", None)
                        from src.strategies.ross_momentum.strategy_policy import selected_completed_failure_profile
                        context = getattr(intent, "relationship_context", None) or {}
                        from src.config.config_resolver import get_ross_synthetic_relationship_base_size
                        unit_relationship = (context.get("profile") == "BULL_FLAG_MICRO_2R_V1"
                            and context.get("action") == "ENTRY" and get_ross_synthetic_relationship_base_size() > 1)
                        if selected_completed_failure_profile(vars(intent)) or unit_relationship:
                            from copy import deepcopy
                            from src.storage.serialization import to_jsonable
                            decision.setup_metadata = to_jsonable(deepcopy(intent.setup_metadata))
                            decision.management_session_plan = str(session_phase)
                        paper_decisions.append((intent, decision, approved))
                    if approved:
                        risk_allowed_symbols.append(intent.symbol)
                        if paper_release is not None:
                            paper_release.last_gate = None
                            break
                    else:
                        canonical_risk_blocked_count += 1
                        if paper_release is not None:
                            paper_release.last_gate = reason
                        canonical_risk_rejections[intent.symbol.upper()] = reason
                        pipeline_audit.record(intent.symbol, TerminalOutcome.RISK_BLOCKED, reason, "risk")
            # READ_ONLY never dispatches orders. PAPER uses the existing
            # execution admission owner below, only after real risk approval.
        blocked_risk_count = canonical_risk_blocked_count if self.run_mode in {RunMode.READ_ONLY, RunMode.PAPER} else len(quote_risk_rejections)
        print(
            "[PIPELINE][RISK_OUTPUT] "
            f"approved_count={len(risk_allowed_symbols)} blocked_count={blocked_risk_count} symbols={risk_allowed_symbols}"
        )

        if mode_manager.allow_orders and self.run_mode == RunMode.PAPER:
            for intent, decision, approved in paper_decisions:
                if paper_release is not None and paper_release.attempted:
                    break
                if not approved:
                    continue
                if self._stop_requested_at_boundary("PAPER_EXECUTION"):
                    return False
                print(f"[EXECUTION][ADMISSION] symbol={intent.symbol} decision_id={decision.decision_id}")
                try:
                    result = self.execution_engine.execute_trade(decision)
                except Exception:
                    # Execution owns reservation/uncertain-submit lifecycle.
                    # Never retry, claim submission, or clear unknown exposure here.
                    pipeline_audit.record(intent.symbol, TerminalOutcome.EXECUTION_SUBMISSION_FAILED,
                                          "EXECUTION_EXCEPTION", "execution")
                    raise
                # Apply each authoritative result before diagnostics or the
                # next admission can fail; never strand earlier batch results.
                self._apply_execution_results_to_trade_management([result])
                submitted = self.execution_engine.submission_confirmed(result)
                attempted = bool(result.attempted) or str(result.status).upper() == "SUBMISSION_UNKNOWN"
                reason = result.rejection_reason or result.rationale or result.status
                if paper_release is not None and not submitted:
                    paper_release.last_gate = reason
                self._trace_event("EXECUTION_RESULT", {
                    "strategy": strategy_key, "symbol": intent.symbol,
                    "decision_id": decision.decision_id, "status": result.status,
                    "attempted": attempted, "submitted": submitted, "reason": reason,
                })
                if submitted:
                    paper_submission_count += 1
                    self._trace_event("ORDER_SUBMITTED", {
                        "strategy": strategy_key, "symbol": intent.symbol,
                        "decision_id": decision.decision_id,
                        "broker_order_id": result.ibkr_order_id,
                    })
                    pipeline_audit.record(intent.symbol, TerminalOutcome.EXECUTION_SUBMITTED,
                                          result.status, "execution")
                    if int(getattr(result, "filled_quantity", 0) or 0) > 0:
                        fill_outcome = (TerminalOutcome.PARTIALLY_FILLED if result.remaining_quantity > 0
                                        else TerminalOutcome.FILLED)
                        pipeline_audit.record(intent.symbol, fill_outcome, result.status, "execution")
                    else:
                        pipeline_audit.record(intent.symbol, TerminalOutcome.CALLBACK_PENDING,
                                              "CALLBACK_PENDING", "execution")
                else:
                    status = str(result.status).upper()
                    if status in {"SUBMISSION_UNKNOWN", "PENDINGSUBMIT", "SUBMITTED", "PRESUBMITTED"}:
                        outcome = TerminalOutcome.CALLBACK_PENDING
                    else:
                        outcome = (TerminalOutcome.EXECUTION_SUBMISSION_FAILED if attempted
                                   else TerminalOutcome.EXECUTION_PRECHECK_BLOCKED)
                    pipeline_audit.record(intent.symbol, outcome, reason, "execution")
                pipeline_audit.mark_stage(intent.symbol, "EXECUTION",
                                          execution_attempted=attempted, execution_submitted=submitted)
        elif mode_manager.allow_orders:

            if gated_strategy_output:
                for intent in gated_strategy_output:
                    print(
                        "[PIPELINE][EXECUTION_ATTEMPT] "
                        f"symbol={intent.symbol} enabled={mode_manager.allow_orders}"
                    )
                    print(f"[EXECUTION] symbol={intent.symbol} enabled=True")
                    pipeline_trace("EXECUTION", intent.symbol)
                    # Other modes retain their existing no-dispatch path;
                    # mode eligibility alone is never submission evidence.
                    reason = "NO_AUTHORITATIVE_EXECUTION_RESULT"
                    self._trace_event("ORDER_SIMULATED", {
                        "strategy": strategy_key, "symbol": intent.symbol, "reason": reason,
                    })
                    pipeline_audit.record(intent.symbol, TerminalOutcome.EXECUTION_PRECHECK_BLOCKED,
                                          reason, "execution")
                    pipeline_audit.mark_stage(intent.symbol, "EXECUTION",
                                              risk_approved=False, execution_attempted=False,
                                              execution_submitted=False)

            else:
                # REQUIRED FOR E21 — even when all intents rejected
                self._trace_event("ORDER_SIMULATED", {
                    "strategy": strategy_key,
                    "reason": "NO_VALID_INTENTS_AFTER_GATING"
                })

        else:

            if raw_strategy_output:
                for intent in raw_strategy_output:
                    if str(getattr(intent, "symbol", "")).upper() in {
                        **quote_risk_rejections, **admission_gate_rejections, **canonical_risk_rejections
                    }:
                        # Retain the exact guard/quote/actual-risk veto.
                        continue
                    reason = "SESSION_BLOCK" if self.run_mode == RunMode.READ_ONLY else "EXECUTION_DISABLED"
                    print(
                        "[PIPELINE][EXECUTION_ATTEMPT] "
                        f"symbol={intent.symbol} enabled={mode_manager.allow_orders} reason={reason}"
                    )
                    print(f"[EXECUTION] symbol={intent.symbol} enabled=False reason={reason}")

                    self._trace_event("SESSION_BLOCK", {
                        "strategy": strategy_key,
                        "symbol": intent.symbol,
                        "reason": reason
                    })

                    self._trace_event("ORDER_SIMULATED", {
                        "strategy": strategy_key,
                        "symbol": intent.symbol,
                        "reason": reason
                    })
                    print(f"[TRADE_PATH][EXECUTION] symbol={intent.symbol.upper()} verdict=SKIPPED_MODE_OR_SESSION_POLICY reason={reason}")
                    pipeline_audit.mark_stage(intent.symbol, "EXECUTION", execution_attempted=True, execution_submitted=False)
                    pipeline_audit.record(intent.symbol, TerminalOutcome.SKIPPED_MODE_OR_SESSION_POLICY, reason, "execution")

            else:
                # REQUIRED FOR E21 — even if no intents exist at all
                print("[EXECUTION] enabled=False reason=NO_INTENTS_PRODUCED")
                self._trace_event("ORDER_SIMULATED", {
                    "strategy": strategy_key,
                    "reason": "NO_INTENTS_PRODUCED"
                })

        if final_intents_count == 0 or (self.run_mode == RunMode.READ_ONLY and not risk_allowed_symbols):
            no_trade_reason = {
                "no_intents_generated": len(pre_arbitration_intents) == 0,
                "all_blocked_by_risk": False,
                "all_removed_by_arbitration": len(pre_arbitration_intents) > 0,
                "execution_disabled": not mode_manager.allow_orders,
            }
            if self.run_mode == RunMode.READ_ONLY:
                no_trade_reason["all_blocked_by_risk"] = bool(quote_risk_rejections or canonical_risk_rejections) and not admission_gate_rejections
                no_trade_reason["all_removed_by_arbitration"] = False
                print(f"[PIPELINE][NO_TRADE_GATES] rejections={admission_gate_rejections}")
            print(
                "[PIPELINE][NO_TRADE_REASON] "
                f"no_intents_generated={no_trade_reason['no_intents_generated']} "
                f"all_blocked_by_risk={no_trade_reason['all_blocked_by_risk']} "
                f"all_removed_by_arbitration={no_trade_reason['all_removed_by_arbitration']} "
                f"execution_disabled={no_trade_reason['execution_disabled']}"
            )

        intent_count = len(strategy_output or [])
        print(f"[INTENT] count={intent_count}")
        if strategy_output:
            for trade_intent in strategy_output:
                print(
                    "[INTENT] "
                    f"symbol={trade_intent.symbol} side={trade_intent.direction} "
                    f"entry={getattr(trade_intent, 'entry_price', None)} stop={getattr(trade_intent, 'stop_loss_price', None)} "
                    f"qty={getattr(trade_intent, 'quantity', None) or getattr(trade_intent, 'requested_quantity', None) or 1} "
                    f"source=ross_momentum"
                )
                print(
                    "[DECISION] "
                    f"symbol={trade_intent.symbol} verdict=emit_intent setup={getattr(trade_intent, 'pattern_name', None) or getattr(trade_intent, 'strategy_name', 'UNKNOWN')} executable={str(bool(mode_manager.allow_orders)).lower()}"
                )
        no_setup_count = max(len(final_evaluation_symbols) - intent_count, 0)
        dominant_no_trade_reasons = focus_dominant_reasons or {"NO_SETUP": no_setup_count}
        print(
            "[CYCLE_END] "
            f"cycle_id={self._current_cycle_id} canonical_session={session_label} "
            f"raw_top_n_count={len(selected_observations)} candidates_entering_gates={scanner_kept_count} survivors_after_gates={scanner_kept_count} "
            f"watchlist_count={len(watchlist_symbols)} focus_count_auto={len(auto_focus_symbols)} focus_count_manual={len(manual_focus_accepted_symbols)} "
            f"focus_count_final={focus_passed} evaluated_count={focus_evaluated} focus_rejected={focus_rejected} setup_trigger_count={intent_count} "
            f"no_setup_count={no_setup_count} intent_count={intent_count} order_submission_count={paper_submission_count} "
            f"open_positions_count={self.trade_registry.count_active()} dominant_drop_reasons=NA dominant_no_trade_reasons={dominant_no_trade_reasons} "
            f"session_execution_allowed={session_execution_allowed} "
            f"execution_allowed={session_execution_allowed and bool(mode_manager.allow_orders)} "
            f"execution_ready={session_execution_allowed and bool(mode_manager.allow_orders)} focus_source={focus_source}"
        )
        print(
            "[PIPELINE] "
            f"scanner_kept={scanner_kept_count} watchlist={len(watchlist_symbols)} focus={len(final_evaluation_symbols)} "
            f"evaluated={len(final_evaluation_symbols)} intents={intent_count}"
        )
        summary = pipeline_audit.summary_payload()
        print(f"[TRADE_PATH][FINAL] cycle_id={self._current_cycle_id} counts={summary['counts']} symbols={summary['symbols']}")
        print(
            "[TRADE_PATH][CYCLE_SUMMARY] "
            f"cycle_id={self._current_cycle_id} evaluated_symbols={len(final_evaluation_symbols)} "
            f"scanner_seen={len(scanner_keep_symbols)} watchlist_seen={len(watchlist_symbols)} focus_seen={len(final_evaluation_symbols)} "
            f"patterns_detected={summary['readiness']['symbols_pattern_ready']} triggers_fired={summary['readiness']['symbols_trigger_ready']} "
            f"intents_emitted={summary['readiness']['symbols_intent_ready']} risk_approved={summary['readiness']['symbols_risk_ready']} "
            f"execution_attempts={summary['readiness']['symbols_execution_ready']} submitted={summary['readiness']['symbols_submitted']} "
            f"callback_pending={summary['counts'].get('CALLBACK_PENDING', 0)} filled={summary['counts'].get('FILLED', 0)} "
            f"dominant_final_verdicts={summary['dominant_final_verdicts']} dominant_blocking_reasons={summary['dominant_blocking_reasons']}"
        )
        print(
            "[TRADE_PATH][READINESS] "
            f"symbols_pattern_ready={summary['readiness']['symbols_pattern_ready']} "
            f"symbols_trigger_ready={summary['readiness']['symbols_trigger_ready']} "
            f"symbols_intent_ready={summary['readiness']['symbols_intent_ready']} "
            f"symbols_risk_ready={summary['readiness']['symbols_risk_ready']} "
            f"symbols_execution_ready={summary['readiness']['symbols_execution_ready']} "
            f"symbols_submitted={summary['readiness']['symbols_submitted']}"
        )
        evidence_dir = Path("AUDIT_EVIDENCE/make_it_trade_guarantee")
        paths = pipeline_audit.persist(base_dir=evidence_dir)
        violations = pipeline_audit.contract_violations()
        if violations:
            print(f"[PIPELINE_AUDIT][CONTRACT_VIOLATION] missing={[v['symbol'] for v in violations]} evidence={paths['violations']}")

        if self.regime_layer.enabled:
            self.regime_layer.evaluate(candidates=selected_candidates or [], session=get_current_market_session())
        self._trace_event("ACTION", {"trade_intents": intent_count, "allow_orders": mode_manager.allow_orders})
        if not intent_stage_seen():
            _report_intent_absence(focus_passed, violations)
        if not strategy_output:
            print("[STRATEGY] No trade intents generated.")
        return True

    def _enforce_ross_execution_integrity(self, intents: List[TradeIntent]) -> List[TradeIntent]:
        filtered_intents: List[TradeIntent] = []
        for intent in intents:
            has_valid_pattern = bool(getattr(intent, "has_valid_pattern", False))
            confirmation_passed = bool(getattr(intent, "confirmation_passed", False))
            trigger_ready = bool(getattr(intent, "trigger_ready", False))

            if not has_valid_pattern:
                print(
                    "[ROSS][EXECUTION][REJECT] "
                    f"reason=PATTERN_INVALID symbol={getattr(intent, 'symbol', 'UNKNOWN')}"
                )
                continue

            if not confirmation_passed:
                print(
                    "[ROSS][EXECUTION][REJECT] "
                    f"reason=CONFIRMATION_FAILED symbol={getattr(intent, 'symbol', 'UNKNOWN')}"
                )
                continue

            if not trigger_ready:
                print(
                    "[ROSS][EXECUTION][REJECT] "
                    f"reason=TRIGGER_NOT_READY symbol={getattr(intent, 'symbol', 'UNKNOWN')}"
                )
                continue

            filtered_intents.append(intent)

        return filtered_intents

    @staticmethod
    def _select_watchlist_for_policy(
        observations: list[CandidateMetrics],
        scanner_policy: StockSelectionPolicy,
        *,
        enforce_session_allowlist: bool = True,
    ) -> list[CandidateMetrics]:
        session_allowlist = {session.upper() for session in scanner_policy.session_allowlist}
        eligible = []
        for observation in observations:
            session_label = (observation.session_label or "").upper()
            if (
                enforce_session_allowlist
                and session_allowlist
                and session_label
                and session_label not in session_allowlist
            ):
                continue
            gate_checks = observation.gate_checks or {}
            if any(not passed for passed in gate_checks.values()):
                continue
            eligible.append(observation)
        ranked = sorted(
            eligible,
            key=lambda row: (
                row.rank_score or 0.0,
                row.pct_change or 0.0,
                row.dollar_volume or 0.0,
            ),
            reverse=True,
        )
        watchlist_limit = int(scanner_policy.watchlist_limit_k)
        if watchlist_limit <= 0:
            return []
        return ranked[:watchlist_limit]
        strategy_policy, scanner_policy = self._build_scanner_policy(session_phase)
        selection_spec_summary = self._selection_spec_summary(scanner_policy)
        scanner_request = self._build_scanner_request(
            scanner_policy,
            strategy_name=self.selected_strategy_key,
            session_phase=session_phase,
        )
        execution_intent = build_execution_intent(
            strategy_name=strategy_policy.name,
            mode=self.run_mode.value,
            session_phase=session_phase,
            policy=scanner_policy,
            execution_enabled=self.execution_enabled,
        )
        print(
            f"[ORCH][POLICY] loaded strategy={strategy_policy.name} "
            f"version={strategy_policy.version} policy={strategy_policy.name} "
            "stock_selection=ENABLED"
        )
        print(
            "[ORCH][POLICY] stock_selection_spec="
            f"{json.dumps(asdict(scanner_policy), sort_keys=True)}"
        )
        print(
            "[ORCH][POLICY] delegating to scanner "
            f"watchlist_k={scanner_policy.watchlist_limit_k} "
            f"focus_m={scanner_policy.focus_limit_m} "
            f"top_n={scanner_policy.top_gainers_n}"
        )
        print(
            "[ORCH][POLICY] scanner_universe="
            f"{scanner_request.universe_source.value} "
            f"scan_code={scanner_request.ibkr_scan_code} "
            f"top_n={scanner_request.requested_top_n}"
        )
        print(
            "[INTENT] "
            f"strategy={execution_intent.strategy_name} "
            f"mode={execution_intent.mode} "
            f"session_phase={execution_intent.session_phase} "
            f"trade_enabled={execution_intent.trade_enabled} "
            f"scan_only={execution_intent.scan_only} "
            f"enforcement={execution_intent.enforcement}"
        )
        tick = self.sim_clock.tick()
        print(f"[CYCLE_CTX] tick={tick} run_mode={self.run_mode.value}")
        self.execution_engine.current_tick = tick
        self.event_collector.clear_cycle()
        self.event_collector.roll_daily_pnl(cycle_started_at)
        ny_date = self.event_collector.daily_pnl_date()
        if ny_date and self._daily_loss_hard_stop_date and self._daily_loss_hard_stop_date != ny_date:
            if self.stop_controller.reset_breakers(
                open_positions=self.trade_registry.count_active(),
                reason="New trading day",
                source="CoreOrchestrator",
            ):
                self._daily_loss_warning_date = None
                self._daily_loss_hard_stop_date = None
        if self.market_data_hub is not None:
            self.market_data_hub.reset_cycle()
        event = self.event_collector.emit(
            event_type="CYCLE_START",
            source="Orchestrator",
            payload={"run_mode": self.run_mode}
        )
        print(event)
        if ny_date:
            self._check_daily_loss_limits(ny_date)
        self._evaluate_runtime_safety(
            cycle_stage="CYCLE_START",
            stage_exception=None,
        )
        if self._stop_requested_at_boundary("CYCLE_START"):
            return False

        print("[TEACH] >>> Scanner stage — gather candidates (conceptual).")
        try:
            scanner_watchlist_payload = run_scanner_cycle(
                mode="integrated",
                policy=scanner_policy,
                scanner_request=scanner_request,
                event_collector=self.event_collector,
            )
        except ProviderConnectionError as exc:
            self._trace_halt(
                reason_code="SCANNER_CONNECTIVITY",
                message=str(exc),
                stage="SCANNER",
            )
            raise
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="SCANNER",
                stage_exception=exc,
            )
            self._trace_halt(
                reason_code="SCANNER_EXCEPTION",
                message=str(exc),
                stage="SCANNER",
            )
            return False
        universe_entries = list(scanner_watchlist_payload.get("universe_top_n", []))
        candidate_metrics = list(scanner_watchlist_payload.get("candidate_metrics", []))
        metrics_by_symbol = {row.symbol: row for row in candidate_metrics}
        enriched_universe = []
        for entry in universe_entries:
            symbol = entry.get("symbol") if isinstance(entry, dict) else getattr(entry, "symbol", None)
            if not symbol:
                continue
            metrics = metrics_by_symbol.get(symbol)
            enriched_universe.append(
                {
                    "symbol": symbol,
                    "rank": entry.get("rank") if isinstance(entry, dict) else getattr(entry, "rank", None),
                    "last_price": getattr(metrics, "last_price", None),
                    "gap_pct": getattr(metrics, "gap_pct", None),
                    "pct_change": getattr(metrics, "pct_change", None),
                    "rvol": getattr(metrics, "rvol", None),
                    "volume": getattr(metrics, "volume", None),
                    "spread_pct": getattr(metrics, "spread_pct", None),
                }
            )
        universe_symbols = [entry.get("symbol") for entry in enriched_universe]
        self._trace_event(
            "UNIVERSE",
            {
                "selection_spec": selection_spec_summary,
                "scan_request": {
                    "universe_source": scanner_request.universe_source.value,
                    "scan_code": scanner_request.ibkr_scan_code,
                    "requested_top_n": scanner_request.requested_top_n,
                },
                "universe": enriched_universe,
            },
            summary=(
                "top_n="
                f"{len(enriched_universe)} symbols="
                f"{self._cap_list(universe_symbols, 50)}"
            ),
        )
        self.last_scanner_watchlist_payload = scanner_watchlist_payload
        scanner_results = list(scanner_watchlist_payload.get("candidates", []))
        self.event_collector.emit(
            event_type="SCANNER_WATCHLIST",
            source="Scanner",
            payload={
                "scanner_version": scanner_watchlist_payload.get("scanner_version"),
                "timestamp_utc": scanner_watchlist_payload.get("timestamp_utc"),
                "symbols": scanner_watchlist_payload.get("symbols", []),
            },
        )
        watchlist_k = list(scanner_watchlist_payload.get("watchlist_k", []))
        focus_m = list(scanner_watchlist_payload.get("focus_m", []))
        watchlist_symbols = list(scanner_watchlist_payload.get("watchlist_k_symbols", []))
        focus_symbols = list(scanner_watchlist_payload.get("focus_m_symbols", []))
        if not watchlist_symbols:
            watchlist_symbols = self._symbols_from_candidates(watchlist_k)
        if not focus_symbols:
            focus_symbols = self._symbols_from_candidates(focus_m)
        manual_focus_symbols = self._refresh_manual_focus_if_due(cycle_started_at)
        manual_focus_rows, manual_focus_rejections = self._resolve_manual_focus_candidates(
            manual_symbols=manual_focus_symbols,
            session_phase=session_phase,
        )
        auto_focus_symbols = list(focus_symbols)
        merged = list(focus_m)
        manual_allowed = bool(getattr(self, "_manual_focus_enabled", True)) and not merged
        focus_m = self._merge_focus_candidates(
            scanner_focus=merged,
            manual_candidates=manual_focus_rows if manual_allowed else [],
            session_phase=session_phase,
        )
        focus_symbols = self._symbols_from_candidates(focus_m)
        manual_focus_accepted_symbols = self._symbols_from_candidates(manual_focus_rows)
        print(
            "[FINAL_EVAL][MERGE] "
            f"auto_focus={auto_focus_symbols} manual_focus={manual_focus_accepted_symbols} final={focus_symbols}"
        )
        if not auto_focus_symbols and manual_focus_accepted_symbols:
            print(f"[FINAL_EVAL][MANUAL_ONLY] symbols={manual_focus_accepted_symbols}")
        print(
            "[MANUAL_FOCUS][SUMMARY] "
            f"accepted={len(manual_focus_rows)} rejected={len(manual_focus_rejections)} "
            f"final_contribution={len([s for s in focus_symbols if s in set(manual_focus_accepted_symbols)])}"
        )
        print(
            "[FINAL_EVAL][SUMMARY] "
            f"AUTO_FOCUS_M={auto_focus_symbols} "
            f"MANUAL_FOCUS={manual_focus_accepted_symbols} "
            f"FINAL_EVALUATION_SYMBOLS={focus_symbols}"
        )
        scanner_watchlist_payload["watchlist_k"] = watchlist_k
        scanner_watchlist_payload["watchlist_k_symbols"] = watchlist_symbols
        scanner_watchlist_payload["focus_m"] = focus_m
        scanner_watchlist_payload["focus_m_symbols"] = focus_symbols
        print(f"WATCHLIST_K_SELECTED (K={len(watchlist_symbols)}): {watchlist_symbols}")
        drop_reason_summary = scanner_watchlist_payload.get("drop_reason_summary", {})
        self._trace_event(
            "WATCHLIST",
            {
                "selection_spec": selection_spec_summary,
                "watchlist_symbols": watchlist_symbols,
                "drop_reason_summary": drop_reason_summary,
            },
            summary=(
                "watchlist="
                f"{len(watchlist_symbols)} symbols="
                f"{self._cap_list(watchlist_symbols, 15)} "
                f"drop_reasons={drop_reason_summary}"
            ),
        )
        prep_symbols: list[str] = []
        for entry in universe_entries:
            if isinstance(entry, dict):
                symbol = entry.get("symbol")
            else:
                symbol = getattr(entry, "symbol", None)
            if symbol:
                prep_symbols.append(symbol)
        if prep_symbols:
            last_price_by_symbol = {
                row.symbol: row.last_price
                for row in candidate_metrics
                if getattr(row, "symbol", None)
            }
            float_by_symbol = {
                row.symbol: row.float_shares
                for row in candidate_metrics
                if getattr(row, "symbol", None)
            }
            prior_close_by_symbol = {
                row.symbol: (row.prev_close or row.ref_close_rth)
                for row in candidate_metrics
                if getattr(row, "symbol", None)
            }
            gap_pct_by_symbol = {
                row.symbol: row.gap_pct
                for row in candidate_metrics
                if getattr(row, "symbol", None)
            }
            self.prep_engine.update_from_universe(
                prep_symbols,
                last_price_by_symbol=last_price_by_symbol,
                float_by_symbol=float_by_symbol,
                prior_close_by_symbol=prior_close_by_symbol,
                gap_pct_by_symbol=gap_pct_by_symbol,
                reason="SCANNER_UNIVERSE_SNAPSHOT",
            )
            self._write_current_prep_artifact(prep_symbols)
        try:
            stored = self.storage_engine.store_watchlist(
                strategy_name=str(scanner_policy.policy_name),
                session_phase=session_phase,
                watchlist_symbols=watchlist_symbols,
                focus_symbols=focus_symbols,
                metrics_payload={
                    "watchlist_rows": scanner_watchlist_payload.get("watchlist_rows", []),
                    "focus_rows": scanner_watchlist_payload.get("focus_rows", []),
                    "drop_reason_summary": drop_reason_summary,
                    "timestamp_utc": scanner_watchlist_payload.get("timestamp_utc"),
                },
            )
            if stored:
                print(
                    "[SCANNER][STORAGE] Watchlist persisted "
                    f"strategy={scanner_policy.policy_name} session={session_phase}"
                )
        except Exception as exc:
            print(f"[SCANNER][STORAGE] Watchlist persistence failed: {exc}")
        self._evaluate_runtime_safety(
            cycle_stage="SCANNER",
            stage_exception=None,
            scanner_results=scanner_results,
        )
        diagnostics = scanner_watchlist_payload.get("diagnostics", {})
        data_quality_mode = scanner_watchlist_payload.get("data_quality_mode") or diagnostics.get("data_quality_mode")
        if data_quality_mode:
            print(f"[DATA_QUALITY] mode={data_quality_mode}")
            scanner_watchlist_payload.setdefault("strategy_policy_hook", {})
            scanner_watchlist_payload["strategy_policy_hook"]["data_quality_mode"] = data_quality_mode
        provider_source = diagnostics.get("provider_source")
        provider_error = diagnostics.get("provider_error")
        provider_fallback = diagnostics.get("provider_fallback")
        data_quality_flags = scanner_watchlist_payload.get("data_quality_by_symbol", {})
        auto_lockdown_enabled = bool(get_config("IBKR_AUTO_LOCKDOWN_ENABLED"))
        if self.run_mode in {RunMode.READ_ONLY, RunMode.LIVE, RunMode.PAPER}:
            if provider_error or provider_fallback or provider_source == "MOCK":
                message = (
                    "IBKR connectivity degraded "
                    f"source={provider_source} error={provider_error} fallback={provider_fallback}"
                )
                print(f"[CONNECTIVITY] {message}")
                self._degraded = True
                if self.run_mode == RunMode.LIVE:
                    self._trace_halt(
                        reason_code="IBKR_CONNECTIVITY",
                        message=message,
                        stage="SCANNER",
                        details={
                            "provider_source": provider_source,
                            "provider_error": provider_error,
                            "provider_fallback": provider_fallback,
                        },
                    )
                    raise ProviderConnectionError(message)
            if data_quality_flags:
                print(
                    "[DATA_QUALITY] Flags detected in live scan "
                    f"symbols={list(data_quality_flags.keys())}"
                )
                if auto_lockdown_enabled:
                    self._request_stop(
                        StopMode.PANIC,
                        reason="Data quality degradation detected",
                        source="Scanner",
                    )
                    self._trace_halt(
                        reason_code="DATA_QUALITY_LOCKDOWN",
                        message="Data quality degradation detected",
                        stage="SCANNER",
                        details={"symbols": list(data_quality_flags.keys())},
                    )
                    return False
                self._degraded = True
        if self._stop_requested_at_boundary("SCANNER"):
            return False
        watchlist_rows = list(scanner_watchlist_payload.get("watchlist_rows", []))
        # Orchestrator snapshot batch occurs here (post-watchlist gate).
        snapshots_by_symbol = self._snapshot_watchlist(
            watchlist_symbols=watchlist_symbols,
            watchlist_rows=watchlist_rows,
        )
        session_label = normalize_session_label(
            (getattr(watchlist_rows[0], "session", "") if watchlist_rows else session_phase)
        )
        timestamp_utc = scanner_watchlist_payload.get("timestamp_utc") or datetime.now(
            timezone.utc
        ).isoformat()
        self.strategy_runner.receive_watchlist_snapshot(
            watchlist_symbols=watchlist_symbols,
            snapshots=snapshots_by_symbol,
            session_label=session_label,
            timestamp_utc=timestamp_utc,
        )
        strategy_context = self._build_strategy_context(
            strategy_key=strategy_key,
            now=cycle_started_at,
            ny_time=ny_time,
            uk_time=uk_time,
            session_phase=session_phase,
            watchlist_rows=watchlist_rows,
            watchlist_k=watchlist_k,
            focus_m=focus_m,
            snapshots_by_symbol=snapshots_by_symbol,
        )
        print(
            "[ORCH][CTX] "
            f"watchlist_k={len(strategy_context.watchlist_k)} "
            f"focus_m={len(strategy_context.focus_m)} "
            f"symbols_in_context={len(strategy_context.symbols)}"
        )
        focus_payload = []
        for candidate in strategy_context.focus_m:
            focus_payload.append(
                {
                    "symbol": candidate.symbol,
                    "gap_pct": candidate.gap_pct,
                    "pct_change": candidate.pct_change,
                    "rvol": self._candidate_rvol_for_strategy(candidate, strategy_key),
                    "dollar_volume": candidate.dollar_volume,
                    "rank_score": candidate.rank_score,
                }
            )
        focus_symbols_set = {entry["symbol"] for entry in focus_payload}
        rejected_payload = []
        for candidate in candidate_metrics:
            if candidate.symbol in focus_symbols_set:
                continue
            reasons = list(candidate.drop_reasons or [])
            rejected_payload.append(
                {
                    "symbol": candidate.symbol,
                    "reasons": reasons[:2],
                }
            )
        scanner_payload = locals().get("scanner_watchlist_payload") or {}
        focus_evaluated = int(scanner_payload.get("focus_evaluated", 0))
        focus_passed = int(scanner_payload.get("focus_passed", len(focus_symbols)) or 0)
        focus_rejected = int(scanner_payload.get("focus_rejected", 0))
        focus_dominant_reasons = dict(scanner_payload.get("focus_dominant_reasons", {}) or {})
        print(f"[FOCUS] size={len(focus_payload)} symbols={[entry['symbol'] for entry in focus_payload]}")
        self._trace_event(
            "FOCUS",
            {
                "selection_spec": selection_spec_summary,
                "strategy_policy": strategy_policy.name,
                "focus": focus_payload,
                "rejected": rejected_payload,
                "focus_diagnostics": {
                    "evaluated": focus_evaluated,
                    "passed": focus_passed,
                    "rejected": focus_rejected,
                    "dominant_reasons": focus_dominant_reasons,
                },
            },
            summary=(
                "focus="
                f"{len(focus_payload)} symbols={self._cap_list(list(focus_symbols_set), 5)}"
            ),
        )
        focus_set = set(self._symbols_from_candidates(strategy_context.focus_m))
        if focus_set:
            scanner_results = [
                candidate for candidate in (scanner_results or [])
                if candidate.symbol in focus_set
            ]

        event = self.event_collector.emit(
            event_type="SCAN_COMPLETE",
            source="Scanner",
            payload={"candidates": len(scanner_results or [])}
        )
        print(event)
        if not scanner_results:
            print("[SCAN] Scanner returned no candidates — placeholder outcome.")
        else:
            print(f"[SCAN] Scanner produced candidates: {scanner_results}")
        print("[TEACH] <<< Scanner stage complete — moving to pattern stage.")

        pattern_results = []
        signals = []
        if strategy_key == "statistical_intraday_momentum":
            print(
                "[TEACH] >>> Pattern stage skipped — statistical strategy does not use Ross patterns."
            )
            print(
                "[TEACH] >>> Signals stage skipped — statistical strategy uses statistical signals."
            )
        else:
            print("[TEACH] >>> Pattern stage — evaluate shapes/behaviors (conceptual).")
            try:
                pattern_results = self.pattern_engine.evaluate_patterns(scanner_results or [])
            except Exception as exc:
                self._evaluate_runtime_safety(
                    cycle_stage="PATTERN",
                    stage_exception=exc,
                    scanner_results=scanner_results,
                )
                self._trace_halt(
                    reason_code="PATTERN_EXCEPTION",
                    message=str(exc),
                    stage="PATTERN",
                )
                return False
            self._evaluate_runtime_safety(
                cycle_stage="PATTERN",
                stage_exception=None,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
            )
            if not pattern_results:
                print("[PATTERN] No patterns detected — placeholder outcome.")
            else:
                print(f"[PATTERN] Patterns evaluated: {pattern_results}")
            print("[TEACH] <<< Pattern stage complete — moving to signals stage.")
            if self._stop_requested_at_boundary("PATTERN"):
                return False

            print("[ROSS][TRIGGER_PIPELINE] ACTIVE")
            print("[TEACH] >>> Signals stage — evaluate momentum triggers (teaching).")
            signals = self.signal_engine_v1.generate(
                scanner_output=scanner_results or [],
                pattern_output=pattern_results or [],
                tick=tick,
            )
            print(f"[SIGNALS] total={len(signals)}")
            for signal in signals:
                print(
                    "[SIGNAL] "
                    f"symbol={signal.symbol} type={signal.signal_type.value} "
                    f"strength={signal.strength:.2f}"
                )
            event = self.event_collector.emit(
                event_type="SIGNALS_GENERATED",
                source="SignalEngineV1",
                payload={"signals": len(signals)},
            )
            print(event)
            print("[TEACH] <<< Signals stage complete — moving to strategy stage.")

        regime_snapshot = None
        regime_policy_decision = None
        if self.regime_layer.enabled:
            print("[TEACH] >>> Regime stage — classify market regime (adaptive layer).")
            regime_snapshot, regime_policy_decision = self.regime_layer.evaluate(
                candidates=scanner_results or [],
                session=get_current_market_session(),
            )
            print("[TEACH] <<< Regime stage complete — moving to strategy stage.")

        print("[TEACH] >>> Strategy stage — decide on trade ideas (conceptual).")
        try:
            ross_focus_required = self._ross_focus_authority_required(
                self.selected_strategy_key or strategy_key
            )
            strategy_watchlist = (
                list(strategy_context.focus_m)
                if ross_focus_required
                else (list(strategy_context.watchlist_k) or list(strategy_context.focus_m) or list(watchlist_rows))
            )
            focus_only = {
                str(getattr(candidate, "symbol", "")).upper()
                for candidate in list(strategy_context.focus_m)
            }
            if focus_only:
                strategy_watchlist = [
                    candidate
                    for candidate in strategy_watchlist
                    if str(getattr(candidate, "symbol", "")).upper() in focus_only
                ]
            print(f"[ORCHESTRATOR][DISPATCH] passing {len(strategy_watchlist)} symbols to strategy")
            strategy_inputs = strategy_watchlist
            print(
                "[STRATEGY][HANDOFF] "
                f"selected_strategy={self.selected_strategy_key or 'ross_momentum'} "
                f"watchlist={len(strategy_watchlist)} "
                f"focus={len(strategy_context.focus_m)} "
                f"watchlist_k={len(strategy_context.watchlist_k)}"
            )
            print(
                "[STRATEGY][GATING] "
                f"session={session_label} "
                f"execution_allowed={self._session_execution_allowed(session_label)} "
                f"strategy_input_present={bool(strategy_watchlist)} "
                f"allow_orders={mode_manager.allow_orders}"
            )
            print("[STRATEGY][ENTRY] entering strategy execution phase")

            strategy_watchlist = (
                list(strategy_context.focus_m)
                if ross_focus_required
                else (list(strategy_context.watchlist_k) or list(strategy_context.focus_m) or list(watchlist_rows))
            )
            if focus_only:
                strategy_watchlist = [
                    candidate
                    for candidate in strategy_watchlist
                    if str(getattr(candidate, "symbol", "")).upper() in focus_only
                ]

            print(
                "[STRATEGY][HANDOFF] "
                f"strategy={self.selected_strategy_key} "
                f"watchlist={len(strategy_watchlist)} "
                f"focus={len(strategy_context.focus_m)} "
                f"watchlist_k={len(strategy_context.watchlist_k)}"
            )
            print(f"[ORCHESTRATOR][DISPATCH] passing {len(strategy_watchlist)} symbols to strategy")
            strategy_inputs = strategy_watchlist
            session_execution_allowed = self._session_execution_allowed(session_label)
            if ross_focus_required:
                authority_source = "FOCUS_M" if strategy_context.focus_m else "WATCHLIST_DIAGNOSTIC"
                print(
                    "[ROSS][FOCUS_AUTHORITY] "
                    f"official_focus_count={len(strategy_context.focus_m)} "
                    f"diagnostic_focus_count={len(strategy_context.watchlist_k) if not strategy_context.focus_m else 0} "
                    f"source={authority_source}"
                )
                print(
                    "[ROSS][FOCUS_HANDOFF] "
                    f"watchlist={len(strategy_context.watchlist_k)} "
                    f"official_focus_count={len(strategy_context.focus_m)} "
                    f"executable_focus_count={len(strategy_inputs)} "
                    f"diagnostic_only={str(not strategy_context.focus_m and bool(strategy_context.watchlist_k)).lower()} "
                    f"execution_ineligible={str(len(strategy_inputs) == 0).lower()}"
                )

            if not strategy_watchlist and ross_focus_required:
                print("[ROSS][NO_TRADE] reason=NO_FOCUS_CANDIDATES")
                print("[STRATEGY][EXECUTION] SKIPPED reason=NO_FOCUS_CANDIDATES")
                strategy_output = []
            else:
                if not strategy_watchlist:
                    print("[WARNING] condition hit but continuing for debug")
                if session_execution_allowed:
                    print("[STRATEGY][EXECUTION] invoking StrategyRunner")
                else:
                    print(
                        "[STRATEGY][DIAGNOSTIC] "
                        "invoking StrategyRunner reason=SESSION_RESTRICTED execution_ineligible=true"
                    )
                print("[STRATEGY_RUNNER] invoking RossMomentumStrategyV1")
                strategy_output = self.strategy_runner.process(
                    strategy_key="ross_momentum",
                    watchlist=strategy_inputs,
                    snapshots=snapshots_by_symbol,
                    session_label=session_label,
                    timestamp_utc=timestamp_utc,
                    mode=self.run_mode,
                    session_phase=session_phase,
                    execution_allowed=session_execution_allowed,
                    execution_ready=session_execution_allowed,
                    prep_only=session_label in {"AH", "OVN", "CLOSED", "WEEKEND"},
                )
            strategy_output = self._merge_trade_intents([], strategy_output)
            strategy_output = self._annotate_trade_intents_with_regime(
                strategy_output,
                regime_snapshot,
                regime_policy_decision,
            )
            if (
                not strategy_output
                and self.selected_strategy_key in {"ross_momentum", "long_horizon_value", "mean_reversion"}
                and watchlist_symbols
                and not (ross_focus_required and not strategy_watchlist)
            ):
                fallback_symbol = watchlist_symbols[0]
                ross_fallback_requested = self.selected_strategy_key == "ross_momentum"
                validation_override_requested = bool(get_config("ROSS_VALIDATION_OVERRIDE_ENABLED"))
                if ross_fallback_requested and not synthetic_intent_allowed(
                    self.run_mode,
                    validation_override_requested,
                ):
                    log_no_setup_no_trade(fallback_symbol, "real_setup_required")
                    log_fallback_intent_blocked(self.run_mode)
                else:
                    if ross_fallback_requested:
                        log_validation_override_active(
                            self.run_mode,
                            "orchestrator_synthetic_intent",
                        )
                    strategy_name = (
                        "LongHorizonValue"
                        if self.selected_strategy_key == "long_horizon_value"
                        else "RossMomentumStrategyV1"
                    )
                    trader_type = (
                        "LONG_HORIZON_VALUE"
                        if self.selected_strategy_key == "long_horizon_value"
                        else "MOMENTUM"
                    )
                    strategy_output = [
                        TradeIntent(
                            symbol=fallback_symbol,
                            direction="LONG",
                            strategy_name=strategy_name,
                            confidence=0.6,
                            rationale="Deterministic fallback intent emitted from watchlist when no signals fire.",
                            trader_type=trader_type,
                            pattern_name="WATCHLIST_DETERMINISTIC_FALLBACK",
                        )
                    ]
                    print(
                        "[STRATEGY][FALLBACK] "
                        f"strategy={self.selected_strategy_key} symbol={fallback_symbol}"
                    )
            if strategy_key == "statistical_intraday_momentum":
                interface_intents = []
                interface_event = self.event_collector.emit(
                    event_type="STRATEGY_INTERFACE_INTENTS",
                    source="StatisticalIntradayMomentum",
                    payload={"count": len(interface_intents)},
                )
            else:
                interface_intents = ross_trade_intents_to_decision_intents(strategy_output)
                interface_event = self.event_collector.emit(
                    event_type="STRATEGY_INTERFACE_INTENTS",
                    source="RossMomentumAdapter",
                    payload={"count": len(interface_intents)},
                )
            print(interface_event)
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="STRATEGY",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
            )
            self._trace_halt(
                reason_code="STRATEGY_EXCEPTION",
                message=str(exc),
                stage="STRATEGY",
            )
            return False
        self._evaluate_runtime_safety(
            cycle_stage="STRATEGY",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
        )
        if self._stop_requested_at_boundary("STRATEGY"):
            return False
        if not strategy_output:
            print("[STRATEGY] No trade intents generated — placeholder outcome.")
        else:
            print(f"[STRATEGY] Trade intents generated: {strategy_output}")
            for trade_intent in strategy_output:
                print(
                    f"[STRATEGY][SIGNAL] symbol={trade_intent.symbol} setup={getattr(trade_intent, 'pattern_name', None) or getattr(trade_intent, 'strategy_name', 'UNKNOWN')} side={trade_intent.direction} price={getattr(trade_intent, 'entry_price', None)}"
                )
                self.strategy_perf_tracker.record_trade_attempt(
                    getattr(trade_intent, "strategy_name", "UNKNOWN")
                )
        print("[TEACH] <<< Strategy stage complete — moving to risk stage.")

        print("[TEACH] >>> Intent normalization stage — enforce deduplication.")
        try:
            strategy_output = self._normalize_trade_intents(strategy_output)
            strategy_output = self._enforce_intent_identity(strategy_output)
            self._record_decision_trace_stage(
                "INTENT",
                strategy_output,
                {"count": len(strategy_output), "authority": "strategy"},
            )
            e22_config = E22PolicyConfig(
                enabled=bool(get_config("E22_STRATEGY_SCALABILITY_ENABLED")),
                max_strategies_per_cycle=int(get_config("E22_MAX_STRATEGIES_PER_CYCLE")),
                max_intents_per_cycle=int(get_config("E22_MAX_INTENTS_PER_CYCLE")),
                max_positions_per_cycle=int(get_config("E22_MAX_POSITIONS_PER_CYCLE")),
                symbol_exclusivity=bool(get_config("E22_SYMBOL_EXCLUSIVITY")),
                strategy_priority=dict(get_config("E22_STRATEGY_PRIORITY") or {}),
                strategy_max_intents=dict(get_config("E22_STRATEGY_MAX_INTENTS") or {}),
                max_position_per_symbol=int(get_config("E22_MAX_POSITION_PER_SYMBOL") or 1),
                merge_policy=str(get_config("E22_MERGE_POLICY") or "WINNER_TAKE_ALL"),
            )
            strategy_output, e22_artifact = apply_e22_arbitration_layer(strategy_output, e22_config)
            self._record_decision_trace_stage(
                "ARBITRATION",
                strategy_output,
                {"count": len(strategy_output), "authority": "arbitration"},
            )
            if e22_artifact is not None:
                self.event_collector.emit(
                    event_type="E22_ARBITRATION",
                    source="E22IntentArbitrator",
                    payload={
                        "allowed_count": len(e22_artifact.allowed_intents),
                        "suppressed_count": len(e22_artifact.suppressed_intents),
                        "suppression_counts_by_reason_code": e22_artifact.suppression_counts_by_reason_code,
                        "strategy_order": e22_artifact.strategy_order,
                        "policy": e22_artifact.policy,
                    },
                )
            strategy_output, p9_decision = self._apply_p9_strategy_arbitration(strategy_output)
            self._record_decision_trace_stage(
                "P9_ARBITRATION",
                strategy_output,
                {
                    "count": len(strategy_output),
                    "authority": "StrategyArbitrationAuthority",
                    "arbitration_id": p9_decision.arbitration_id,
                    "rejected_count": len(p9_decision.rejected_intents),
                    "status": p9_decision.status.value,
                },
            )
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="INTENT_NORMALISATION",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
                strategy_output=strategy_output,
            )
            self._trace_halt(
                reason_code="INTENT_NORMALISATION_EXCEPTION",
                message=str(exc),
                stage="INTENT_NORMALISATION",
            )
            return False
        self._evaluate_runtime_safety(
            cycle_stage="INTENT_NORMALISATION",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
        )
        print("[TEACH] <<< Intent normalization stage complete — moving to risk stage.")

        print("[TEACH] >>> Portfolio arbitration stage — rank intents and allocate capital.")
        try:
            portfolio_state = self.trade_lifecycle_engine.build_portfolio_state()
        except Exception as exc:
            print(f"[ARBITRATOR][WARN] portfolio_state_unavailable reason={exc}")
            portfolio_state = PortfolioState()
        try:
            strategy_output = self.portfolio_arbitrator.select_trades(
                strategy_output,
                portfolio_state,
            )
        except Exception as exc:
            print(f"[ARBITRATOR][ERROR] selection_failed reason={exc}")
            strategy_output = []
        print("[TEACH] <<< Portfolio arbitration stage complete — moving to risk stage.")

        decision_output = []
        trade_ready_terminal: dict[str, dict[str, bool]] = {}
        if strategy_output:
            decision_timestamp = datetime.now(timezone.utc).isoformat()
            decision_artifact = build_decision_artifact(
                strategy_name=self.selected_strategy_key,
                run_mode=self.run_mode.value,
                session_phase=execution_intent.session_phase,
                intents=strategy_output,
                source="CoreOrchestrator",
                created_at=decision_timestamp,
                metadata={"tick": tick, "cycle_id": self._ensure_cycle_id()},
            )
            decision_output.append(decision_artifact)
            for trade_intent in strategy_output:
                trade_intent.decision_id = decision_artifact.decision_id
                decision = str(getattr(trade_intent, "decision", "TRADE_READY")).upper()
                strategy_name = str(getattr(trade_intent, "strategy_name", "")).lower()
                print(
                    "[INTENT][RECEIVED] "
                    f"symbol={trade_intent.symbol} strategy={strategy_name or 'unknown'} "
                    f"decision={decision}"
                )
                if decision == "TRADE_READY":
                    trade_ready_terminal[trade_intent.symbol] = {"blocked": False, "submitted": False}
                print(
                    f"[INTENT] symbol={trade_intent.symbol} side={trade_intent.direction} qty={getattr(trade_intent, 'quantity', None) or getattr(trade_intent, 'requested_quantity', None) or 1} entry_type={getattr(trade_intent, 'order_type', None) or 'MKT'}"
                )
            self.event_collector.emit(
                event_type="DECISION_ARTIFACT_CREATED",
                source="CoreOrchestrator",
                payload={
                    "decision_id": decision_artifact.decision_id,
                    "strategy_name": decision_artifact.strategy_name,
                    "intent_count": len(decision_artifact.intents),
                    "run_mode": decision_artifact.run_mode,
                    "session_phase": decision_artifact.session_phase,
                    "created_at": decision_artifact.created_at,
                },
            )
            self._trace_event(
                "DECISION",
                {
                    "decision_id": decision_artifact.decision_id,
                    "strategy_name": decision_artifact.strategy_name,
                    "intent_count": len(decision_artifact.intents),
                    "run_mode": decision_artifact.run_mode,
                    "session_phase": decision_artifact.session_phase,
                    "created_at": decision_artifact.created_at,
                },
                summary=f"decision_id={decision_artifact.decision_id} intents={len(decision_artifact.intents)}",
            )

        print("[TEACH] >>> Risk stage — check sizing and limits (conceptual).")
        risk_output: List[RiskDecision] = []
        blocked_symbols: set[str] = set()
        risk_multiplier = (
            regime_policy_decision.risk_multiplier
            if regime_policy_decision and regime_policy_decision.applied
            else None
        )
        if not strategy_output:
            print("[RISK] No risk decision produced — placeholder outcome.")
        else:
            print(
                f"[TEACH] Risk engine will evaluate {len(strategy_output)} trade intents individually."
            )
            try:
                for trade_intent in strategy_output:
                    symbol_upper = str(getattr(trade_intent, "symbol", "") or "").upper()
                    tha_decision = tha_decisions.get(symbol_upper)
                    setattr(trade_intent, "tha_in_window", bool(getattr(tha_decision, "in_window", True)))
                    setattr(trade_intent, "tha_allow_entries", bool(getattr(tha_decision, "allow_entries", True)))
                    if os.getenv("FORCE_EXECUTION_WINDOW", "false").lower() in {"1", "true", "yes"}:
                        print(f"[EXECUTION][FORCED_DISPATCH] symbol={trade_intent.symbol}")
                        trade_intent.force_execute = True
                    print(
                        "[RISK][CHECK] "
                        f"symbol={trade_intent.symbol} pattern={getattr(trade_intent, 'pattern_name', 'UNKNOWN')} "
                        f"entry={getattr(trade_intent, 'entry_price', None)} stop={getattr(trade_intent, 'stop_loss_price', None)}"
                    )
                    if str(getattr(trade_intent, "strategy_name", "")).lower() == "ross_momentum":
                        print(
                            "[ROSS][HANDOFF][RISK] "
                            f"symbol={trade_intent.symbol} disposition=passed_to_risk intent_id={getattr(trade_intent, 'intent_id', None)}"
                        )
                    if trade_intent.symbol in blocked_symbols:
                        print(
                            "[RISK] Skipping duplicate blocked intent for "
                            f"symbol={trade_intent.symbol} in this cycle."
                        )
                        continue
                    print(
                        f"[TEACH] Evaluating risk for symbol: {trade_intent.symbol} "
                        f"(trader_type={trade_intent.trader_type})"
                    )
                    if getattr(trade_intent, "tick", None) is None:
                        trade_intent.tick = tick
                    decision = self.risk_engine.evaluate_trade_intent(
                        trade_intent,
                        risk_multiplier=risk_multiplier,
                    )
                    from src.domain.quote_freshness import ross_intent_quote_rejection
                    original_allowed = bool(getattr(decision, "allowed", False))
                    original_reason = str(getattr(decision, "rationale", None) or "NONE")
                    if (
                        bool(get_config("FORCE_RISK_APPROVAL_FOR_TRADE_READY"))
                        and not ross_intent_quote_rejection(trade_intent, self.run_mode)
                        and str(getattr(trade_intent, "decision", "TRADE_READY")).upper() == "TRADE_READY"
                    ):
                        if not original_allowed:
                            print(
                                "[RISK][OVERRIDE] "
                                f"symbol={trade_intent.symbol} original_approved={original_allowed} "
                                "forced_approved=True "
                                f"original_reason={original_reason}"
                            )
                        decision.allowed = True
                        if str(getattr(decision, "risk_level", "")).upper() == "BLOCKED":
                            decision.risk_level = "LOW"
                        decision.rationale = f"FORCED_APPROVAL_TRADE_READY|original={original_reason}"
                    decision.trader_type = getattr(trade_intent, "trader_type", "MANUAL")
                    verdict = "APPROVED" if getattr(decision, 'allowed', False) and getattr(decision, 'risk_level', '') != 'BLOCKED' else "REJECTED"
                    reason = str(getattr(decision, "rationale", None) or "").strip()
                    print(
                        "[RISK][DECISION] "
                        f"symbol={trade_intent.symbol} approved={verdict == 'APPROVED'} reason={reason or 'NONE'}"
                    )
                    if verdict != "APPROVED" and not reason:
                        raise RuntimeError(
                            f"Risk rejected without reason for symbol={trade_intent.symbol}"
                        )
                    print(
                        "[RISK][RESULT] "
                        f"symbol={trade_intent.symbol} approved={verdict == 'APPROVED'} "
                        f"reason={getattr(decision, 'rationale', None)}"
                    )
                    print(f"[RISK] symbol={trade_intent.symbol} verdict={verdict} reason={getattr(decision, 'rationale', None)}")
                    if str(getattr(trade_intent, "strategy_name", "")).lower() == "ross_momentum":
                        risk_disposition = "risk_allowed" if verdict == "APPROVED" else "risk_blocked"
                        print(
                            "[ROSS][HANDOFF][RISK] "
                            f"symbol={trade_intent.symbol} disposition={risk_disposition} reason={getattr(decision, 'rationale', None)}"
                        )
                    if not decision.allowed or decision.risk_level == "BLOCKED":
                        blocked_symbols.add(trade_intent.symbol)
                        if trade_intent.symbol in trade_ready_terminal:
                            trade_ready_terminal[trade_intent.symbol]["blocked"] = True
                    decision.strategy_prefix = getattr(trade_intent, "strategy_prefix", None)
                    decision.setup_family_id = getattr(trade_intent, "setup_family_id", None)
                    decision.trigger_id = getattr(trade_intent, "trigger_id", None)
                    decision.spread_pct = getattr(trade_intent, "spread_pct", None)
                    decision.entry_extension_pct = getattr(trade_intent, "entry_extension_pct", None)
                    decision.trigger_reference_price = getattr(trade_intent, "trigger_reference_price", None)
                    decision.validation_override = bool(getattr(trade_intent, "validation_override", False))
                    risk_output.append(decision)
            except Exception as exc:
                self._evaluate_runtime_safety(
                    cycle_stage="RISK",
                    stage_exception=exc,
                    scanner_results=scanner_results,
                    pattern_results=pattern_results,
                    strategy_output=strategy_output,
                )
                self._trace_halt(
                    reason_code="RISK_EXCEPTION",
                    message=str(exc),
                    stage="RISK",
                )
                return False
            if not risk_output:
                print("[RISK] No risk decision produced — placeholder outcome.")
            else:
                print(f"[RISK] Risk decision produced: {risk_output}")
                self._record_decision_trace_stage(
                    "RISK",
                    [
                        TradeIntent(
                            symbol=decision.symbol,
                            direction=getattr(decision, "direction", "UNKNOWN"),
                            strategy_name=getattr(decision, "strategy_name", "UNKNOWN"),
                            confidence=1.0,
                            rationale=getattr(decision, "rationale", "NONE"),
                            trader_type=getattr(decision, "trader_type", "UNKNOWN"),
                            strategy_prefix=getattr(decision, "strategy_prefix", None),
                            setup_family_id=getattr(decision, "setup_family_id", None),
                            trigger_id=getattr(decision, "trigger_id", None),
                        )
                        for decision in risk_output
                    ],
                    {"count": len(risk_output), "authority": "risk"},
                )
        self._evaluate_runtime_safety(
            cycle_stage="RISK",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
            risk_output=risk_output,
        )
        print("[TEACH] <<< Risk stage complete — moving to execution stage.")
        if self._stop_requested_at_boundary("RISK"):
            return False

        intent_execution_flow: dict[str, dict[str, bool]] = {}
        for decision in risk_output:
            symbol_upper = str(getattr(decision, "symbol", "") or "").upper()
            if not symbol_upper:
                continue
            risk_approved = bool(getattr(decision, "allowed", False)) and str(
                getattr(decision, "risk_level", "")
            ).upper() != "BLOCKED"
            intent_execution_flow[symbol_upper] = {
                "intent_passed": True,
                "risk_approved": risk_approved,
                "execution_submitted": False,
            }
            print(
                "[PIPELINE][INTENT_TO_EXECUTION] "
                f"symbol={symbol_upper} intent_passed=True risk_approved={risk_approved} execution_submitted=False"
            )

        execution_output: List[ExecutionResult] = []
        execution_received_count = 0
        submit_attempt_count = 0
        submit_success_count = 0
        dominant_block_reasons: dict[str, int] = {}
        if execution_intent.scan_only:
            print("[EXECUTION] Execution stage skipped — intent scan_only.")
        elif not self.execution_enabled:
            print("[EXECUTION] Execution stage skipped — execution disabled.")
        else:
            print("[TEACH] >>> Execution stage — send/prepare orders (conceptual).")
            pending_results = self.execution_engine.process_pending_orders(tick)
            execution_output.extend(pending_results)
            if not risk_output:
                print("[EXECUTION] No execution result — placeholder outcome.")
            else:
                print(f"[EXECUTION] executing_selected_trades={len(risk_output)}")
                print(
                    f"[TEACH] Execution engine will handle {len(risk_output)} risk decisions individually."
                )
                for risk_decision in risk_output:
                    execution_received_count += 1
                    if self.run_mode == RunMode.LIVE and bool(getattr(risk_decision, "validation_override", False)):
                        print(
                            "[EXECUTION][BLOCK] "
                            f"symbol={risk_decision.symbol} reason=VALIDATION_OVERRIDE_LIVE_PROTECTION"
                        )
                        execution_output.append(
                            ExecutionResult(
                                symbol=risk_decision.symbol,
                                trader_type=getattr(risk_decision, "trader_type", "UNKNOWN"),
                                attempted=False,
                                status="BLOCKED",
                                rationale="VALIDATION_OVERRIDE_LIVE_PROTECTION",
                                rejection_reason="VALIDATION_OVERRIDE_LIVE_PROTECTION",
                            )
                        )
                        dominant_block_reasons["VALIDATION_OVERRIDE_LIVE_PROTECTION"] = (
                            dominant_block_reasons.get("VALIDATION_OVERRIDE_LIVE_PROTECTION", 0) + 1
                        )
                        continue
                    entry_price = self._float_or_none(getattr(risk_decision, "entry_price", None))
                    stop_price = self._float_or_none(getattr(risk_decision, "stop_loss_price", None))
                    spread_pct = self._float_or_none(getattr(risk_decision, "spread_pct", None))
                    if not self._entry_is_price_sane(
                        symbol=str(getattr(risk_decision, "symbol", "UNKNOWN")),
                        entry_price=entry_price,
                        stop_price=stop_price,
                    ):
                        continue
                    if entry_price is None or not self._entry_spread_is_tradeable(
                        symbol=str(getattr(risk_decision, "symbol", "UNKNOWN")),
                        entry_price=entry_price,
                        spread_pct=spread_pct,
                    ):
                        continue
                    if (
                        bool(get_config("FORCE_EXECUTION_ON_TRADE_READY"))
                        and risk_decision.symbol in trade_ready_terminal
                    ):
                        print(
                            "[EXECUTION][FORCED] "
                            f"symbol={risk_decision.symbol} reason=trade_ready_debug_enforcement"
                        )
                    if str(getattr(risk_decision, "strategy_name", "")).lower() == "ross_momentum":
                        print(
                            "[ROSS][HANDOFF][EXECUTION] "
                            f"symbol={risk_decision.symbol} disposition=passed_to_execution allowed={getattr(risk_decision, 'allowed', None)}"
                        )
                    print(
                        f"[TEACH] Routing execution for symbol: {risk_decision.symbol} "
                        f"(trader_type={risk_decision.trader_type})"
                    )
                    try:
                        result = self.execution_engine.execute_trade(risk_decision)
                        result.strategy_name = getattr(risk_decision, "strategy_name", None)
                        result.strategy_prefix = getattr(risk_decision, "strategy_prefix", None)
                        result.setup_family_id = getattr(risk_decision, "setup_family_id", None)
                        result.trigger_id = getattr(risk_decision, "trigger_id", None)
                        execution_output.append(result)
                        managed_position = self._open_position_from_execution(
                            risk_decision=risk_decision,
                            execution_result=result,
                        )
                        lifecycle_trade_id: str | None = None
                        if managed_position is not None:
                            before_managed_position = replace(managed_position)
                            position_market_state = self._build_position_management_market_state(
                                execution_result=result,
                                session_phase=session_phase,
                            )
                            if not getattr(result, "relationship_context", None):
                                managed_position = self.position_management_engine.manage_position(
                                    managed_position,
                                    position_market_state,
                                )
                            print(
                                "[POSITION][MANAGER] "
                                f"symbol={managed_position.symbol} qty={managed_position.quantity} "
                                f"stop={managed_position.stop_price} closed={managed_position.closed}"
                            )
                            try:
                                lifecycle_trade_id = self._register_trade_lifecycle_on_execution(
                                    execution_result=result,
                                    managed_position=managed_position,
                                )
                            except Exception as exc:
                                print(f"[LIFECYCLE][ERROR] stage=register error={exc}")
                            try:
                                self._reconcile_lifecycle_with_managed_position(
                                    symbol=managed_position.symbol,
                                    lifecycle_trade_id=lifecycle_trade_id,
                                    before_position=before_managed_position,
                                    after_position=managed_position,
                                )
                            except Exception as exc:
                                print(f"[LIFECYCLE][ERROR] stage=reconcile error={exc}")
                        submit_attempt_count += 1 if bool(getattr(result, "attempted", False)) else 0
                        submit_success_count += 1 if str(getattr(result, "status", "")).upper() in {"FILLED", "PARTIAL", "ACKED", "SUBMITTED"} else 0
                        if not bool(getattr(result, "attempted", False)):
                            reason = str(
                                getattr(result, "rejection_reason", None)
                                or getattr(result, "rationale", None)
                                or "UNKNOWN_BLOCK"
                            )
                            dominant_block_reasons[reason] = dominant_block_reasons.get(reason, 0) + 1
                        if risk_decision.symbol in trade_ready_terminal:
                            if str(getattr(result, "status", "")).upper() in {"REJECTED", "ERROR", "FAILED", "BLOCKED"}:
                                trade_ready_terminal[risk_decision.symbol]["blocked"] = True
                                print(
                                    "[EXECUTION][BLOCK] "
                                    f"symbol={risk_decision.symbol} reason={getattr(result, 'rationale', None) or getattr(result, 'rejection_reason', None) or result.status}"
                                )
                            elif bool(getattr(result, "attempted", False)):
                                trade_ready_terminal[risk_decision.symbol]["submitted"] = True
                        symbol_upper = str(getattr(risk_decision, "symbol", "") or "").upper()
                        if symbol_upper in intent_execution_flow:
                            intent_execution_flow[symbol_upper]["execution_submitted"] = bool(
                                getattr(result, "attempted", False)
                            )
                            print(
                                "[PIPELINE][INTENT_TO_EXECUTION] "
                                f"symbol={symbol_upper} "
                                f"intent_passed={intent_execution_flow[symbol_upper]['intent_passed']} "
                                f"risk_approved={intent_execution_flow[symbol_upper]['risk_approved']} "
                                f"execution_submitted={intent_execution_flow[symbol_upper]['execution_submitted']}"
                            )
                        if str(getattr(risk_decision, "strategy_name", "")).lower() == "ross_momentum":
                            status = str(getattr(result, "status", "") or "").upper()
                            disposition = "SUBMITTED_TO_EXECUTION" if status not in {"REJECTED", "ERROR", "FAILED"} else "REJECTED_AT_EXECUTION"
                            print(
                                "[ROSS][EXECUTION][OUTCOME] "
                                f"symbol={risk_decision.symbol} disposition={disposition} status={status}"
                            )
                    except Exception as exc:
                        self._evaluate_runtime_safety(
                            cycle_stage="EXECUTION",
                            stage_exception=exc,
                            scanner_results=scanner_results,
                            pattern_results=pattern_results,
                            strategy_output=strategy_output,
                            risk_output=risk_output,
                        )
                        self._trace_halt(
                            reason_code="EXECUTION_EXCEPTION",
                            message=str(exc),
                            stage="EXECUTION",
                        )
                        return False
                for symbol_upper, flow in intent_execution_flow.items():
                    tha_decision = tha_decisions.get(symbol_upper)
                    if (
                        flow.get("risk_approved")
                        and bool(getattr(tha_decision, "in_window", True))
                        and not flow.get("execution_submitted")
                    ):
                        raise RuntimeError("Execution stall detected")
                if not execution_output:
                    print("[EXECUTION] No execution results captured — placeholder outcome.")
                else:
                    print(f"[EXECUTION] Execution results: {execution_output}")
                    self._record_decision_trace_stage(
                        "EXECUTION",
                        [
                            TradeIntent(
                                symbol=result.symbol,
                                direction=getattr(result, "direction", "UNKNOWN"),
                                strategy_name=getattr(result, "strategy_name", "UNKNOWN") or "UNKNOWN",
                                confidence=1.0,
                                rationale=getattr(result, "rationale", "NONE") or "NONE",
                                trader_type=getattr(result, "trader_type", "UNKNOWN"),
                                strategy_prefix=getattr(result, "strategy_prefix", None),
                                setup_family_id=getattr(result, "setup_family_id", None),
                                trigger_id=getattr(result, "trigger_id", None),
                            )
                            for result in execution_output
                        ],
                        {"count": len(execution_output), "authority": "execution"},
                    )
        self._emit_execution_root_cause_summary(
            approved_intents_count=sum(1 for decision in risk_output if bool(getattr(decision, "allowed", False))),
            execution_received_count=execution_received_count,
            submit_attempt_count=submit_attempt_count,
            submit_success_count=submit_success_count,
            dominant_block_reasons=dominant_block_reasons,
        )
        self._assert_trade_ready_terminal_paths(
            execution_enabled=self.execution_enabled,
            trade_ready_terminal=trade_ready_terminal,
        )
        self._evaluate_runtime_safety(
            cycle_stage="EXECUTION",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
            risk_output=risk_output,
            execution_output=execution_output,
        )
        orders_payload = [
            {
                "symbol": result.symbol,
                "side": result.direction,
                "qty": result.quantity,
                "order_type": "MKT",
                "status": result.status,
            }
            for result in execution_output
            if getattr(result, "attempted", False)
        ]
        if self.run_mode == RunMode.READ_ONLY:
            action_label = "READONLY_NO_ORDERS"
            action_reason = "READONLY mode blocks order routing"
        elif execution_intent.scan_only:
            action_label = "SCAN_ONLY"
            action_reason = "Execution intent set to scan_only"
        elif not self.execution_enabled:
            action_label = "EXECUTION_DISABLED"
            action_reason = "Execution disabled"
        elif orders_payload:
            action_label = "ORDERS_PLACED"
            action_reason = "Orders routed to execution engine"
        else:
            action_label = "NO_ORDERS"
            action_reason = "No eligible orders to place"
        force_execution_window = os.getenv("FORCE_EXECUTION_WINDOW", "false").lower() in {"1", "true", "yes"}
        if force_execution_window and not orders_payload:
            print("[CRITICAL] SYSTEM FAILED TO EXECUTE TRADE")
            raise RuntimeError("Execution pipeline broken")
        self._trace_event(
            "ACTION",
            {
                "action": action_label,
                "reason": action_reason,
                "orders": orders_payload,
            },
            summary=f"action={action_label} orders={len(orders_payload)}",
        )
        print("[TEACH] <<< Execution stage complete — moving to strategy exit stage.")
        management_intents = self._run_trade_management_engine(execution_output)
        entry_intents: list[object] = []
        combined_intents: list[object] = []
        combined_intents.extend(entry_intents)
        combined_intents.extend(management_intents)
        management_execution_results: list[ExecutionResult] = []
        if combined_intents and self.execution_enabled and not execution_intent.scan_only:
            management_execution_results = self.execution_engine.execute(combined_intents)
            execution_output.extend(management_execution_results)
            self._apply_execution_results_to_trade_management(management_execution_results)
        if self._stop_requested_at_boundary("EXECUTION"):
            return False

        print("[TEACH] >>> Strategy Exit stage — allow strategies to request exits (conceptual).")
        exit_signals: List[ExitSignal] = []
        try:
            active_trades_snapshot = self.trade_registry.snapshot()
            exit_signals = self.strategy_runner.generate_exit_signals(
                active_trades=active_trades_snapshot,
                current_tick=tick,
            )
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="EXIT_SIGNALS",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
                strategy_output=strategy_output,
                risk_output=risk_output,
                execution_output=execution_output,
            )
            self._trace_halt(
                reason_code="EXIT_SIGNALS_EXCEPTION",
                message=str(exc),
                stage="EXIT_SIGNALS",
            )
            return False
        self._evaluate_runtime_safety(
            cycle_stage="EXIT_SIGNALS",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
            risk_output=risk_output,
            execution_output=execution_output,
        )
        exit_signal_event = self.event_collector.emit(
            event_type="EXIT_SIGNALS_GENERATED",
            source="StrategyRunner",
            payload={"exit_signals": len(exit_signals or [])},
        )
        print(exit_signal_event)
        if not exit_signals:
            print("[EXIT] No strategy-driven exit requests this cycle.")
        else:
            print(f"[EXIT] Strategy exit requests generated: {exit_signals}")
        print("[TEACH] <<< Strategy Exit stage complete — moving to trade exit stage.")
        if self._stop_requested_at_boundary("EXIT_SIGNALS"):
            return False

        print("[TEACH] >>> Trade Exit stage — manage open trades explicitly.")
        try:
            exit_results, trade_outcomes = self.trade_exit_engine.evaluate_and_close_trades(
                run_mode=self.run_mode,
                tick=tick,
                exit_signals=exit_signals,
                breaker_tripped=self.stop_controller.is_breaker_tripped(),
            )
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="TRADE_EXIT",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
                strategy_output=strategy_output,
                risk_output=risk_output,
                execution_output=execution_output,
            )
            self._trace_halt(
                reason_code="TRADE_EXIT_EXCEPTION",
                message=str(exc),
                stage="TRADE_EXIT",
            )
            return False
        self._evaluate_runtime_safety(
            cycle_stage="TRADE_EXIT",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
            risk_output=risk_output,
            execution_output=execution_output,
            exit_results=exit_results,
            trade_outcomes=trade_outcomes,
        )
        execution_complete_event = self.event_collector.emit(
            event_type="EXECUTION_COMPLETE",
            source="ExecutionEngine",
            payload={"results": len(execution_output or [])}
        )
        print(execution_complete_event)
        event = self.event_collector.emit(
            event_type="TRADE_EXIT_COMPLETE",
            source="TradeExitEngine",
            payload={"closed": len(exit_results or []), "outcomes": len(trade_outcomes or [])}
        )
        print(event)
        if not exit_results:
            print("[EXIT] No trades closed by TradeExitEngine this cycle.")
        else:
            print(f"[EXIT] TradeExitEngine closed trades: {exit_results}")
        if trade_outcomes:
            print(f"[EXIT] Realised trade outcomes: {trade_outcomes}")
            for outcome in trade_outcomes:
                symbol = str(getattr(outcome, "symbol", "UNKNOWN"))
                setup = str(getattr(outcome, "strategy_name", "UNKNOWN"))
                entry_price = getattr(outcome, "entry_price", None)
                exit_price = getattr(outcome, "exit_price", None)
                realized_pnl = getattr(outcome, "net_realised_pnl", None)
                print(
                    "[TRADE_OUTCOME] "
                    f"symbol={symbol} setup={setup} entry_ts={getattr(outcome, 'opened_at', None)} "
                    f"entry_price={entry_price} stop_price={getattr(outcome, 'stop_price', None)} "
                    f"first_target={getattr(outcome, 'take_profit_price', None)} exit_ts={getattr(outcome, 'closed_at', None)} "
                    f"exit_price={exit_price} realized_pnl={realized_pnl} "
                    f"mfe={getattr(outcome, 'max_favorable_excursion', None)} mae={getattr(outcome, 'max_adverse_excursion', None)} "
                    f"exit_reason={getattr(outcome, 'exit_reason', None)} "
                    f"price_source_authority={getattr(outcome, 'price_source_authority', 'IBKR')} "
                    f"data_quality_flags={getattr(outcome, 'data_quality_flags', [])} "
                    f"paper_fallback_price_authority={getattr(outcome, 'paper_fallback_price_authority', False)}"
                )
        print("[TEACH] <<< Trade Exit stage complete — moving to storage stage.")
        if self._stop_requested_at_boundary("TRADE_EXIT"):
            return False

        cycle_events = self.event_collector.snapshot_cycle()
        closed_trade_events = [
            event for event in cycle_events if event.event_type == "TRADE_CLOSED"
        ]
        opened_trade_events = [
            event for event in cycle_events if event.event_type == "TRADE_OPENED"
        ]
        blocked_trade_events = [
            event for event in cycle_events if event.event_type == "TRADE_BLOCKED"
        ]

        self.performance_registry.record(cycle_events)
        performance_snapshot = self.performance_registry.snapshot(
            open_trades=self.trade_registry.count_active()
        )
        print(
            "[PERF] "
            f"closed={performance_snapshot.closed_trades} "
            f"open={performance_snapshot.open_trades} "
            f"wins={performance_snapshot.wins} "
            f"losses={performance_snapshot.losses} "
            f"flats={performance_snapshot.flats} "
            f"win_rate={performance_snapshot.win_rate:.2f} "
            f"gross_pnl={performance_snapshot.gross_pnl:.2f} "
            f"avg_pnl={performance_snapshot.avg_pnl_per_trade:.2f}"
        )
        for strategy_name, bucket in sorted(performance_snapshot.by_strategy.items()):
            print(
                "[PERF] "
                f"strategy={strategy_name} "
                f"gross_pnl={bucket.get('gross_pnl', 0.0):.2f} "
                f"total_trades={bucket.get('total_trades', 0)}"
            )
        closed_outcomes = list(trade_outcomes or [])
        wins = [t for t in closed_outcomes if float(getattr(t, "net_realised_pnl", 0.0) or 0.0) > 0]
        losses = [t for t in closed_outcomes if float(getattr(t, "net_realised_pnl", 0.0) or 0.0) < 0]
        realized = sum(float(getattr(t, "net_realised_pnl", 0.0) or 0.0) for t in closed_outcomes)
        avg_win = (sum(float(getattr(t, "net_realised_pnl", 0.0) or 0.0) for t in wins) / len(wins)) if wins else 0.0
        avg_loss = (sum(float(getattr(t, "net_realised_pnl", 0.0) or 0.0) for t in losses) / len(losses)) if losses else 0.0
        by_setup: dict[str, float] = {}
        for trade in closed_outcomes:
            setup = str(getattr(trade, "strategy_name", "UNKNOWN"))
            by_setup[setup] = by_setup.get(setup, 0.0) + float(getattr(trade, "net_realised_pnl", 0.0) or 0.0)
        print(
            "[PERF] "
            f"trades_opened={len(opened_trade_events)} trades_closed={len(closed_outcomes)} "
            f"win_rate={(len(wins) / len(closed_outcomes) if closed_outcomes else 0.0):.2f} "
            f"avg_win={avg_win:.2f} avg_loss={avg_loss:.2f} realized_pnl={realized:.2f} by_setup={by_setup}"
        )
        perf_snapshot_event = self.event_collector.emit(
            event_type="PERF_SNAPSHOT",
            source="PerformanceRegistry",
            payload=asdict(performance_snapshot),
        )
        print(perf_snapshot_event)
        for event in closed_trade_events:
            self.strategy_perf_tracker.record_trade_close(event.payload or {})
        for event in opened_trade_events:
            self.strategy_perf_tracker.record_trade_open(event.payload or {})
        for event in blocked_trade_events:
            self.strategy_perf_tracker.record_trade_blocked(event.payload or {})
        strategy_snapshots = self.strategy_perf_tracker.snapshot()
        strategy_perf_payload = [
            {
                "strategy_name": snapshot.strategy_name,
                "attempts": snapshot.attempts,
                "opened": snapshot.opened,
                "blocked": snapshot.blocked,
                "closed": snapshot.closed,
                "total_trades": snapshot.total_trades,
                "wins": snapshot.wins,
                "losses": snapshot.losses,
                "flats": snapshot.flats,
                "gross_pnl": snapshot.gross_pnl,
                "net_pnl": snapshot.net_pnl,
                "total_commissions": snapshot.total_commissions,
                "win_rate": snapshot.win_rate,
            }
            for snapshot in strategy_snapshots
        ]
        strategy_perf_event = self.event_collector.emit(
            event_type="STRATEGY_PERF_SNAPSHOT",
            source="CoreOrchestrator",
            payload={"strategies": strategy_perf_payload},
        )
        print(strategy_perf_event)
        cycle_ended_at = datetime.now(timezone.utc)
        self._run_analytics_authority(
            cycle_started_at=cycle_started_at,
            cycle_ended_at=cycle_ended_at,
            execution_output=execution_output or [],
        )
        print("[TEACH] >>> Storage stage — record decisions/results (conceptual).")
        print("[TEACH] Creating TradeRecord to capture stage outputs for review.")
        cycle_context = {
            "tick": tick,
            "session": get_current_market_session(),
            "cycle_started_at": cycle_started_at,
            "cycle_ended_at": cycle_ended_at,
        }
        try:
            trade_record = TradeRecord(
                scanner_output=scanner_results or [],
                pattern_output=pattern_results or [],
                strategy_output=strategy_output or [],
                decision_output=decision_output or [],
                risk_output=risk_output or [],
                execution_output=execution_output or [],
                trade_outcomes=trade_outcomes or [],
                performance_snapshot=performance_snapshot,
                regime_snapshot=regime_snapshot.to_payload() if regime_snapshot else None,
                regime_policy_decision=(
                    regime_policy_decision.to_payload() if regime_policy_decision else None
                ),
            )
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="STORAGE",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
                strategy_output=strategy_output,
                risk_output=risk_output,
                execution_output=execution_output,
                exit_results=exit_results,
                trade_outcomes=trade_outcomes,
            )
            self._trace_halt(
                reason_code="STORAGE_RECORD_EXCEPTION",
                message=str(exc),
                stage="STORAGE",
            )
            return False
        print("[TEACH] TradeRecord encapsulates the journey for teaching purposes.")
        try:
            storage_result = self.storage_engine.store_trade_record(
                trade_record,
                cycle_context=cycle_context,
                events=self.event_collector.snapshot_cycle(),
            )
        except Exception as exc:
            self._evaluate_runtime_safety(
                cycle_stage="STORAGE",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
                strategy_output=strategy_output,
                risk_output=risk_output,
                execution_output=execution_output,
                exit_results=exit_results,
                trade_outcomes=trade_outcomes,
                trade_record=trade_record,
            )
            self._trace_halt(
                reason_code="STORAGE_PERSIST_EXCEPTION",
                message=str(exc),
                stage="STORAGE",
            )
            return False
        if storage_result is None:
            print("[STORAGE] No storage action taken — placeholder outcome.")
        else:
            print(f"[STORAGE] Storage result: {storage_result}")
            print(
                "[EXECUTION][STORE] "
                f"status={'OK' if storage_result.ok else 'FAIL'} "
                f"records={len(execution_output or [])} "
                f"events_persisted={getattr(storage_result, 'events_persisted', 'NA')}"
            )
        self._evaluate_runtime_safety(
            cycle_stage="STORAGE",
            stage_exception=None,
            scanner_results=scanner_results,
            pattern_results=pattern_results,
            strategy_output=strategy_output,
            risk_output=risk_output,
            execution_output=execution_output,
            exit_results=exit_results,
            trade_outcomes=trade_outcomes,
            trade_record=trade_record,
        )
        print("[TEACH] <<< Storage stage complete.")
        if self._stop_requested_at_boundary("STORAGE"):
            return False

        cycle_events = self.event_collector.snapshot_cycle()
        expected_events = len(cycle_events)
        storage_ok = True
        events_ok = True
        if self.storage_engine.enabled and self.storage_engine.backend == "sqlite":
            storage_ok = storage_result.ok
            events_ok = (
                storage_result.ok
                and storage_result.events_persisted == expected_events
            )
        intent_ok = self._last_intent_validation.get("ok", True)
        market_data_status, market_data_ok = self._resolve_market_data_status()

        print(
            "[VALIDATION][SUMMARY] "
            f"storage={'OK' if storage_ok else 'FAIL'} "
            f"intent={'OK' if intent_ok else 'FAIL'} "
            f"market_data={market_data_status} "
            f"events={'OK' if events_ok else 'FAIL'}"
        )
        if market_data_status == "FAIL":
            raise RuntimeError("Market data validation failed; halting cycle")
        if not all([storage_ok, intent_ok, market_data_ok, events_ok]):
            raise RuntimeError("Validation summary failed; halting cycle")

        print(
            "[SUMMARY] "
            f"scanner={len(scanner_results or [])} | "
            f"patterns={len(pattern_results or [])} | "
            f"trade_intents={len(strategy_output or [])} | "
            f"risk_decisions={len(risk_output or [])} | "
            f"execution_results={len(execution_output or [])}"
        )
        try:
            self._mark_open_trades_to_market()
        except Exception as exc:
            print(f"[LIFECYCLE][ERROR] stage=mark_to_market error={exc}")
        try:
            self._run_lifecycle_authority_overlay()
        except Exception as exc:
            print(f"[LIFECYCLE][ERROR] stage=authority_overlay error={exc}")
        self.execution_engine.emit_cycle_execution_summary()
        try:
            self._summarize_trade_lifecycle_session()
        except Exception as exc:
            print(f"[LIFECYCLE][ERROR] stage=summary error={exc}")

        print("[INFO] Orchestrator cycle complete (teaching-only).")
        cycle_snapshot = cycle_events
        all_snapshot = self.event_collector.snapshot_all()
        cycle_event_count = len(cycle_snapshot)
        all_event_count = len(all_snapshot)
        print(
            f"[EVENT_SUMMARY] Cycle produced {cycle_event_count} event(s) (cycle scope)"
        )
        print(
            f"[EVENT_SUMMARY] Run has {all_event_count} total event(s) (all cycles)"
        )
        print(
            f"[EVENT_SNAPSHOT] Captured "
            f"{len(cycle_snapshot)} events for replay"
        )
        for event in cycle_snapshot:
            print(
                f"[EVENT_SUMMARY] {event.timestamp} | {event.event_type} | {event.source}"
        )
        run_mode_value = self.run_mode.value
        opened_count = self.event_collector.cycle_count("TRADE_OPENED")
        closed_count = self.event_collector.cycle_count("TRADE_CLOSED")
        realised_pnl = f"{performance_snapshot.gross_pnl:.2f}"
        pnl_by_trader_type = performance_snapshot.by_trader_type
        print(
            "[CYCLE_SUMMARY] "
            f"opened={opened_count} "
            f"closed={closed_count} "
            f"realised_pnl={realised_pnl} "
            f"run_mode={run_mode_value} "
            f"tick={tick}"
        )
        pnl_by_trader_type_parts = [
            f"{trader_type}={bucket.get('gross_pnl', 0.0):.2f}"
            for trader_type, bucket in sorted(
                pnl_by_trader_type.items(), key=lambda item: item[0]
            )
        ]
        pnl_by_trader_type_summary = (
            " | ".join(pnl_by_trader_type_parts) if pnl_by_trader_type_parts else "N/A"
        )
        print("[PNL_BY_STRATEGY]")
        if not strategy_snapshots:
            print("N/A")
        else:
            for snapshot in strategy_snapshots:
                print(
                    f"{snapshot.strategy_name}: "
                    f"attempts={snapshot.attempts} "
                    f"opened={snapshot.opened} "
                    f"blocked={snapshot.blocked} "
                    f"closed={snapshot.closed} "
                    f"wins={snapshot.wins} "
                    f"losses={snapshot.losses} "
                    f"flats={snapshot.flats} "
                    f"win_rate={snapshot.win_rate:.2f} "
                    f"gross_pnl={snapshot.gross_pnl:.2f}"
                )
        print(f"[PNL_BY_TRADER_TYPE] {pnl_by_trader_type_summary}")
        try:
            check_invariants(all_snapshot)
            print("[INVARIANTS] OK")
        except EventInvariantError as exc:
            print(f"[INVARIANTS] FAILED: {exc}")
            self._evaluate_runtime_safety(
                cycle_stage="INVARIANTS",
                stage_exception=exc,
                scanner_results=scanner_results,
                pattern_results=pattern_results,
                strategy_output=strategy_output,
                risk_output=risk_output,
                execution_output=execution_output,
                exit_results=exit_results,
                trade_outcomes=trade_outcomes,
                trade_record=trade_record,
            )
            self._trace_halt(
                reason_code="INVARIANT_FAILURE",
                message=str(exc),
                stage="INVARIANTS",
            )
            return False
        print(
            f"[REPLAY] Replay selection — mode={self.replay_mode.value} "
            f"run_mode={run_mode_value}"
        )
        if self.run_mode in {RunMode.LIVE, RunMode.READ_ONLY}:
            print(
                "[REPLAY] Replay is locked down in LIVE/READ_ONLY — skipping replay"
            )
            return True
        events_for_replay = self.event_collector.get_events_for_replay(
            self.replay_mode
        )
        if (
            self.replay_mode == EventReplayMode.CYCLE
            and self.event_collector.cycle_count("TRADE_CLOSED") > 0
            and self.event_collector.cycle_count("TRADE_OPENED") == 0
        ):
            print(
                "[REPLAY] Cycle replay missing TRADE_OPENED context — "
                "falling back to run-scope events for invariant safety."
            )
            events_for_replay = all_snapshot
        if not events_for_replay:
            print("[REPLAY] No events selected for replay")
            return True
        self.replay_events(events_for_replay)
        return True

    def _merge_trade_intents(
        self,
        adapter_intents: List[TradeIntent],
        strategy_intents: List[TradeIntent],
    ) -> List[TradeIntent]:
        merged: Dict[Tuple[str, str], TradeIntent] = {}
        sources: Dict[Tuple[str, str], str] = {}

        def consider(intent: TradeIntent, source: str) -> None:
            key = (intent.symbol, intent.trader_type)
            current = merged.get(key)
            if current is None:
                merged[key] = intent
                sources[key] = source
                return
            if intent.confidence > current.confidence:
                merged[key] = intent
                sources[key] = source
                return
            if (
                intent.confidence == current.confidence
                and source == "adapter"
                and sources.get(key) != "adapter"
            ):
                merged[key] = intent
                sources[key] = source

        for intent in adapter_intents:
            consider(intent, "adapter")
        for intent in strategy_intents:
            consider(intent, "strategy")

        return [merged[key] for key in sorted(merged.keys())]

    def _annotate_trade_intents_with_regime(
        self,
        intents: List[TradeIntent],
        snapshot,
        policy_decision,
    ) -> List[TradeIntent]:
        if not snapshot:
            return intents
        annotated: List[TradeIntent] = []
        for intent in intents:
            annotated.append(
                replace(
                    intent,
                    regime_label=snapshot.label.value,
                    regime_confidence=snapshot.confidence,
                    regime_policy_applied=bool(
                        policy_decision.applied if policy_decision else False
                    ),
                    regime_notes=list(policy_decision.notes)
                    if policy_decision
                    else [],
                )
            )
        return annotated

    def _enforce_intent_identity(self, intents: List[TradeIntent]) -> List[TradeIntent]:
        enforced: List[TradeIntent] = []
        for intent in intents:
            strategy_name = str(getattr(intent, "strategy_name", "") or "UNKNOWN")
            strategy_prefix = str(
                getattr(intent, "strategy_prefix", None)
                or strategy_name.split("_")[0].split(" ")[0].upper()[:8]
                or "UNKNOWN"
            )
            setup_family_id = str(
                getattr(intent, "setup_family_id", None)
                or getattr(intent, "pattern_name", None)
                or "UNSPECIFIED_SETUP"
            )
            trigger_id = str(getattr(intent, "trigger_id", None) or getattr(intent, "intent_id", None) or f"{strategy_prefix}:TRIGGER")
            canonical = replace(
                intent,
                strategy_name=strategy_name,
                strategy_prefix=strategy_prefix,
                setup_family_id=setup_family_id,
                trigger_id=trigger_id,
            )
            enforced.append(canonical)
            print(
                "[IDENTITY] "
                f"symbol={canonical.symbol} strategy={canonical.strategy_name} "
                f"strategy_prefix={canonical.strategy_prefix} setup_family_id={canonical.setup_family_id} trigger_id={canonical.trigger_id}"
            )
        return enforced

    def _record_decision_trace_stage(self, stage: str, intents: List[TradeIntent], stage_payload: dict) -> None:
        for intent in intents:
            symbol = str(getattr(intent, "symbol", "")).upper()
            if not symbol:
                continue
            existing = self.decision_trace_store.by_symbol(symbol)
            if existing is None:
                trace = SymbolDecisionTrace(
                    symbol=symbol,
                    strategy_name=str(getattr(intent, "strategy_name", "UNKNOWN") or "UNKNOWN"),
                    strategy_prefix=str(getattr(intent, "strategy_prefix", "UNKNOWN") or "UNKNOWN"),
                    setup_family_id=str(getattr(intent, "setup_family_id", "UNSPECIFIED_SETUP") or "UNSPECIFIED_SETUP"),
                    trigger_id=str(getattr(intent, "trigger_id", "UNKNOWN_TRIGGER") or "UNKNOWN_TRIGGER"),
                    setup_id=str(getattr(intent, "pattern_name", None) or getattr(intent, "setup_family_id", "UNSPECIFIED_SETUP")),
                    decision_reason=str(getattr(intent, "rationale", "NONE") or "NONE"),
                )
                self.decision_trace_store.upsert(trace)
            self.decision_trace_store.update_stage(symbol, stage, stage_payload)
            print(
                "[TRACE][DECISION] "
                f"symbol={symbol} stage={stage} strategy={getattr(intent, 'strategy_name', 'UNKNOWN')} reason={getattr(intent, 'rationale', None) or 'NONE'}"
            )

    def _normalize_trade_intents(self, intents: List[TradeIntent]) -> List[TradeIntent]:
        intents_to_process = list(intents)
        injected_duplicates = 0
        if get_config("INTENT_DEDUP_SELFTEST_ENABLED") and intents_to_process:
            base_intent = intents_to_process[0]
            lowered_confidence = max((base_intent.confidence or 0.0) - 0.01, 0.0)
            duplicate = replace(base_intent, confidence=lowered_confidence)
            intents_to_process.append(duplicate)
            injected_duplicates = 1
            print(
                "[INTENT][SELFTEST] Injected duplicate intent for "
                f"symbol={base_intent.symbol} trader_type={base_intent.trader_type} "
                f"direction={base_intent.direction}"
            )
        before_count = len(intents_to_process)
        deduped: Dict[Tuple[str, str, str], TradeIntent] = {}
        for intent in intents_to_process:
            key = (intent.symbol, intent.trader_type, intent.direction)
            current = deduped.get(key)
            if current is None or intent.confidence > current.confidence:
                deduped[key] = intent

        dropped = len(intents_to_process) - len(deduped)
        for intent in intents_to_process:
            key = (intent.symbol, intent.trader_type, intent.direction)
            kept = deduped.get(key)
            if kept is None or kept is intent:
                continue
            self.event_collector.emit(
                event_type="INTENT_DROPPED_DUPLICATE",
                source="CoreOrchestrator",
                payload={
                    "symbol": intent.symbol,
                    "trader_type": intent.trader_type,
                    "direction": intent.direction,
                    "kept_confidence": kept.confidence,
                    "dropped_confidence": intent.confidence,
                    "reason": "Lower confidence duplicate dropped",
                },
            )

        normalized = list(deduped.values())
        normalized_keys = [
            (intent.symbol, intent.trader_type, intent.direction) for intent in normalized
        ]
        if len(set(normalized_keys)) != len(normalized_keys):
            self._last_intent_validation = {
                "ok": False,
                "before": before_count,
                "after": len(normalized),
                "dropped": dropped,
            }
            raise RuntimeError("Intent deduplication failed — duplicates remain")

        self.event_collector.emit(
            event_type="INTENT_NORMALISED",
            source="CoreOrchestrator",
            payload={
                "before_count": before_count,
                "after_count": len(normalized),
                "duplicates_dropped": dropped,
            },
        )
        print(
            "[INTENT][VALIDATION] Deduplication OK — "
            f"before={before_count} after={len(normalized)} duplicates_dropped={dropped}"
        )
        if get_config("INTENT_DEDUP_SELFTEST_ENABLED"):
            if injected_duplicates < 1 or dropped < injected_duplicates:
                raise RuntimeError(
                    "Intent dedup self-test failed — duplicates were not dropped"
                )
            print(
                "[INTENT][SELFTEST] injected_duplicates="
                f"{injected_duplicates} dropped={dropped} OK"
            )
        self._last_intent_validation = {
            "ok": True,
            "before": before_count,
            "after": len(normalized),
            "dropped": dropped,
        }
        return normalized

    @staticmethod
    def _assert_trade_ready_terminal_paths(
        *,
        execution_enabled: bool,
        trade_ready_terminal: dict[str, dict[str, bool]],
    ) -> None:
        if not execution_enabled or not trade_ready_terminal:
            return
        for symbol, terminal in trade_ready_terminal.items():
            if not terminal["blocked"] and not terminal["submitted"]:
                print(
                    "[EXECUTION][CRITICAL_MISS] "
                    f"symbol={symbol} reason=trade_ready_without_terminal_path"
                )
                raise RuntimeError(
                    f"CRITICAL: TRADE_READY reached terminal handling without block or order submission for {symbol}"
                )

    def _emit_execution_root_cause_summary(
        self,
        *,
        approved_intents_count: int,
        execution_received_count: int,
        submit_attempt_count: int,
        submit_success_count: int,
        dominant_block_reasons: dict[str, int],
    ) -> None:
        if approved_intents_count <= 0 or submit_attempt_count > 0:
            return
        dropped_before_submit = max(0, approved_intents_count - execution_received_count)
        reasons_sorted = sorted(
            dominant_block_reasons.items(),
            key=lambda item: (-item[1], item[0]),
        )
        reason_summary = ",".join(f"{reason}:{count}" for reason, count in reasons_sorted[:5]) or "NONE"
        broker_not_ready_count = sum(
            count
            for reason, count in dominant_block_reasons.items()
            if "BROKER" in reason.upper()
        )
        invalid_qty_count = sum(
            count
            for reason, count in dominant_block_reasons.items()
            if "QUANTITY" in reason.upper() or "QTY" in reason.upper()
        )
        duplicate_position_count = sum(
            count
            for reason, count in dominant_block_reasons.items()
            if "DUPLICATE_POSITION" in reason.upper()
        )
        print(
            "[EXECUTION][NO_ORDER_ROOT_CAUSE] "
            f"approved_intents_count={approved_intents_count} "
            f"execution_received_count={execution_received_count} "
            f"submit_attempt_count={submit_attempt_count} "
            f"submit_success_count={submit_success_count} "
            f"dominant_block_reasons={reason_summary} "
            f"intents_dropped_before_submit={dropped_before_submit} "
            f"broker_not_ready_count={broker_not_ready_count} "
            f"invalid_qty_count={invalid_qty_count} "
            f"duplicate_position_count={duplicate_position_count}"
        )

    def _run_startup_validations(self) -> None:
        print("[VALIDATION] Running startup validations")
        print("[VALIDATION] Config resolved")
        print(f"[VALIDATION] Effective run mode: {self.run_mode.value}")
        print(f"[VALIDATION] Scanner mode resolved: {self.scanner_mode}")
        print(f"[VALIDATION] Scanner data source: {get_config('SCANNER_DATA_SOURCE')}")
        if self.run_mode in {RunMode.LIVE, RunMode.READ_ONLY, RunMode.PAPER}:
            market_data_source = "IBKR"
            if self.run_mode == RunMode.READ_ONLY and self.market_data_hub is None:
                market_data_source = "MOCK_FALLBACK"
        else:
            market_data_source = "MOCK"
        execution_policy = "ALLOWED" if self.execution_enabled else "HARD DISABLED"
        print(f"[VALIDATION] Execution policy: {execution_policy}")
        print(f"[VALIDATION] Market data source: {market_data_source}")
        print(
            "[VALIDATION] IBKR API WRITE: "
            f"{'ENABLED' if self.ibkr_api_write_allowed else 'DISABLED'}"
        )
        print(
            "[VALIDATION] EXECUTION: "
            f"{'ENABLED' if self.execution_enabled else 'HARD DISABLED'}"
        )
        print(
            "[VALIDATION] ORDER ROUTING: "
            f"{'ALLOWED' if self.execution_enabled else 'BLOCKED'}"
        )
        if market_data_source == "IBKR":
            print("[VALIDATION] MARKET DATA: LIVE IBKR")
        broker_adapter = getattr(self.execution_engine, "broker", None)
        broker_name = (
            broker_adapter.name()
            if broker_adapter is not None and hasattr(broker_adapter, "name")
            else type(broker_adapter).__name__ if broker_adapter is not None else "NONE"
        )
        print(f"[VALIDATION] Broker adapter in use: {broker_name}")
        if (
            self.execution_enabled
            and self.run_mode == RunMode.LIVE
            and bool(get_config("IBKR_ORDER_TRANSLATION_ENABLED"))
            and not IBAPI_AVAILABLE
        ):
            raise RuntimeSafetyError(
                "IBKR_ORDER_TRANSLATION_ENABLED=true but ibapi is not installed. "
                "Install via: pip install ibapi"
            )
        if self.run_mode == RunMode.READ_ONLY:
            if market_data_source == "MOCK_FALLBACK":
                print("[VALIDATION][WARN] READ_ONLY using MOCK fallback market data.")
            elif "MOCK" in market_data_source:
                raise RuntimeError(
                    "Market data source resolved to MOCK under READ_ONLY conditions."
                )
            if isinstance(broker_adapter, SimBroker):
                raise RuntimeError("SimBroker instantiated under READ_ONLY conditions.")
        if self.run_mode == RunMode.READ_ONLY:
            print("[VALIDATION] READ_ONLY: live data enabled")
            print("[VALIDATION] READ_ONLY: execution disabled by design")
            if self.market_data_hub is None:
                print(
                    "[VALIDATION][WARN] READ_ONLY fallback active: "
                    "MarketDataHub unavailable."
                )
            elif not isinstance(self.price_feed, MarketDataPriceFeed):
                raise RuntimeError("READ_ONLY must use MarketDataPriceFeed")
        if self.storage_engine.enabled and self.storage_engine.backend == "sqlite":
            if self.storage_engine._store is None:
                raise RuntimeError("Storage engine failed to open SQLite store")
            print("[VALIDATION] Storage OK — SQLite opened")

    def _write_current_prep_artifact(self, symbols: list[str]) -> None:
        payload = self.prep_engine.build_artifact_payload(symbols)
        out_path = write_canonical_premarket_prep_artifact(payload)
        print(f"[PREP] artifact written path={out_path}")

    @staticmethod
    def _prep_symbols_from_config() -> list[str]:
        symbols_raw = get_config("SCANNER_SYMBOLS") or []
        symbols = [str(symbol).upper() for symbol in symbols_raw if str(symbol).strip()]
        if symbols:
            return symbols
        return ["SPY", "QQQ"]

    @staticmethod
    def _placeholder_prep_artifact(symbols: list[str]) -> dict[str, object]:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "symbols": [
                {
                    "symbol": symbol,
                    "premarket_high": None,
                    "premarket_low": None,
                    "gap": None,
                    "float": None,
                    "news_context": [],
                    "persisted_pct_change": None,
                    "persisted_rvol": None,
                    "persisted_volume": None,
                    "persisted_reference_label": None,
                    "persisted_session_label": None,
                    "persisted_asof": None,
                }
                for symbol in symbols
            ],
        }

    @staticmethod
    def _prep_material_state(payload: dict[str, object]) -> str:
        material = {k: v for k, v in payload.items() if k != "timestamp"}
        return json.dumps(material, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _prep_cadence_range_seconds(session: str) -> tuple[int, int]:
        session_key = (session or "CLOSED").upper()
        if session_key == "PRE":
            return (
                int(get_config("PREP_REFRESH_PRE_MIN_SECONDS")),
                int(get_config("PREP_REFRESH_PRE_MAX_SECONDS")),
            )
        if session_key in {"RTH", "REG", "REGULAR"}:
            return (
                int(get_config("PREP_REFRESH_REG_MIN_SECONDS")),
                int(get_config("PREP_REFRESH_REG_MAX_SECONDS")),
            )
        if session_key == "AH":
            return (
                int(get_config("PREP_REFRESH_AH_MIN_SECONDS")),
                int(get_config("PREP_REFRESH_AH_MAX_SECONDS")),
            )
        return (
            int(get_config("PREP_REFRESH_CLOSED_MIN_SECONDS")),
            int(get_config("PREP_REFRESH_CLOSED_MAX_SECONDS")),
        )

    def _prep_next_due_delta(self, session: str) -> timedelta:
        min_s, max_s = self._prep_cadence_range_seconds(session)
        low = max(1, min(min_s, max_s))
        high = max(low, max(min_s, max_s))
        return timedelta(seconds=int((low + high) / 2))

    def _schedule_next_prep_update(self, now: datetime, session: str) -> None:
        due_delta = self._prep_next_due_delta(session)
        self._prep_next_due_at = now + due_delta
        print(f"[PREP] scheduled update due in {due_delta}")

    def _maybe_run_scheduled_prep_update(self, now: datetime, session: str) -> None:
        if self._prep_update_thread and self._prep_update_thread.is_alive():
            return
        prep = getattr(self, "_ross_prep", None)
        if prep is not None and prep.entering_window(now):
            self._prep_next_due_at = now
        if self._prep_next_due_at is None:
            self._schedule_next_prep_update(now, session)
            return
        if now < self._prep_next_due_at:
            return

        def _worker() -> None:
            with self._prep_update_lock:
                symbols = self._prep_symbols_from_config()
                changed = False
                try:
                    session_mode = get_current_market_session()
                    if prep is not None:
                        from src.market_data.float_discovery_worker import get_float_discovery_worker
                        symbols = prep.prepare(
                            datetime.now(timezone.utc), symbols,
                            lambda: get_float_discovery_worker(get_config("SCANNER_FLOAT_CACHE_FILE")),
                        )
                    self.prep_engine.update_from_universe(symbols, reason="SCHEDULED_PREP_UPDATE")
                    print(f"[PREP] mode={session_mode} prepared_symbols={len(symbols)}")
                    payload = self.prep_engine.build_artifact_payload(symbols)
                    existing = load_canonical_premarket_prep_artifact() or {}
                    if self._prep_material_state(existing) != self._prep_material_state(payload):
                        out_path = write_canonical_premarket_prep_artifact(payload)
                        print(f"[PREP] artifact written path={out_path}")
                        changed = True
                    print(f"[PREP] update ran changed={changed}")
                except Exception as exc:
                    print(f"[PREP][ERROR] {exc} continuing")
                finally:
                    self._schedule_next_prep_update(datetime.now(timezone.utc), get_current_market_session())

        self._prep_update_thread = Thread(target=_worker, name="prep-update", daemon=True)
        self._prep_update_thread.start()

    def _ensure_premarket_prep_artifact(self) -> None:
        existing = load_canonical_premarket_prep_artifact()
        if existing:
            restored = self.prep_engine.hydrate_from_artifact(existing.get("symbols") or [])
            print(
                f"[PREP] hydrate ok path={CANONICAL_PREP_ARTIFACT_PATH} "
                f"restored_symbols={restored}"
            )
            self._schedule_next_prep_update(datetime.now(timezone.utc), get_current_market_session())
            return

        symbols = self._prep_symbols_from_config()
        placeholder = self._placeholder_prep_artifact(symbols)
        try:
            out_path = write_canonical_premarket_prep_artifact(placeholder)
            print(f"[PREP] placeholder artifact written path={out_path}")
        except Exception as exc:
            print(f"[PREP][ERROR] {exc} continuing")

        self._prep_next_due_at = datetime.now(timezone.utc)
        self._maybe_run_scheduled_prep_update(datetime.now(timezone.utc), get_current_market_session())

    def run_preparation_mode(self) -> None:
        session_context = resolve_market_session_context(datetime.now(timezone.utc))
        preparation_session = normalize_session_label(session_context.phase)
        print("PREPARATION MODE STARTED")
        print(f"[PREP] session={preparation_session}")
        print(f"[PREP] preparation_mode_active=True session_preserved={preparation_session == 'PRE'}")
        print("[PREP] discovering floats for top gainers")
        provider_override = MockScannerProvider() if self.run_mode == RunMode.PAPER else None
        _, scanner_policy = self._build_scanner_policy_for_strategy(self.primary_strategy_key, preparation_session)
        scanner_request = self._build_scanner_request(
            scanner_policy,
            strategy_name=self.primary_strategy_key,
            session_phase=preparation_session,
        )
        scanner_request = replace(scanner_request, requested_top_n=50)
        payload = run_scanner_cycle(
            mode="integrated",
            policy=scanner_policy,
            scanner_request=scanner_request,
            event_collector=self.event_collector,
            provider=provider_override,
            market_data_client=self.connection_manager.optional_client,
            disconnect_provider=provider_override is not None,
            forced_session_label=preparation_session,
            forced_session_source="PREPARATION_MODE_ACTIVE",
        )
        write_premarket_prep_artifact(
            mode=self.run_mode.value,
            session=preparation_session,
            scanner_payload=payload,
            watchlist_k=int(scanner_policy.watchlist_limit_k),
        )
        raw_symbols = payload.get("symbols") or payload.get("top_n_symbols") or [
            item.get("symbol") for item in payload.get("universe_top_n", []) if isinstance(item, dict)
        ]
        symbols = [str(symbol).upper() for symbol in raw_symbols if str(symbol).strip()][:50]
        float_provider = FloatProvider()
        success = 0
        missing = 0
        for symbol in symbols:
            value, source = float_provider.get_float(symbol)
            if value is not None and source != "UNKNOWN":
                success += 1
            else:
                missing += 1
        print(f"[FLOAT][SUMMARY] requested={len(symbols)} fetched_ok={success} missing={missing}")
        print("FLOAT DISCOVERY SUCCESS" if success > 0 else "FLOAT DISCOVERY WARNING")

    def _resolve_market_data_status(self) -> tuple[str, bool]:
        if self.scanner_mode == "TEACHING" or self.run_mode in {RunMode.SIM, RunMode.PAPER}:
            return "N/A", True
        diagnostics = self.last_scanner_watchlist_payload.get("diagnostics", {})
        provider_source = diagnostics.get("provider_source")
        provider_error = diagnostics.get("provider_error")
        provider_fallback = diagnostics.get("provider_fallback")
        if provider_error or provider_fallback:
            return "DEGRADED", True
        if provider_source == "MOCK":
            return "DEGRADED", True
        if provider_source:
            return "OK", True
        return "DEGRADED", True

    def _handle_fault(self, exc: Exception) -> bool:
        fault = classify_exception(exc)
        fault_event = self.event_collector.emit(
            event_type="FAULT_DETECTED",
            source="Orchestrator",
            payload=fault_to_payload(fault, self.run_mode),
        )
        print(fault_event)
        action = decide_recovery_action(fault, self.run_mode)
        action_payload = fault_to_payload(fault, self.run_mode, action)
        fallback_reason = None
        if action in (RecoveryAction.RETRY, RecoveryAction.SKIP_STAGE):
            fallback_reason = f"FAULT_{action.value}_NOT_IMPLEMENTED"
            action = RecoveryAction.ABORT_CYCLE
            action_payload["fallback_reason"] = fallback_reason
        action_payload["effective_action"] = action.value
        action_event = self.event_collector.emit(
            event_type="FAULT_ACTION_TAKEN",
            source="Orchestrator",
            payload=action_payload,
        )
        print(action_event)

        if action == RecoveryAction.IGNORE:
            print("[FAULT] Action=IGNORE — continuing cycle execution.")
            return True
        if action == RecoveryAction.SKIP_CYCLE:
            print("[FAULT] Action=SKIP_CYCLE — skipping the remainder of this cycle.")
            return True
        if action == RecoveryAction.DEGRADE_MODE:
            print("[FAULT] Action=DEGRADE_MODE — entering degraded mode but continuing.")
            self._degraded = True
            return True
        if action == RecoveryAction.ABORT_CYCLE:
            reason_code = fallback_reason or "FAULT_ABORT_CYCLE"
            print(f"[FAULT] Action=ABORT_CYCLE Reason={reason_code} — aborting current cycle safely.")
            self._trace_halt(
                reason_code=reason_code,
                message=fault.message,
                stage="FAULT",
            )
            return False
        if action == RecoveryAction.HALT_SYSTEM:
            print("[FAULT] Action=HALT_SYSTEM — halting orchestrator safely.")
            mode = (
                StopMode.PANIC
                if self.run_mode in {RunMode.LIVE, RunMode.READ_ONLY}
                else StopMode.GRACEFUL
            )
            self._request_stop(
                mode,
                reason=f"Fault: {fault.message}",
                source="FaultRecovery",
            )
            self._trace_halt(
                reason_code="FAULT_HALT_SYSTEM",
                message=fault.message,
                stage="FAULT",
            )
            return False
        return False

    def _emit_ops_summary(self) -> None:
        opened = self.event_collector.count("TRADE_OPENED")
        closed = self.event_collector.count("TRADE_CLOSED")
        intents = self.event_collector.count("INTENT_NORMALISED")
        if not any([opened, closed, intents]):
            return
        realised_pnl = self.event_collector.sum_realised_pnl()
        commissions = 0.0
        for event in self.event_collector.filter_by_type("TRADE_CLOSED"):
            payload = event.payload or {}
            try:
                commissions += float(payload.get("commission", 0.0))
            except (TypeError, ValueError):
                continue
        watchlist = list(self.last_scanner_watchlist_payload.get("watchlist_k_symbols", []))
        focus = list(self.last_scanner_watchlist_payload.get("focus_m_symbols", []))
        if not watchlist:
            watchlist = self._symbols_from_candidates(
                list(self.last_scanner_watchlist_payload.get("watchlist_k", []))
            )
        if not focus:
            focus = self._symbols_from_candidates(
                list(self.last_scanner_watchlist_payload.get("focus_m", []))
            )
        ny_date = to_ny_time(datetime.now(timezone.utc)).date().isoformat()
        summary = {
            "asof_date_ny": ny_date,
            "run_mode": self.run_mode.value,
            "scanner": {
                "symbols_scanned": len(self.last_scanner_watchlist_payload.get("symbols", [])),
                "watchlist_size": len(watchlist),
                "focus_size": len(focus),
                "last_watchlist_hash": self.storage_engine.last_watchlist_hash,
            },
            "trades": {
                "opened": opened,
                "closed": closed,
                "realised_pnl": realised_pnl,
                "commissions": round(commissions, 2),
            },
            "risk": {
                "daily_loss_warning_date": self._daily_loss_warning_date,
                "daily_loss_hard_stop_date": self._daily_loss_hard_stop_date,
                "circuit_breakers_tripped": len(self.stop_controller.breaker_snapshot()),
            },
        }
        print("[OPS][SUMMARY]", summary)
        report_dir = "data/reports/ops"
        os.makedirs(report_dir, exist_ok=True)
        report_path = os.path.join(report_dir, f"{ny_date}_ops_summary.json")
        try:
            from src.ibkr.evidence_safety import write_json
            write_json(report_path, summary)
        except Exception as exc:
            print(f"[OPS][SUMMARY] Failed to write report: {exc}")
            raise

    def _trade_exit_shutdown_context(self) -> ShutdownExecutionContext:
        """Read existing ownership before any shutdown hook disconnects a provider.

        Retained native records (including historical records) conservatively
        preclude teaching closure. Missing or inconsistent facts are unknown,
        never evidence that a broker-backed position has become flat.
        """
        try:
            execution = self.execution_engine
            run_mode = self.run_mode
            if not isinstance(run_mode, RunMode) or execution.run_mode != run_mode:
                return ShutdownExecutionContext()
            provider = execution._provider
            simulator = False
            if isinstance(provider, PaperExecutionProvider):
                if (not isinstance(provider.broker, SimBroker)
                        or provider.is_live() is not False
                        or provider.run_mode != run_mode
                        or provider.broker.run_mode != run_mode
                        or run_mode not in {RunMode.SIM, RunMode.PAPER}):
                    return ShutdownExecutionContext()
                simulator = True
            elif isinstance(provider, IbkrExecutionProvider):
                if (provider.is_live() is not True or provider.run_mode != run_mode
                        or run_mode not in {RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY}):
                    return ShutdownExecutionContext()
            elif provider is None and execution.execution_enabled is False:
                simulator = run_mode == RunMode.SIM
            else:
                return ShutdownExecutionContext()

            records = execution._selected_order_records()
            positions = execution.position_records
            pending = execution.pending_book.count()
            quarantined = execution._native_quarantined
            capital = execution.capital_authority
            allocation = execution.strategy_allocation_authority
            if (not isinstance(records, dict) or not isinstance(positions, dict)
                    or type(pending) is not int or pending < 0
                    or type(quarantined) is not bool):
                return ShutdownExecutionContext()
            scoped_capital = capital.capital_scope is not None
            if scoped_capital:
                # Enrollment itself is retained authority; do not load/recover
                # a scoped projection as part of shutdown classification.
                reservations = True
            else:
                capital_reservations = capital.active_reservations
                allocation_reservations = allocation.active_reservations
                if (not isinstance(capital_reservations, dict)
                        or not isinstance(allocation_reservations, dict)):
                    return ShutdownExecutionContext()
                reservations = bool(capital_reservations or allocation_reservations)
            # Position records, retries and local reservations also belong to
            # the deterministic simulator. They are not native provenance.
            # Native records/quarantine and scoped authority still veto even
            # if the currently resolved provider is a simulator.
            retained = bool(records or quarantined or execution._native_state is not None
                or scoped_capital or (not simulator and (positions or pending or reservations)))
            return ShutdownExecutionContext(run_mode, simulator, retained)
        except Exception:
            return ShutdownExecutionContext()

    def _await_paper_release_shutdown(self, proof) -> str:
        from src.ibkr.evidence_safety import write_json

        directory = os.environ.get("PR1090_EVIDENCE_DIR")
        def log(message):
            try:
                print(f"[PAPER_RELEASE][SHUTDOWN] {message}", flush=True)
            except OSError:
                pass  # Lost console output cannot terminate retained management.

        last_gate = None
        while True:
            try:
                ready, gate = self.execution_engine.paper_release_shutdown_step(
                    read_positions=lambda: self._collect_and_bind_position_scope(
                        as_of=datetime.now(timezone.utc), broker_connection_ready=True),
                    result_processor=lambda result: self._apply_execution_results_to_trade_management([result]))
                if ready:
                    # Consume the last scoped observation at the execution
                    # shutdown hook, before any evidence I/O or other cleanup.
                    self.execution_engine.shutdown()
            except KeyboardInterrupt:
                ready, gate = False, "PAPER_RELEASE_SHUTDOWN_MANUAL_HANDOFF_REQUIRED"
            except Exception as exc:
                log(f"unresolved observation: {type(exc).__name__}: {exc}")
                detail = str(exc)
                known = {"PAPER_RELEASE_SHUTDOWN_LATE_ENTRY_ACTIVITY", "PAPER_RELEASE_SHUTDOWN_FINAL_SCOPE_CHANGED",
                         "PAPER_RELEASE_SHUTDOWN_PROTECTION_CHANGED", "PAPER_RELEASE_SHUTDOWN_CALLBACK_IN_FLIGHT",
                         "PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE",
                         "PAPER_RELEASE_SHUTDOWN_EXTERNAL_INVENTORY_MISMATCH",
                         "PAPER_RELEASE_SHUTDOWN_ACCOUNT_ORDERS_CONFLICT",
                         "PAPER_RELEASE_SHUTDOWN_EXTERNAL_INVENTORY_UNCERTAIN"}
                ready, gate = False, detail if detail in known else "PAPER_RELEASE_SHUTDOWN_OBSERVATION_UNAVAILABLE"
            if gate != last_gate:
                status = ("PAPER_RELEASE_SHUTDOWN_RESOLVED" if ready
                          else "PAPER_RELEASE_SHUTDOWN_HANDOFF_ACTIVE")
                try:
                    proof.record(status, gate=gate, management_continues=not ready)
                except Exception as exc:
                    log(f"event evidence unavailable: {exc}")
                log(f"status={status} gate={gate}")
                if directory:
                    try:
                        write_json(Path(directory) / "pending-entry-handoff.json", {
                            "status": status, "gate": gate, "runtime_pid": os.getpid(),
                            "management_continues": not ready,
                        })
                    except Exception as exc:
                        log(f"evidence unavailable: {exc}")
                last_gate = gate
            if ready:
                journal = getattr(self, "_ross_journal", None)
                if journal is not None:
                    journal.record_resolution(gate, self.execution_engine)
                return gate
            try:
                time.sleep(1)
            except KeyboardInterrupt:
                # Repeated console control cannot certify absence of a fill.
                continue

    def _shutdown(self, mode: StopMode) -> None:
        from src.ibkr.shutdown_evidence import ShutdownEvidence, reset_scanner, disconnect_manager
        from src.ibkr.evidence_safety import finish_console_protection

        # Reconcile the caller's request with the current monotonic authority;
        # a captured GRACEFUL argument must never select graceful work after PANIC.
        self.stop_controller.request_stop(mode, reason="Shutdown finalization", source="CoreOrchestrator")
        resolved_mode = self.stop_controller.stop_mode()
        if resolved_mode is None:
            raise RuntimeError("Shutdown requires an authoritative stop mode")
        if getattr(self, "_shutdown_finished", False):
            previous = self.shutdown_evidence.events
            if resolved_mode != StopMode.PANIC or any(
                row["event"] == "PANIC_STOP_REQUESTED" for row in previous
            ):
                return
        proof = ShutdownEvidence()
        self.shutdown_evidence = proof
        paper_gate = None
        controlled = getattr(self, "_paper_release", None) is not None
        def shutdown_execution():
            nonlocal paper_gate
            if controlled:
                paper_gate = self._await_paper_release_shutdown(proof)
            else:
                self.execution_engine.shutdown()

        def drain_controlled_execution():
            # ShutdownEvidence records hook failures and continues. Controlled
            # shutdown must never advance to another disconnect-capable hook
            # unless the native owner has affirmatively completed its drain.
            while paper_gate is None:
                try:
                    proof.attempt("execution_engine.shutdown", shutdown_execution)
                except (Exception, KeyboardInterrupt):
                    pass
                if paper_gate is None:
                    try:
                        time.sleep(1)
                    except KeyboardInterrupt:
                        pass
        if resolved_mode == StopMode.PANIC:
            from src.ibkr.shutdown_evidence import REQUIRED_HOOKS

            # Emergency bookkeeping stays in memory: no nonessential hook or
            # blocking evidence I/O may delay the essential execution shutdown.
            # Missing durable graceful proof deliberately fails certification.
            if not controlled:
                self._shutdown_finished = True
            proof.record("PANIC_STOP_REQUESTED", mode="PANIC", completed=True)
            proof.record("SHUTDOWN_STARTED", mode="PANIC", completed=True)
            maintenance = getattr(self, "_news_maintenance", None)
            if maintenance is not None:
                maintenance.stop.set()
            if controlled:
                drain_controlled_execution()
                self._shutdown_finished = True
            else:
                proof.attempt("execution_engine.shutdown", shutdown_execution)
            execution_shutdown_complete = proof.hooks[-1]["completed"]
            for name in REQUIRED_HOOKS:
                if name == "execution_engine.shutdown":
                    continue
                row = {"hook": name, "attempted": False, "completed": False,
                       "skipped": True, "reason": "PANIC"}
                proof.hooks.append(row)
                proof.record("SHUTDOWN_HOOK", **row)
            proof.record("SHUTDOWN_COMPLETE", mode="PANIC",
                         completed=execution_shutdown_complete)
            return

        proof.record("GRACEFUL_STOP_REQUESTED", completed=(
            self.stop_controller.is_stop_requested() and resolved_mode == StopMode.GRACEFUL))
        trade_exit_context = self._trade_exit_shutdown_context()

        def emit_shutdown(event_type, payload):
            try:
                self.event_collector.emit(event_type=event_type, source="CoreOrchestrator",
                                          payload=payload, include_cycle=False)
                return True
            except Exception as exc:
                proof.hooks.append({"hook": "event_collector." + event_type,
                                    "attempted": True, "completed": False,
                                    "error_type": type(exc).__name__})
                return False

        started = emit_shutdown("SHUTDOWN_STARTED", self._stop_payload(resolved_mode))
        proof.record("SHUTDOWN_STARTED", completed=started,
                     news_maintenance_owned=getattr(self, "_news_maintenance", None) is not None)
        if controlled:
            drain_controlled_execution()
        maintenance = getattr(self, "_news_maintenance", None)
        if maintenance is not None:
            proof.attempt("news_maintenance.shutdown", maintenance.close)
        hooks = [
            ("ops_summary", self._emit_ops_summary),
            ("learning_scheduler", self.learning_scheduler.on_shutdown),
        ]
        if not controlled:
            hooks.append(("execution_engine.shutdown", shutdown_execution))
        if paper_gate in (None, "PAPER_RELEASE_SHUTDOWN_NO_ENTRY"):
            hooks.append(("trade_exit_engine.shutdown", lambda: self.trade_exit_engine.shutdown(
                execution_context=trade_exit_context)))
        else:
            # The native drain has its own affirmative terminal/management
            # evidence. Teaching closure has no work on retained broker state.
            proof.record("PAPER_RELEASE_NATIVE_OWNERSHIP_RETAINED", gate=paper_gate)
        hooks.append(("storage_engine.shutdown", self.storage_engine.shutdown))
        if paper_gate != "PAPER_RELEASE_SHUTDOWN_FILL_PROTECTED":
            hooks.append(("active_trade_registry.verify_empty", self.trade_registry.verify_empty))
        hooks.extend([
            ("scanner_reset", reset_scanner),
            ("manager_disconnect", disconnect_manager),
        ])
        for name, function in hooks:
            proof.attempt(name, function)
            row = proof.hooks[-1]
            if not row["completed"]:
                emit_shutdown("SHUTDOWN_HOOK_FAILED",
                    {**self._stop_payload(resolved_mode), "hook": name,
                     "exception_type": row.get("error_type", "IncompleteHook"),
                     "exception_message": row.get("error", "Incomplete hook"),
                     "fault_category": "STATE", "fault_severity": "CRITICAL"})
        emit_shutdown("SHUTDOWN_COMPLETE", self._stop_payload(resolved_mode))
        proof.attempt("event_collector.flush_summary", self.event_collector.flush_summary)
        proof.attempt("console_flush", finish_console_protection)
        proof.record("SHUTDOWN_COMPLETE", completed=all(row["completed"] for row in proof.hooks))
        directory = os.environ.get("PR1090_EVIDENCE_DIR")
        if directory:
            proof.flush(directory)
            proof.record("TERMINAL_FLUSHED", completed=True)
            proof.flush(directory)
        self._shutdown_finished = True

    def _evaluate_runtime_safety(
        self,
        cycle_stage: Optional[str],
        stage_exception: Optional[BaseException] = None,
        scanner_results: Optional[list] = None,
        pattern_results: Optional[list] = None,
        strategy_output: Optional[list] = None,
        risk_output: Optional[list] = None,
        execution_output: Optional[list] = None,
        exit_results: Optional[list] = None,
        trade_outcomes: Optional[list] = None,
        trade_record: Optional[TradeRecord] = None,
    ) -> None:
        """
        Enforce runtime safety gates.

        In LIVE mode, any violation halts the system immediately.
        In PAPER, violations raise an exception for visibility.
        """

        if self.stop_controller.is_stop_requested() or self._halted:
            print("[SAFETY] Orchestrator already halted — ignoring subsequent stages.")
            return

        violations: List[str] = []
        duplicate_keys: Set[Tuple[str, str]] = set()
        known_stages = {
            "CYCLE_START",
            "SCANNER",
            "PATTERN",
            "STRATEGY",
            "INTENT_NORMALISATION",
            "RISK",
            "EXECUTION",
            "EXIT_SIGNALS",
            "TRADE_EXIT",
            "STORAGE",
            "INVARIANTS",
        }
        stage_label = cycle_stage or "UNKNOWN"

        if (
            self.run_mode in {RunMode.LIVE, RunMode.READ_ONLY}
            and self.replay_mode != EventReplayMode.OFF
        ):
            violations.append("Replay requested while in LIVE/READ_ONLY mode")
        current_mode = get_run_mode()
        if current_mode != self.run_mode:
            violations.append(
                "Run mode drift detected "
                f"(resolved={self.run_mode.value} current={current_mode.value})"
            )
        if self.run_mode == RunMode.LIVE and isinstance(
            self.sim_clock, SimClock
        ):
            violations.append("Deterministic SimClock detected in LIVE mode")
        if self.run_mode == RunMode.LIVE and isinstance(
            self.price_feed, DeterministicPriceFeed
        ):
            print(
                "[SAFETY][WARN] Deterministic price feed detected in LIVE; "
                "continuing in degraded mode."
            )
            self._degraded = True

        active_trades = self.trade_registry.snapshot()
        if len(active_trades) < 0:
            violations.append("Active trade count is negative (undefined state)")
        seen_keys: Set[Tuple[str, str]] = set()
        for trade in active_trades:
            key = (trade.symbol, trade.trader_type)
            if key in seen_keys:
                duplicate_keys.add(key)
            seen_keys.add(key)
        if duplicate_keys:
            duplicates_display = ", ".join(sorted(f"{s}:{t}" for s, t in duplicate_keys))
            violations.append(
                f"Duplicate active trade keys detected: {duplicates_display}"
            )

        if cycle_stage not in known_stages:
            violations.append("Orchestrator entered an undefined stage")

        if stage_exception is not None:
            violations.append(
                f"Unhandled exception in stage {stage_label}: {stage_exception}"
            )

        if not violations:
            return

        payload = {
            "stage": stage_label,
            "run_mode": self.run_mode.value,
            "replay_mode": getattr(self.replay_mode, "value", str(self.replay_mode)),
            "violations": violations,
        }
        if duplicate_keys:
            payload["duplicate_keys"] = list(duplicate_keys)
        if stage_exception is not None:
            payload["exception_type"] = type(stage_exception).__name__
            payload["exception_message"] = str(stage_exception)

        print(f"[SAFETY] Violations detected at stage={stage_label}: {violations}")
        violation_event = self.event_collector.emit(
            event_type="RUNTIME_SAFETY_VIOLATION",
            source="CoreOrchestrator",
            payload=payload,
        )
        print(violation_event)

        if self.run_mode in {RunMode.LIVE, RunMode.READ_ONLY}:
            print(
                "[SAFETY] LIVE/READ_ONLY mode violation — entering deterministic safe halt."
            )
            self._trace_halt(
                reason_code="RUNTIME_SAFETY_VIOLATION",
                message="; ".join(violations),
                stage=stage_label,
            )
            self._request_stop(
                StopMode.PANIC,
                reason="Runtime safety violation",
                source="RuntimeSafety",
            )
            return

        raise RuntimeSafetyError("; ".join(violations))


def _log_tha_source(symbol: str, source: str, segment_count: int) -> None:
    print(f"[THA][SOURCE] symbol={symbol} source={source} segments={segment_count}")
