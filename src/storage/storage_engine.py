"""
Storage engine for durable persistence and audit-ready storage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
import socket
from typing import Any
from uuid import uuid4

from src.config.config_resolver import get_config, get_config_snapshot
from src.config.runtime_config import (
    get_event_replay_mode,
    get_persistence_backend,
    get_persistence_enabled,
    get_persistence_jsonl_mirror_enabled,
    get_persistence_sqlite_path,
    get_persist_flush_each_cycle,
    get_audit_hash_chain_enabled,
    get_audit_verify_on_start,
    get_run_mode,
    get_ibkr_client_id,
    get_ibkr_default_currency,
    get_ibkr_default_exchange,
    get_ibkr_host,
    get_ibkr_market_data_type,
    get_ibkr_max_symbols_per_cycle,
    get_ibkr_order_translation_enabled,
    get_ibkr_port,
    get_ibkr_readonly_enabled,
    get_ibkr_snapshot_timeout_seconds,
)
from src.config.system_config import ACTIVE_SESSIONS, CYCLE_SLEEP_SECONDS, get_current_market_session
from src.models.data_models import TradeRecord
from src.storage.serialization import canonical_json, compute_audit_hash, to_jsonable
from src.storage.sqlite_store import SCHEMA_VERSION, SQLiteStore, now_iso
from src.utils.time_utils import to_ny_time


@dataclass
class StorageResult:
    ok: bool
    run_id: str
    cycle_id: str | None
    trade_record_id: str | None
    events_persisted: int
    warnings: list[str]
    error: str | None = None


class StorageEngine:
    """SQLite-backed storage engine with audit hash chain support."""

    def __init__(self, *, local_cooldown_mode: str | None = None) -> None:
        self.enabled = get_persistence_enabled(default=True)
        self.backend = get_persistence_backend(default="sqlite")
        self.sqlite_path = self._resolve_sqlite_path()
        self.jsonl_mirror_enabled = get_persistence_jsonl_mirror_enabled(default=False)
        self.audit_hash_chain_enabled = get_audit_hash_chain_enabled(default=True)
        self.audit_verify_on_start = get_audit_verify_on_start(default=False)
        self.flush_each_cycle = get_persist_flush_each_cycle(default=True)
        self.run_id = str(uuid4())
        self._seq = 0
        self._last_hash = "GENESIS"
        self.last_watchlist_hash: str | None = None
        self._store: SQLiteStore | None = None
        if self.enabled and self.backend == "sqlite":
            print(f"[STORAGE] SQLite path resolved to {self.sqlite_path}")
            self._store = SQLiteStore(
                self.sqlite_path,
                commit_each_write=self.flush_each_cycle,
                **({"local_cooldown_mode": local_cooldown_mode}
                   if local_cooldown_mode is not None else {}),
            )
            self._store.initialize_schema()
            self._insert_run()
            if self.audit_verify_on_start:
                self._verify_latest_run()
        print("[BOOT] StorageEngine initialised")

    def _resolve_sqlite_path(self) -> str:
        raw_path = get_persistence_sqlite_path(default="data/ibkr_system.db")
        resolved = self._resolve_repo_relative_path(raw_path)
        if resolved.endswith("ibkr_system.db"):
            legacy = resolved.replace("ibkr_system.db", "ibkr_system.sqlite")
            if not os.path.exists(resolved) and os.path.exists(legacy):
                print(
                    "[STORAGE][WARN] Using legacy sqlite filename ibkr_system.sqlite; "
                    "consider renaming to ibkr_system.db"
                )
                return legacy
        return resolved

    @staticmethod
    def _resolve_repo_relative_path(path: str) -> str:
        if os.path.isabs(path):
            return os.path.abspath(path)
        repo_root = StorageEngine._find_repo_root()
        return os.path.abspath(os.path.join(repo_root, path))

    @staticmethod
    def _find_repo_root() -> str:
        current = os.path.abspath(os.path.dirname(__file__))
        while True:
            marker = os.path.join(current, "SYSTEM_STATE.md")
            if os.path.exists(marker):
                return current
            parent = os.path.dirname(current)
            if parent == current:
                return os.path.abspath(os.path.dirname(__file__))
            current = parent

    def _insert_run(self) -> None:
        if not self._store:
            return
        run_mode = get_run_mode()
        event_replay_mode = get_event_replay_mode(run_mode)
        resolved_config = get_config_snapshot()
        resolved_config_json = canonical_json(
            resolved_config,
            allow_fallback=True,
        )
        config_fingerprint = hashlib.sha256(resolved_config_json.encode("utf-8")).hexdigest()
        started_at = now_iso()
        run_data = {
            "run_id": self.run_id,
            "started_at": started_at,
            "started_at_utc": started_at,
            "ended_at": None,
            "ended_at_utc": None,
            "hostname": socket.gethostname(),
            "user": getpass.getuser(),
            "app_version": get_config("APP_VERSION"),
            "git_sha": get_config("GIT_SHA"),
            "run_mode": run_mode.value,
            "effective_run_mode": run_mode.value,
            "event_replay_mode": event_replay_mode.value,
            "resolved_config_json": resolved_config_json,
            "config_fingerprint": config_fingerprint,
            "schema_version": SCHEMA_VERSION,
            "system_version": get_config("APP_VERSION"),
            "created_at": now_iso(),
        }
        self._store.insert_run(run_data)

    def _verify_latest_run(self) -> None:
        if not self._store:
            return
        runs = self._store.list_runs()
        if not runs:
            return
        latest_run_id = runs[-1]["run_id"]
        result = self._store.verify_audit_chain(latest_run_id)
        if result.ok:
            print(f"[AUDIT] Verified audit chain for run_id={latest_run_id}")
        else:
            print(
                "[AUDIT][WARN] Audit verification failed "
                f"run_id={latest_run_id} seq={result.first_bad_seq} reason={result.reason}"
            )

    def store_trade_record(
        self,
        trade_record: TradeRecord,
        *,
        cycle_context: dict[str, Any] | None = None,
        events: list[Any] | None = None,
    ) -> StorageResult:
        if not self.enabled:
            return StorageResult(
                ok=False,
                run_id=self.run_id,
                cycle_id=None,
                trade_record_id=None,
                events_persisted=0,
                warnings=["Persistence disabled"],
            )
        if self.backend != "sqlite" or self._store is None:
            return StorageResult(
                ok=False,
                run_id=self.run_id,
                cycle_id=None,
                trade_record_id=None,
                events_persisted=0,
                warnings=[f"Unsupported backend: {self.backend}"],
            )
        warnings: list[str] = []
        fallback_handler = lambda obj: warnings.append(
            f"Fallback serialization for type {type(obj).__name__}"
        )
        cycle_context = cycle_context or {}
        cycle_id = str(uuid4())
        tick = cycle_context.get("tick")
        session = cycle_context.get("session") or get_current_market_session()
        cycle_started_at = cycle_context.get("cycle_started_at")
        cycle_ended_at = cycle_context.get("cycle_ended_at")
        warnings_json = canonical_json(warnings, allow_fallback=True)
        cycle_data = {
            "cycle_id": cycle_id,
            "run_id": self.run_id,
            "tick": tick,
            "session": session,
            "market_session": session,
            "cycle_started_at": _ensure_iso(cycle_started_at),
            "cycle_ended_at": _ensure_iso(cycle_ended_at),
            "scanner_n": len(trade_record.scanner_output or []),
            "scanner_candidates_count": len(trade_record.scanner_output or []),
            "patterns_n": len(trade_record.pattern_output or []),
            "patterns_count": len(trade_record.pattern_output or []),
            "signals_count": 0,
            "intents_n": len(trade_record.strategy_output or []),
            "intents_count": len(trade_record.strategy_output or []),
            "risk_n": len(trade_record.risk_output or []),
            "risk_decisions_count": len(trade_record.risk_output or []),
            "exec_n": len(trade_record.execution_output or []),
            "execution_results_count": len(trade_record.execution_output or []),
            "closed_n": len(trade_record.trade_outcomes or []),
            "trade_outcomes_count": len(trade_record.trade_outcomes or []),
            "warnings_json": warnings_json,
            "created_at": now_iso(),
        }
        try:
            self._store.insert_cycle(cycle_data)
            persisted_events = self._persist_events(
                cycle_id,
                tick,
                events or [],
                warnings,
                fallback_handler,
            )
            trade_record_id = self._persist_trade_record(
                cycle_id,
                trade_record,
                tick,
                warnings,
                fallback_handler,
            )
            trades_persisted = self._persist_trades(
                cycle_id,
                trade_record,
                warnings,
                fallback_handler,
                cycle_ended_at,
            )
            execution_persisted = self._persist_execution_results(
                cycle_id,
                trade_record,
                warnings,
                fallback_handler,
            )
            outcomes_persisted = self._persist_trade_outcomes(
                cycle_id,
                trade_record,
                warnings,
                fallback_handler,
                cycle_ended_at,
            )
            snapshot_persisted = self._persist_performance_snapshot(
                cycle_id,
                trade_record,
                tick,
                warnings,
                fallback_handler,
            )
            if warnings and self._store:
                self._store.update_cycle_warnings(
                    cycle_id,
                    canonical_json(warnings, allow_fallback=True),
                )
        except Exception as exc:
            print(f"[STORAGE][ERROR] Persistence failure: {exc}")
            return StorageResult(
                ok=False,
                run_id=self.run_id,
                cycle_id=cycle_id,
                trade_record_id=None,
                events_persisted=0,
                warnings=warnings,
                error=str(exc),
            )
        if not self.flush_each_cycle:
            self._store.commit()
        return StorageResult(
            ok=True,
            run_id=self.run_id,
            cycle_id=cycle_id,
            trade_record_id=trade_record_id,
            events_persisted=persisted_events,
            warnings=warnings
            + ([f"Trades persisted: {trades_persisted}"] if trades_persisted else [])
            + (
                [f"Execution results persisted: {execution_persisted}"]
                if execution_persisted
                else []
            )
            + ([f"Trade outcomes persisted: {outcomes_persisted}"] if outcomes_persisted else [])
            + (
                [f"Performance snapshots persisted: {snapshot_persisted}"]
                if snapshot_persisted
                else []
            ),
        )

    def store_management_state(self, state_id: str, payload: dict[str, Any]) -> None:
        """Durable pre-dispatch state in the existing lifecycle store and run."""
        if not self.enabled or self.backend != "sqlite" or not self._store:
            raise RuntimeError("management_state_persistence_unavailable")
        self.store_lifecycle_transition({
            "transition_id": state_id, "run_id": self.run_id,
            "strategy_owner": "RossMomentumStrategyV1", "intent": "RELATIONSHIP_STATE",
            "reason_code": "BULL_FLAG_MICRO_2R_V1", "reason": json.dumps(payload, default=str, sort_keys=True),
            "transition_seq": 0, "timestamp": now_iso(),
        })
        self._store.connection.commit()

    def store_execution_order_state(self, state_id: str, payload: dict, *, expected: dict | None) -> None:
        """CAS-owned request/quarantine state; not a financial effect receipt."""
        if not self.enabled or self.backend != "sqlite" or not self._store:
            raise RuntimeError("native_order_storage_unavailable")
        self._store.store_execution_order_state(state_id, payload, expected=expected, run_id=self.run_id)

    def fetch_management_state(self, state_id: str) -> dict[str, Any] | None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return None
        cursor = self._store.connection.execute(
            "SELECT reason FROM position_lifecycle_transitions WHERE transition_id = ?", (state_id,)
        )
        try:
            row = cursor.fetchone()
        finally:
            cursor.close()
        if row is None:
            return None
        payload = json.loads(row[0])
        # None means ABSENT, not a corrupt stored JSON null/list/scalar. Every
        # management snapshot is a mapping; never turn an existing bad record
        # into permission to initialize/recover an empty owner.
        if not isinstance(payload, dict):
            raise ValueError("MANAGEMENT_STATE_NOT_OBJECT")
        return payload

    def store_lifecycle_transition(self, transition: dict[str, Any]) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        if "created_at" not in transition:
            transition["created_at"] = now_iso()
        self._store.insert_lifecycle_transitions([transition])

    def fetch_lifecycle_transitions(
        self,
        *,
        run_id: str | None = None,
        symbol: str | None = None,
        trader_type: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return []
        resolved_run_id = run_id or self.run_id
        return self._store.fetch_lifecycle_transitions(
            resolved_run_id,
            symbol=symbol,
            trader_type=trader_type,
        )

    def upsert_trade_lifecycle_trade(self, trade: dict[str, Any]) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        payload = dict(trade)
        payload.setdefault("run_id", self.run_id)
        payload.setdefault("created_at", now_iso())
        payload.setdefault("updated_at", now_iso())
        self._store.upsert_trade_lifecycle_trade(payload)

    def insert_trade_lifecycle_event(self, event: dict[str, Any]) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        payload = dict(event)
        payload.setdefault("run_id", self.run_id)
        payload.setdefault("created_at", now_iso())
        self._store.insert_trade_lifecycle_events([payload])

    def persist_native_lifecycle_feedback(self, trade: dict[str, Any], event: dict[str, Any],
                                          *, expected_trade: dict[str, Any] | None,
                                          financial_only: bool = False,
                                          recovered_paper_run_id: str | None = None) -> dict[str, Any]:
        """Strict canonical pair only; native/Core/protection effects are separate."""
        if not self.enabled or self.backend != "sqlite" or self._store is None:
            raise RuntimeError("NATIVE_LIFECYCLE_STORAGE_UNAVAILABLE")
        owner_run = self.run_id
        if recovered_paper_run_id is not None:
            # SQLite compares this original run and the full financial preimage atomically.
            if (get_run_mode().value != "PAPER" or not recovered_paper_run_id or not financial_only
                    or event["event_type"] != "STOP_EXIT" or event["quantity"] != 1
                    or not expected_trade or expected_trade["quantity_open"] != 1
                    or trade["quantity_open"] != 0 or trade["quantity_closed"] != 1):
                raise ValueError("RECOVERED_PAPER_STOP_STORAGE_CONFLICT")
            owner_run = recovered_paper_run_id
        snapshot = dict(trade)
        record = dict(event)
        snapshot.update(run_id=owner_run)
        snapshot.setdefault("created_at", now_iso())
        snapshot.setdefault("updated_at", now_iso())
        record.update(run_id=owner_run)
        record.setdefault("created_at", now_iso())
        prior = dict(expected_trade, run_id=owner_run) if expected_trade is not None else None
        return self._store.persist_native_lifecycle_feedback(snapshot, record, expected_trade=prior,
            financial_only=financial_only)

    def insert_trade_lifecycle_reconciliation_event(self, event: dict[str, Any]) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        payload = dict(event)
        payload.setdefault("run_id", self.run_id)
        payload.setdefault("created_at", now_iso())
        self._store.insert_trade_lifecycle_reconciliation_event(payload)

    def insert_trade_lifecycle_summary(self, summary_payload: dict[str, Any]) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        timestamp = now_iso()
        summary = {
            "summary_id": str(uuid4()),
            "run_id": self.run_id,
            "payload_json": canonical_json(summary_payload, allow_fallback=True),
            "timestamp": timestamp,
            "created_at": timestamp,
        }
        self._store.insert_trade_lifecycle_summary(summary)

    def insert_stop_authority_event(self, event: dict[str, Any]) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        payload = dict(event)
        if not payload.get("run_id"):
            payload["run_id"] = self.run_id
        if not payload.get("created_at"):
            payload["created_at"] = now_iso()
        if not payload.get("timestamp"):
            payload["timestamp"] = payload["created_at"]
        self._store.insert_stop_authority_event(payload)

    def fetch_stop_authority_events(
        self,
        *,
        run_id: str | None = None,
        lifecycle_trade_id: str | None = None,
        symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return []
        return self._store.fetch_stop_authority_events(
            run_id or self.run_id,
            lifecycle_trade_id=lifecycle_trade_id,
            symbol=symbol,
        )

    def fetch_trade_lifecycle_trades(
        self,
        *,
        run_id: str | None = None,
        status: str | None = None,
        symbol: str | None = None,
        open_only: bool = False,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return []
        if open_only and run_id is None:
            return self._store.fetch_open_trade_lifecycle_trades(symbol=symbol)
        return self._store.fetch_trade_lifecycle_trades(
            run_id or self.run_id,
            status=status,
            symbol=symbol,
            open_only=open_only,
        )

    def fetch_trade_lifecycle_events(
        self,
        *,
        run_id: str | None = None,
        lifecycle_trade_id: str | None = None,
        symbol: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return []
        return self._store.fetch_trade_lifecycle_events(
            run_id or self.run_id,
            lifecycle_trade_id=lifecycle_trade_id,
            symbol=symbol,
        )

    def fetch_trade_lifecycle_events_for_trade(
        self,
        *,
        reference_run_id: str,
        lifecycle_trade_id: str,
    ) -> list[dict[str, Any]]:
        """Read an exact trade's same-mode immutable journal across runs."""
        if not self.enabled or self.backend != "sqlite" or not self._store:
            raise RuntimeError("LIFECYCLE_RECOVERY_HISTORY_STORAGE_UNAVAILABLE")
        return self._store.fetch_trade_lifecycle_events_for_trade(
            current_run_id=self.run_id,
            reference_run_id=reference_run_id,
            lifecycle_trade_id=lifecycle_trade_id,
        )

    def fetch_committed_lifecycle_accounting(self, *, run_mode: str) -> dict[str, list[dict[str, Any]]]:
        """Inspection-only accounting history; never an order recovery API."""
        if run_mode not in {"PAPER", "LIVE"}:
            raise ValueError("COMMITTED_ACCOUNTING_RUN_MODE_INVALID")
        if not self.enabled or self.backend != "sqlite" or not self._store:
            raise RuntimeError("COMMITTED_ACCOUNTING_STORAGE_UNAVAILABLE")
        return self._store.fetch_committed_lifecycle_accounting(run_mode=run_mode)

    def local_cooldown_state(self) -> dict[str, Any]:
        """Local owner capability only; never broker-history completeness."""
        if not self.enabled or self.backend != "sqlite" or self._store is None:
            raise RuntimeError("P02_LOCAL_STORAGE_UNAVAILABLE")
        return self._store.local_cooldown_state()

    def acquire_local_cooldown_fence(self, *, run_mode: str = "PAPER", expected_revision=None):
        if not self.enabled or self.backend != "sqlite" or self._store is None:
            raise RuntimeError("P02_LOCAL_STORAGE_UNAVAILABLE")
        return self._store.acquire_local_cooldown_fence(
            run_mode=run_mode, expected_revision=expected_revision)

    def fetch_trade_lifecycle_reconciliation_events(
        self,
        *,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return []
        return self._store.fetch_trade_lifecycle_reconciliation_events(run_id or self.run_id)

    def store_watchlist(
        self,
        *,
        strategy_name: str,
        session_phase: str,
        watchlist_symbols: list[str],
        focus_symbols: list[str],
        metrics_payload: dict[str, Any] | None = None,
    ) -> bool:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return False
        asof_date = to_ny_time(datetime.now(timezone.utc)).date().isoformat()
        watchlist_hash = hashlib.sha256(
            canonical_json(
                {"watchlist": watchlist_symbols, "focus": focus_symbols},
                allow_fallback=True,
            ).encode("utf-8")
        ).hexdigest()
        latest = self._store.fetch_latest_watchlist(strategy_name, asof_date)
        is_premarket = session_phase.upper() in {"PREMARKET", "PRE"}
        if latest and latest.get("watchlist_hash") == watchlist_hash and not is_premarket:
            return False
        record = {
            "watchlist_id": str(uuid4()),
            "strategy_name": strategy_name,
            "asof_date": asof_date,
            "session_phase": session_phase,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "symbols_json": canonical_json(watchlist_symbols, allow_fallback=True),
            "focus_json": canonical_json(focus_symbols, allow_fallback=True),
            "watchlist_hash": watchlist_hash,
            "metrics_json": canonical_json(metrics_payload or {}, allow_fallback=True),
        }
        self._store.insert_watchlist(record)
        self._store.connection.execute(
            "DELETE FROM watchlists WHERE strategy_name = ? AND asof_date = ? AND watchlist_id <> ?",
            (strategy_name, asof_date, record["watchlist_id"]),
        )
        self._store.commit()
        self.last_watchlist_hash = watchlist_hash
        return True

    def store_make_it_trade_diagnostics(
        self,
        *,
        trade_admission_rows: list[dict[str, Any]],
        trade_blocker_rows: list[dict[str, Any]],
        trade_analytics_rows: list[dict[str, Any]],
        cycle_summary_row: dict[str, Any],
    ) -> None:
        if not self.enabled or self.backend != "sqlite" or not self._store:
            return
        timestamp = now_iso()
        admission_records = [
            {
                "admission_row_id": str(uuid4()),
                "run_id": self.run_id,
                "symbol": row.get("symbol"),
                "payload_json": canonical_json(row, allow_fallback=True),
                "created_at": timestamp,
            }
            for row in trade_admission_rows
        ]
        blocker_records = [
            {
                "blocker_row_id": str(uuid4()),
                "run_id": self.run_id,
                "symbol": row.get("symbol"),
                "blocker_category": row.get("blocker_category"),
                "payload_json": canonical_json(row, allow_fallback=True),
                "created_at": timestamp,
            }
            for row in trade_blocker_rows
        ]
        analytics_records = [
            {
                "analytics_row_id": str(uuid4()),
                "run_id": self.run_id,
                "trade_id": row.get("trade_id"),
                "symbol": row.get("symbol"),
                "realized_pnl": row.get("realized_pnl"),
                "exit_reason": row.get("exit_reason"),
                "payload_json": canonical_json(row, allow_fallback=True),
                "created_at": timestamp,
            }
            for row in trade_analytics_rows
        ]
        if admission_records:
            self._store.insert_trade_admission_rows(admission_records)
        if blocker_records:
            self._store.insert_trade_blocker_rows(blocker_records)
        if analytics_records:
            self._store.insert_trade_analytics_rows(analytics_records)
        if cycle_summary_row:
            self._store.insert_cycle_summary_row(
                {
                    "cycle_summary_row_id": str(uuid4()),
                    "run_id": self.run_id,
                    "payload_json": canonical_json(cycle_summary_row, allow_fallback=True),
                    "created_at": timestamp,
                }
            )

    def _persist_events(
        self,
        cycle_id: str,
        tick: int | None,
        events: list[Any],
        warnings: list[str],
        fallback_handler,
    ) -> int:
        if not events:
            return 0
        event_rows = []
        for event in events:
            self._seq += 1
            payload_json = canonical_json(
                to_jsonable(event.payload, allow_fallback=True, fallback_handler=fallback_handler),
                allow_fallback=True,
            )
            event_payload = {
                "run_id": self.run_id,
                "cycle_id": cycle_id,
                "seq": self._seq,
                "event_type": event.event_type,
                "source": event.source,
                "timestamp": _ensure_iso(event.timestamp),
                "payload": json.loads(payload_json) if payload_json else None,
            }
            prev_hash = self._last_hash if self.audit_hash_chain_enabled else None
            event_hash = (
                compute_audit_hash(self._last_hash, event_payload, allow_fallback=True)
                if self.audit_hash_chain_enabled
                else None
            )
            if self.audit_hash_chain_enabled:
                self._last_hash = event_hash
            event_rows.append(
                {
                    "event_id": str(uuid4()),
                    "run_id": self.run_id,
                    "cycle_id": cycle_id,
                    "tick": tick,
                    "event_type": event.event_type,
                    "source": event.source,
                    "timestamp": event_payload["timestamp"],
                    "payload_json": payload_json,
                    "schema_version": 1,
                    "payload_hash": hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
                    if payload_json
                    else None,
                    "seq": self._seq,
                    "prev_hash": prev_hash,
                    "event_hash": event_hash,
                    "created_at": now_iso(),
                }
            )
            if self.jsonl_mirror_enabled:
                _append_jsonl(
                    "data/events.jsonl",
                    {
                        "run_id": self.run_id,
                        "cycle_id": cycle_id,
                        "seq": self._seq,
                        "event_type": event.event_type,
                        "source": event.source,
                        "timestamp": event_payload["timestamp"],
                        "payload": event_payload["payload"],
                        "prev_hash": prev_hash,
                        "event_hash": event_hash,
                    },
                )
        self._store.insert_events(event_rows)
        return len(event_rows)

    def _persist_trade_record(
        self,
        cycle_id: str,
        trade_record: TradeRecord,
        tick: int | None,
        warnings: list[str],
        fallback_handler,
    ) -> str:
        trade_record_id = str(uuid4())
        trade_record_payload = to_jsonable(
            trade_record,
            allow_fallback=True,
            fallback_handler=fallback_handler,
        )
        trade_record_row = {
            "trade_record_id": trade_record_id,
            "run_id": self.run_id,
            "cycle_id": cycle_id,
            "tick": tick,
            "scanner_output_json": canonical_json(
                trade_record_payload.get("scanner_output"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "pattern_output_json": canonical_json(
                trade_record_payload.get("pattern_output"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "strategy_output_json": canonical_json(
                trade_record_payload.get("strategy_output"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "decision_output_json": canonical_json(
                trade_record_payload.get("decision_output"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "risk_output_json": canonical_json(
                trade_record_payload.get("risk_output"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "execution_output_json": canonical_json(
                trade_record_payload.get("execution_output"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "trade_outcomes_json": canonical_json(
                trade_record_payload.get("trade_outcomes"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "performance_snapshot_json": canonical_json(
                trade_record_payload.get("performance_snapshot"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "regime_snapshot_json": canonical_json(
                trade_record_payload.get("regime_snapshot"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "regime_policy_decision_json": canonical_json(
                trade_record_payload.get("regime_policy_decision"),
                allow_fallback=True,
                fallback_handler=fallback_handler,
            ),
            "created_at": now_iso(),
        }
        if warnings:
            print(f"[STORAGE][WARN] {warnings}")
        self._store.insert_trade_record(trade_record_row)
        return trade_record_id

    def _persist_trades(
        self,
        cycle_id: str,
        trade_record: TradeRecord,
        warnings: list[str],
        fallback_handler,
        cycle_ended_at: Any | None,
    ) -> int:
        if not trade_record.trade_outcomes:
            return 0
        trades_rows = []
        closed_at = _ensure_iso(cycle_ended_at) or now_iso()
        for outcome in trade_record.trade_outcomes:
            payload = to_jsonable(
                outcome,
                allow_fallback=True,
                fallback_handler=fallback_handler,
            )
            trades_rows.append(
                {
                    "trade_id": str(uuid4()),
                    "run_id": self.run_id,
                    "symbol": payload.get("symbol"),
                    "trader_type": payload.get("trader_type"),
                    "strategy_name": payload.get("strategy_name"),
                    "direction": payload.get("direction"),
                    "entry_tick": None,
                    "entry_price": payload.get("entry_price"),
                    "exit_tick": None,
                    "exit_price": payload.get("exit_price"),
                    "quantity": payload.get("quantity"),
                    "gross_pnl": payload.get("gross_realised_pnl"),
                    "commission": payload.get("commission"),
                    "net_pnl": payload.get("net_realised_pnl"),
                    "status": "CLOSED",
                    "pattern_name": None,
                    "opened_at": None,
                    "closed_at": closed_at,
                    "created_at": now_iso(),
                }
            )
        self._store.insert_trades(trades_rows)
        return len(trades_rows)

    def _persist_execution_results(
        self,
        cycle_id: str,
        trade_record: TradeRecord,
        warnings: list[str],
        fallback_handler,
    ) -> int:
        if not trade_record.execution_output or not self._store:
            return 0
        rows = []
        for result in trade_record.execution_output:
            payload = to_jsonable(
                result,
                allow_fallback=True,
                fallback_handler=fallback_handler,
            )
            rows.append(
                {
                    "execution_result_id": str(uuid4()),
                    "run_id": self.run_id,
                    "cycle_id": cycle_id,
                    "symbol": payload.get("symbol"),
                    "trader_type": payload.get("trader_type"),
                    "status": payload.get("status"),
                    "attempted": int(bool(payload.get("attempted"))),
                    "direction": payload.get("direction"),
                    "requested_quantity": payload.get("requested_quantity"),
                    "filled_quantity": payload.get("filled_quantity"),
                    "remaining_quantity": payload.get("remaining_quantity"),
                    "fill_status": payload.get("fill_status"),
                    "entry_price": payload.get("entry_price"),
                    "exit_price": payload.get("exit_price"),
                    "gross_realised_pnl": payload.get("gross_realised_pnl"),
                    "commission": payload.get("commission"),
                    "net_realised_pnl": payload.get("net_realised_pnl"),
                    "slippage_applied": payload.get("slippage_applied"),
                    "rejection_reason": payload.get("rejection_reason"),
                    "payload_json": canonical_json(payload, allow_fallback=True),
                    "created_at": now_iso(),
                }
            )
        if rows:
            self._store.insert_execution_results(rows)
        return len(rows)

    def _persist_trade_outcomes(
        self,
        cycle_id: str,
        trade_record: TradeRecord,
        warnings: list[str],
        fallback_handler,
        cycle_ended_at: Any | None,
    ) -> int:
        if not trade_record.trade_outcomes or not self._store:
            return 0
        closed_at = _ensure_iso(cycle_ended_at) or now_iso()
        rows = []
        for outcome in trade_record.trade_outcomes:
            payload = to_jsonable(
                outcome,
                allow_fallback=True,
                fallback_handler=fallback_handler,
            )
            rows.append(
                {
                    "trade_outcome_id": str(uuid4()),
                    "run_id": self.run_id,
                    "cycle_id": cycle_id,
                    "symbol": payload.get("symbol"),
                    "trader_type": payload.get("trader_type"),
                    "strategy_name": payload.get("strategy_name"),
                    "direction": payload.get("direction"),
                    "entry_price": payload.get("entry_price"),
                    "exit_price": payload.get("exit_price"),
                    "quantity": payload.get("quantity"),
                    "gross_realised_pnl": payload.get("gross_realised_pnl"),
                    "commission": payload.get("commission"),
                    "net_realised_pnl": payload.get("net_realised_pnl"),
                    "duration_ticks": payload.get("duration_ticks"),
                    "outcome": payload.get("outcome"),
                    "closed_at": closed_at,
                    "payload_json": canonical_json(payload, allow_fallback=True),
                    "created_at": now_iso(),
                }
            )
        if rows:
            self._store.insert_trade_outcomes(rows)
        return len(rows)

    def _persist_performance_snapshot(
        self,
        cycle_id: str,
        trade_record: TradeRecord,
        tick: int | None,
        warnings: list[str],
        fallback_handler,
    ) -> int:
        if trade_record.performance_snapshot is None or not self._store:
            return 0
        payload = to_jsonable(
            trade_record.performance_snapshot,
            allow_fallback=True,
            fallback_handler=fallback_handler,
        )
        snapshot = {
            "performance_snapshot_id": str(uuid4()),
            "run_id": self.run_id,
            "cycle_id": cycle_id,
            "tick": tick,
            "payload_json": canonical_json(payload, allow_fallback=True),
            "created_at": now_iso(),
        }
        self._store.insert_performance_snapshot(snapshot)
        return 1

    def shutdown(self) -> None:
        if self._store:
            self._store.close()
        print("[STORAGE] Shutdown complete.")

    def verify_audit_chain(self, run_id: str) -> str:
        if not self._store:
            return "Persistence not enabled"
        result = self._store.verify_audit_chain(run_id)
        if result.ok:
            return "OK"
        return f"FAILED seq={result.first_bad_seq} reason={result.reason}"

    def export_run(self, run_id: str, fmt: str, out_path: str) -> list[str]:
        if not self._store:
            raise RuntimeError("Persistence not enabled")
        return self._store.export_run(run_id, fmt, out_path)

    def _resolved_config(self) -> dict[str, Any]:
        run_mode = get_run_mode()
        event_replay_mode = get_event_replay_mode(run_mode)
        return {
            "run_mode": run_mode.value,
            "event_replay_mode": event_replay_mode.value,
            "cycle_sleep_seconds": CYCLE_SLEEP_SECONDS,
            "active_sessions": ACTIVE_SESSIONS,
            "ibkr_readonly_enabled": get_ibkr_readonly_enabled(),
            "ibkr_host": get_ibkr_host(),
            "ibkr_port": get_ibkr_port(),
            "ibkr_client_id": get_ibkr_client_id(),
            "ibkr_snapshot_timeout_seconds": get_ibkr_snapshot_timeout_seconds(),
            "ibkr_market_data_type": get_ibkr_market_data_type(),
            "ibkr_max_symbols_per_cycle": get_ibkr_max_symbols_per_cycle(),
            "ibkr_order_translation_enabled": get_ibkr_order_translation_enabled(),
            "ibkr_default_exchange": get_ibkr_default_exchange(),
            "ibkr_default_currency": get_ibkr_default_currency(),
            "persistence_enabled": self.enabled,
            "persistence_backend": self.backend,
            "persistence_sqlite_path": self.sqlite_path,
            "persistence_jsonl_mirror_enabled": self.jsonl_mirror_enabled,
            "audit_hash_chain_enabled": self.audit_hash_chain_enabled,
            "audit_verify_on_start": self.audit_verify_on_start,
            "persist_flush_each_cycle": self.flush_each_cycle,
        }

    def initialize_synthetic_capital_scope(self, scope: str, mode: str):
        return self._capital_store().initialize_synthetic_capital_scope(scope, mode)

    def capital_scopes_present(self) -> bool:
        # A supplied enrolled database must not silently become legacy memory
        # authority, even when its operational enabled flag later changes.
        store = getattr(self,'_store',None)
        if store is None:
            return False
        connection = store.connection
        present = connection.execute("SELECT 1 FROM sqlite_master WHERE name='capital_owner_state'").fetchone()
        return bool(present and connection.execute('SELECT 1 FROM capital_owner_state LIMIT 1').fetchone())

    def revoke_capital_writer(self, writer, owner, scope):
        store = getattr(self,'_store',None)
        if store is not None:
            store.revoke_capital_writer(writer,owner,scope)

    def claim_capital_writer(self, writer, owner, scope, mode):
        return self._capital_store().claim_capital_writer(writer, owner, scope, mode)

    def _capital_store(self):
        if not self.enabled or self.backend != "sqlite" or self._store is None:
            raise RuntimeError("CAPITAL_STORAGE_UNAVAILABLE")
        return self._store

    def read_capital_state(self, scope: str, mode: str) -> dict:
        return self._capital_store().read_capital_state(scope, mode)

    def transact_capital(self, scope: str, mode: str, operation: str, binding: str, apply, *, writer=None, owner=None):
        return self._capital_store().transact_capital(scope, mode, operation, binding, apply, writer=writer, owner=owner)

    def validate_owner_effect_storage(self) -> None:
        """Require working durable capabilities BEFORE prospective accounting mutation."""
        if (not self.enabled or self.backend != "sqlite" or self._store is None
                or not callable(getattr(self._store, "insert_owner_effect_record", None))
                or not callable(getattr(self._store, "fetch_owner_effect_record", None))):
            raise RuntimeError("OWNER_EFFECT_STORAGE_UNAVAILABLE")
        connection = self._store.connection
        if connection.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0] != SCHEMA_VERSION:
            raise RuntimeError("OWNER_EFFECT_DATABASE_VERSION_UNSUPPORTED")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(position_lifecycle_transitions)")}
        if (not {"transition_id", "run_id", "intent", "reason_code", "reason", "transition_seq"} <= columns
                or connection.execute("PRAGMA query_only").fetchone()[0] or connection.in_transaction):
            raise RuntimeError("OWNER_EFFECT_STORAGE_NOT_WRITABLE")

    @staticmethod
    def _owner_effect_record(binding: dict, *, phase: str, post_state: dict | None = None) -> tuple[str, str]:
        import math
        keys = {"version", "mode", "security_id", "symbol", "relationship_id", "decision_id", "order_id",
                "native_order_id", "owner", "effect", "cumulative_quantity", "delta_quantity", "average_price", "delta_price"}
        if not isinstance(binding, dict) or set(binding) != keys or type(binding.get("version")) is not int or binding["version"] != 1:
            raise ValueError("OWNER_EFFECT_SCHEMA_INVALID")
        if (binding["owner"] not in {"capital", "allocation"} or binding["effect"] not in {"CONVERT", "RELEASE"}
                or binding["mode"] not in {"PAPER", "LIVE", "SIM"}
                or any(not isinstance(binding[key], str) or not 0 < len(binding[key]) <= 256 for key in
                    ("security_id", "symbol", "relationship_id", "decision_id", "order_id", "native_order_id"))
                or any(type(binding[key]) is not int or binding[key] < 0 for key in ("cumulative_quantity", "delta_quantity"))
                or binding["delta_quantity"] > binding["cumulative_quantity"]
                or isinstance(binding["average_price"], bool) or not isinstance(binding["average_price"], (int, float))
                or not math.isfinite(binding["average_price"]) or binding["average_price"] <= 0
                or isinstance(binding["delta_price"], bool) or not isinstance(binding["delta_price"], (int, float))
                or not math.isfinite(binding["delta_price"]) or binding["delta_price"] <= 0):
            raise ValueError("OWNER_EFFECT_BINDING_INVALID")
        if phase not in {"PREPARED", "OBSERVED_APPLIED", "REJECTED_BEFORE_MUTATION"}:
            raise ValueError("OWNER_EFFECT_PHASE_INVALID")
        if phase == "PREPARED" and post_state is not None:
            raise ValueError("OWNER_EFFECT_POST_STATE_INVALID")
        if phase != "PREPARED" and not isinstance(post_state, dict):
            raise ValueError("OWNER_EFFECT_POST_STATE_INVALID")
        if phase == "OBSERVED_APPLIED":
            if (set(post_state) != {"used_exposure", "reserved_capital", "reservation_status", "released_notional", "reservation"}
                    or post_state["reservation_status"] not in {"ACTIVE", "CONVERTED", "RELEASED", "PARTIALLY_CONVERTED", "NONE", "NOT_APPLICABLE"}
                    or any(isinstance(post_state[key], bool) or not isinstance(post_state[key], (int, float))
                        or not math.isfinite(post_state[key]) or post_state[key] < 0
                        for key in ("used_exposure", "reserved_capital", "released_notional"))):
                raise ValueError("OWNER_EFFECT_POST_STATE_INVALID")
        if phase == "OBSERVED_APPLIED" and post_state["reservation"] is not None:
            reservation = post_state["reservation"]
            if (not isinstance(reservation, dict) or set(reservation) != {"reservation_id", "decision_id", "order_id", "filled_quantity", "remaining_quantity", "remaining_notional", "status", "exposure_notional"}
                    or reservation["status"] != post_state["reservation_status"]
                    or any(isinstance(reservation[key], bool) or not isinstance(reservation[key], (int,float))
                        or not math.isfinite(reservation[key]) or reservation[key] < 0
                        for key in ("filled_quantity", "remaining_quantity", "remaining_notional", "exposure_notional"))):
                raise ValueError("OWNER_EFFECT_RESERVATION_INVALID")
        if phase == "REJECTED_BEFORE_MUTATION" and post_state != {"reason": "NONPOSITIVE_EFFECT"}:
            raise ValueError("OWNER_EFFECT_REJECTION_INVALID")
        # Price/delta remain in the full binding but not the logical key, so a
        # changed fact for the same cumulative effect cannot evade conflict checks.
        identity = {key: binding[key] for key in {"version", "mode", "relationship_id", "order_id", "owner", "effect", "cumulative_quantity"}}
        effect_id = "owner-effect-v1:" + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        record = {"schema_version": 1, "binding": binding, "phase": phase,
                  "atomic_application": False, "post_state": post_state}
        payload = json.dumps(record, sort_keys=True, allow_nan=False)
        if len(payload.encode("utf-8")) > 8192:
            raise ValueError("OWNER_EFFECT_RECORD_TOO_LARGE")
        return effect_id, payload

    def prepare_owner_effect(self, binding: dict) -> None:
        self.validate_owner_effect_storage()
        effect_id, payload = self._owner_effect_record(binding, phase="PREPARED")
        self._store.insert_owner_effect_record(effect_id + ":prepare", payload, run_id=self.run_id)

    def finish_owner_effect(self, binding: dict, *, phase: str, post_state: dict) -> None:
        self.validate_owner_effect_storage()
        if phase == "PREPARED":
            raise ValueError("OWNER_EFFECT_PHASE_INVALID")
        effect_id, prepared = self._owner_effect_record(binding, phase="PREPARED")
        _, payload = self._owner_effect_record(binding, phase=phase, post_state=post_state)
        self._store.insert_owner_effect_record(effect_id + ":outcome", payload, run_id=self.run_id,
            prepared_id=effect_id + ":prepare", prepared_payload=prepared)

    def inspect_owner_effect(self, binding: dict, *, independent_fact: dict) -> dict:
        """Read-only proof assessment: NO clearing/replay API or atomicity assertion."""
        import sqlite3
        if not self.enabled or self.backend != "sqlite" or self._store is None or not callable(getattr(self._store, "fetch_owner_effect_record", None)):
            return {"resolved": False, "reason": "OWNER_EFFECT_STORAGE_UNAVAILABLE"}
        try:
            if self._store.connection.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0] != SCHEMA_VERSION:
                return {"resolved": False, "reason": "OWNER_EFFECT_DATABASE_VERSION_UNSUPPORTED", "outcome": "UNKNOWN"}
            effect_id, expected = self._owner_effect_record(binding, phase="PREPARED")
            prepared = self._store.fetch_owner_effect_record(effect_id + ":prepare")
            if prepared is None:
                return {"resolved": False, "reason": "HISTORICAL_OR_MISSING_EVIDENCE", "outcome": "UNKNOWN"}
            if prepared != expected or independent_fact != binding:
                return {"resolved": False, "reason": "OWNER_EFFECT_IDENTITY_CONFLICT", "outcome": "UNKNOWN"}
            raw = self._store.fetch_owner_effect_record(effect_id + ":outcome")
            if raw is None:
                return {"resolved": False, "reason": "MUTATION_RECEIPT_GAP", "outcome": "UNKNOWN"}
            record = json.loads(raw)
            _, validated = self._owner_effect_record(binding, phase=record["phase"], post_state=record["post_state"])
            if validated != raw or record["phase"] == "PREPARED":
                raise ValueError("invalid owner outcome")
            return {"resolved": False, "reason": "NON_ATOMIC_EFFECT_AND_MISSING_FULL_UPDATE_PROOF",
                    "outcome": record["phase"], "atomic_application": False}
        except (ValueError, TypeError, KeyError):
            return {"resolved": False, "reason": "OWNER_EFFECT_SCHEMA_OR_IDENTITY_INVALID", "outcome": "UNKNOWN"}
        except (sqlite3.Error, OSError, RuntimeError):
            return {"resolved": False, "reason": "OWNER_EFFECT_EVIDENCE_UNAVAILABLE", "outcome": "UNKNOWN"}


def _ensure_iso(value: Any | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        resolved = value
        if resolved.tzinfo is None:
            resolved = resolved.replace(tzinfo=timezone.utc)
        return resolved.isoformat()
    return str(value)


def _append_jsonl(path: str, record: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
