"""
Execution engine that routes through a broker adapter with deterministic retry semantics.
"""

import hashlib
import json
import os
import time
import math
import uuid
from src.core.acquisition import checkpoint
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, List, Optional
from collections.abc import Mapping
from contextlib import contextmanager
from types import MappingProxyType
from copy import deepcopy
from threading import Lock, get_ident
from contextvars import ContextVar
from functools import wraps
import sys
from weakref import WeakValueDictionary

from src.brokers.base_broker import BrokerOrderRequest
from src.config.config_resolver import get_config
from src.config.runtime_config import (
    RunMode,
    get_execution_enabled,
    get_ibkr_snapshot_max_age_seconds,
    get_ibkr_readonly_enabled,
)
from src.core.active_trade_registry import ActiveTradeRegistry
from src.core.capital_management_authority import CapitalDecision, CapitalManagementAuthority, PaperEntryCapital
from src.core.daily_risk_governor import DailyRiskGovernor
from src.core.event_collector import EventCollector
from src.core.strategy_capital_allocation_authority import (
    StrategyAllocationDecision,
    StrategyCapitalAllocationAuthority,
)
from src.core.stop_controller import StopController
from src.core.stop_loss_authority import StopAuthorityError, validate_stop_price
from src.core.managers.runtime_mode_manager import RuntimeModeManager
from src.execution.execution_providers import ExecutionProvider, IbkrExecutionProvider, PaperExecutionProvider
from src.execution.exit_plan import compute_stop_price
from src.execution.order_models import PendingOrderBook
from src.execution.autonomous_recovery_authority import (
    AutonomousRecoveryAuthority,
    AutonomousRecoveryDecision,
)
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine, PositionLifecycleState
from src.execution.startup_recovery_authority import (
    RecoveryState,
    StartupRecoveryAuthority,
    StartupRecoveryResult,
)
from src.models.execution_result import ExecutionResult
from src.models.data_models import RiskDecision
from src.models.risk_decision import DECISION_ARTIFACT_MISSING
from src.sim.price_feed import DeterministicPriceFeed, PriceFeed


def _valid_native_order_allocation(order_id):
    from ibapi.common import UNSET_INTEGER

    return type(order_id) is int and 0 < order_id < UNSET_INTEGER


def _p02_detach(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _p02_detach(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_p02_detach(item) for item in value)
    return value


@dataclass(frozen=True)
class _P02LocalObservation:
    """Process-local observation; no risk or broker permission is carried."""
    owner: object
    identity: object
    context_fingerprint: str
    assessed_at: datetime
    source_version: tuple
    details: object

    def __getitem__(self, key):
        return self.details[key]

    @property
    def local_condition_satisfied(self):
        return self.details["local_condition_satisfied"]

    @property
    def admission_authorized(self):
        return False

    def __reduce__(self):
        raise TypeError("P02_LOCAL_OBSERVATION_NOT_SERIALIZABLE")

    def __copy__(self):
        raise TypeError("P02_LOCAL_OBSERVATION_NOT_TRANSFERABLE")

    def __deepcopy__(self, memo):
        raise TypeError("P02_LOCAL_OBSERVATION_NOT_TRANSFERABLE")


@dataclass(frozen=True)
class _P02LocalSettlement:
    owner: object
    client: object
    ticket: object
    revision: int
    journal_fingerprint: str
    financial_fingerprint: str | None = None
    occurrence_fingerprint: str | None = None

    def __reduce__(self):
        raise TypeError("P02_LOCAL_SETTLEMENT_NOT_SERIALIZABLE")

    def __copy__(self):
        raise TypeError("P02_LOCAL_SETTLEMENT_NOT_TRANSFERABLE")

    def __deepcopy__(self, memo):
        raise TypeError("P02_LOCAL_SETTLEMENT_NOT_TRANSFERABLE")


class _P02LocalEntryLease:
    """Composable one-shot mechanics; the native P02 bridge remains vetoed."""
    admission_authorized = False

    def __init__(self, owner, fence, native_version, order_id, contract, order):
        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
        self.owner, self.fence = owner, fence
        self.native_version, self.order_id = native_version, order_id
        self.owner_version = owner._p02_local["revision"]
        self.lifecycle_version = owner._trade_lifecycle_engine._p02_local_revision
        self.invocation_fingerprint = (order_id, *IbkrClient.local_native_order_fingerprint(contract, order))
        self.phase, self.closed = "LEASED", False

    def _consume_native_entry_locked(self, client, order_id, contract, order, intake_snapshot):
        if (self.closed or self.phase != "LEASED" or client is not self.owner._p02_local["client"]
                or order_id != self.order_id
                or self.owner._p02_local["revision"] != self.owner_version
                or self.owner._trade_lifecycle_engine._p02_local_revision != self.lifecycle_version
                or not self.fence.validate()
                or getattr(intake_snapshot,"invocation_fingerprint",None) != self.invocation_fingerprint
                or self.owner._p02_native_version(intake_snapshot) != self.native_version):
            raise RuntimeError("P02_LOCAL_ENTRY_LEASE_STALE")
        self.phase = "CONSUMED"
        return False  # No native bridge/risk enrollment follows from a component.

    def close_after_entry(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.fence.close()
        except BaseException:
            self.owner._p02_invalidate("P02_LOCAL_LEASE_CLEANUP_FAILED")
            raise
        finally:
            self.owner._p02_local["gate"].release()

    def abort(self):
        if self.phase != "CONSUMED":
            self.phase = "ABORTED"
        self.close_after_entry()

    def __reduce__(self):
        raise TypeError("P02_LOCAL_ENTRY_LEASE_NOT_SERIALIZABLE")


class ExecutionEngine:
    VALID_IBKR_STATUSES = {
        "Submitted",
        "PreSubmitted",
        "Filled",
        "PendingSubmit",
        "PendingCancel",
    }
    VALID_CACHED_IBKR_STATUSES = {status.upper() for status in VALID_IBKR_STATUSES} | {
        "REJECTED", "CANCELLED", "CANCELED", "INACTIVE"}
    """Deterministic execution engine with broker routing and retry semantics."""

    def __init__(
        self,
        provider: Optional[ExecutionProvider] = None,
        trade_registry: Optional[ActiveTradeRegistry] = None,
        event_collector: Optional[EventCollector] = None,
        price_feed: Optional[PriceFeed] = None,
        stop_controller: Optional[StopController] = None,
        trade_lifecycle_engine: Optional[object] = None,
        storage_engine: Optional[object] = None,
        capital_authority: Optional[CapitalManagementAuthority] = None,
        strategy_allocation_authority: Optional[StrategyCapitalAllocationAuthority] = None,
        daily_risk_governor: Optional[DailyRiskGovernor] = None,
        autonomous_recovery_authority: Optional[AutonomousRecoveryAuthority] = None,
        paper_release=None,
    ) -> None:
        print("[BOOT] ExecutionEngine instantiated — broker-routed deterministic flow")
        self.run_mode: RunMode = RunMode(get_config("RUN_MODE_EFFECTIVE"))
        self.runtime_mode_manager = RuntimeModeManager.resolve()
        self.execution_enabled = get_execution_enabled()
        self.max_shares_per_order = self.runtime_mode_manager.max_shares_per_order
        if not self.execution_enabled:
            print("[SAFETY] EXECUTION: HARD DISABLED")
            print("[EXECUTION] Gateway: DISABLED")
            print("[EXECUTION] Liquidity checks: DISABLED")
            print("[EXECUTION] Broker submission: DISABLED")
        elif self.run_mode == RunMode.PAPER:
            print("[SAFETY] PAPER-EXECUTION MODE ACTIVE")
        self.trade_registry = trade_registry or ActiveTradeRegistry()
        self.event_collector = event_collector or EventCollector()
        self.stop_controller = stop_controller or StopController()
        self.price_feed = price_feed or DeterministicPriceFeed()
        self.pending_book = PendingOrderBook()
        self.current_tick: Optional[int] = None
        self._seen_idempotency_keys: set[str] = set()
        self.execution_integrity_flag: bool = False
        self._order_trace_stages: dict[str, set[str]] = {}
        self._require_exit_stage: set[str] = set()
        self.position_records: dict[str, dict] = {}
        self._native_orders: dict[str, dict] = {}
        self._native_scope = None
        self._native_position_scope_identity = None
        self._p02_local = None
        self._native_state = None
        self._native_loaded = False
        self._native_quarantined = False
        self._native_processing_results: set[int] = set()
        self._failsafe_block_new_entries: bool = False
        self.startup_recovery_state: RecoveryState = RecoveryState.RECOVERY_PENDING
        self.startup_recovery_result: StartupRecoveryResult | None = None
        self._trade_lifecycle_engine = trade_lifecycle_engine
        self._storage_engine = storage_engine
        self._provider = self._resolve_provider(provider)
        self.post_fill_lifecycle = PostFillLifecycleEngine(
            run_mode=self.run_mode.value,
            execution_provider=self._provider,
            storage_engine=storage_engine,
        )
        self.capital_authority = capital_authority or CapitalManagementAuthority(
            run_mode=self.run_mode.value,
            storage_engine=storage_engine,
        )
        self.strategy_allocation_authority = (
            strategy_allocation_authority
            or StrategyCapitalAllocationAuthority(
                run_mode=self.run_mode.value,
                storage_engine=storage_engine,
            )
        )
        self.daily_risk_governor = daily_risk_governor or DailyRiskGovernor(
            event_collector=self.event_collector,
            storage_engine=storage_engine,
            trade_lifecycle_engine=trade_lifecycle_engine,
            provider=self._provider,
        )
        self.autonomous_recovery_authority = (
            autonomous_recovery_authority
            or AutonomousRecoveryAuthority(event_collector=self.event_collector)
        )
        self._prospective_decisions_by_order_id: dict[str, str] = {}
        self._capital_decisions_by_order_id: dict[str, str] = {}
        self._strategy_allocation_decisions_by_order_id: dict[str, str] = {}
        self.provider: Optional[ExecutionProvider] = self._provider
        self.broker = getattr(self._provider, "broker", None)
        self._paper_release = paper_release
        self._recover_startup_state()
        if paper_release is None:
            self._recover_capital_state()
        else:
            self.paper_release_guard = lambda request, client, contract, order, now: (
                paper_release.authorize(request, client, contract, order, now, self))
        self.daily_risk_governor.recover(
            run_mode=self.run_mode.value,
            recovery_complete=self.startup_recovery_complete(),
            event_collector=self.event_collector,
            storage_engine=storage_engine,
            trade_lifecycle_engine=trade_lifecycle_engine,
            provider=self._provider,
        )

    def enable_p02_local_cooldown(self, *, account: str, client) -> None:
        """Explicit synthetic component enrollment, never P02 Core admission."""
        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
        from src.storage.storage_engine import StorageEngine
        if (os.environ.get("EXECUTION_ENV") != "TEST" or self.run_mode != RunMode.PAPER
                or get_config("RUN_MODE_EFFECTIVE") != "PAPER"
                or type(client) is not IbkrClient or type(self._storage_engine) is not StorageEngine
                or getattr(self, "_p02_local", None) is not None
                or not isinstance(account, str) or not account or account != account.strip()
                or client is not self._native_callback_client()
                or bool(getattr(self,"_native_orders",{}))
                or bool(getattr(getattr(self,"relationship_manager",None),"_relationship_plans",{}))
                or bool(client._execution_callbacks)
                or getattr(self._trade_lifecycle_engine, "_persistence", None) is not self._storage_engine):
            raise RuntimeError("P02_LOCAL_ENROLLMENT_UNAVAILABLE")
        state = self._storage_engine.local_cooldown_state()
        if not state.get("enrolled") or not state.get("supported"):
            raise RuntimeError("P02_LOCAL_STORAGE_NOT_ENROLLED")
        self._p02_local = dict(account=account, client=client, gate=Lock(), revision=0,
            client_scope="DEDICATED_SYNTHETIC_ONLY",
            frame=None, frame_thread=None, uncertain=None, synchronized=None, receipts={},
            observations=WeakValueDictionary(), storage_owner=self._storage_engine,
            store_owner=self._storage_engine._store,lifecycle_owner=self._trade_lifecycle_engine,
            frame_context=ContextVar("p02_local_mutation_frame", default=None),
            source_codes={getattr(method,"__wrapped__",method).__code__
                for cls in (type(self),type(self._trade_lifecycle_engine))
                for method in cls.__dict__.values() if callable(method)
                and hasattr(getattr(method,"__wrapped__",method),"__code__")})
        self._trade_lifecycle_engine._p02_bind_local_authority(self)
        client.bind_local_cooldown_owner(self)

    def _p02_bind_financial_owners(self):
        """Bind fresh actual protection/registry owners, never trade authority.

        The original empty-cache component can remain unbound.  A nonempty
        financial bundle needs these additional participating owners before its
        first input or returned mutable trade handle exists.
        """
        state = getattr(self, "_p02_local", None)
        protection = getattr(self, "post_fill_lifecycle", None)
        registry = getattr(self, "trade_registry", None)
        if (state is None or type(protection) is not PostFillLifecycleEngine
                or type(registry) is not ActiveTradeRegistry
                or protection.execution_provider is not self._provider
                or protection.stop_audit_trail.storage_engine is not self._storage_engine
                or state.get("financial_owners") is not None):
            raise RuntimeError("P02_LOCAL_FINANCIAL_OWNERS_UNAVAILABLE")
        with self._p02_owner_mutation(self, "bind_financial_owners"):
            from src.core.orchestrator import CoreOrchestrator
            # This existing factual callback handoff may recurse into this SAME
            # collector.  It grants no strategy/risk/native-entry permission.
            state["source_codes"].add(CoreOrchestrator._apply_execution_results_to_trade_management.__code__)
            for owner in (protection, registry):
                owner.bind_p02_local_authority(self)
                state["source_codes"].update(
                    getattr(method, "__wrapped__", method).__code__
                    for method in type(owner).__dict__.values()
                    if callable(method) and hasattr(getattr(method, "__wrapped__", method), "__code__"))
            state["financial_owners"] = (protection, registry)

    def _p02_financial_owner_versions(self):
        state = self._p02_local
        owners = state.get("financial_owners")
        if owners is None:
            return ()
        return tuple((id(owner), getattr(owner, "_p02_local_revision", None),
            getattr(owner, "_p02_local_supported", False)) for owner in owners)

    def _p02_invalidate(self, reason):
        state = getattr(self, "_p02_local", None)
        if state is not None:
            state["revision"] += 1
            state["synchronized"] = None
            state["uncertain"] = str(reason)

    @contextmanager
    def _p02_owner_mutation(self, owner, kind, *, parent_frame=None):
        state = getattr(self, "_p02_local", None)
        if state is None:
            yield
            return
        nested = (parent_frame is not None and parent_frame is state["frame"]
            and state["frame_thread"] == get_ident())
        if nested and state.get("read_frame"):
            self._p02_invalidate("P02_LOCAL_MUTATION_DURING_READ")
            raise RuntimeError("P02_LOCAL_MUTATION_DURING_READ")
        if not nested and not state["gate"].acquire(blocking=False):
            self._p02_invalidate("P02_LOCAL_OWNER_BUSY")
            raise RuntimeError("P02_LOCAL_OWNER_BUSY")
        context_token = None
        if not nested:
            state["frame"], state["frame_thread"] = object(), get_ident()
            context_token = state["frame_context"].set(state["frame"])
        state["revision"] += 1
        state["synchronized"] = None
        if owner is not self and getattr(owner, "_p02_local_authority", None) is self:
            owner._p02_local_revision += 1
        try:
            yield
        except BaseException:
            self._p02_invalidate("P02_LOCAL_OWNER_MUTATION_FAILED")
            raise
        finally:
            state["revision"] += 1
            if owner is not self and getattr(owner, "_p02_local_authority", None) is self:
                owner._p02_local_revision += 1
            if not nested:
                state["frame_context"].reset(context_token)
                state["frame"], state["frame_thread"] = None, None
                state["gate"].release()

    @staticmethod
    def _p02_snapshot_field(snapshot, name, default=None):
        return snapshot.get(name, default) if hasattr(snapshot, "get") else getattr(snapshot, name, default)

    def _p02_native_version(self, snapshot):
        field = self._p02_snapshot_field
        return (field(snapshot,"revision"), field(snapshot,"client_object_id"),
            field(snapshot,"client_id"), field(snapshot,"connection_epoch"), tuple(field(snapshot,"accounts",())))

    def _p02_runtime_scope_valid(self):
        state = self._p02_local
        return bool(os.environ.get("EXECUTION_ENV") == "TEST"
            and get_config("RUN_MODE_EFFECTIVE") == "PAPER" and self.run_mode == RunMode.PAPER
            and self._storage_engine is state["storage_owner"]
            and getattr(self._storage_engine,"_store",None) is state["store_owner"]
            and self._trade_lifecycle_engine is state["lifecycle_owner"]
            and self._trade_lifecycle_engine._persistence is self._storage_engine
            and (state.get("financial_owners") is None or (
                state["financial_owners"] == (getattr(self, "post_fill_lifecycle", None),
                    getattr(self, "trade_registry", None))
                and all(getattr(owner, "_p02_local_authority", None) is self
                    and getattr(owner, "_p02_local_supported", False)
                    for owner in state["financial_owners"]))))

    def _p02_native_scope_valid(self, client):
        state = self._p02_local
        return bool(self._p02_runtime_scope_valid() and client is state["client"]
            and client is self._native_callback_client()
            and client.isConnected() and not client._stop_event.is_set()
            and client._position_transport_available
            and not client._execution_callbacks
            and tuple(client._managed_accounts) == (state["account"],)
            and type(client.client_id) is int and type(client._position_connection_epoch) is int)

    def _p02_begin_read_frame(self):
        state = self._p02_local
        if not state["gate"].locked() or state["frame"] is not None:
            raise RuntimeError("P02_LOCAL_READ_FRAME_UNAVAILABLE")
        state["frame"],state["frame_thread"],state["read_frame"] = object(),get_ident(),True
        return state["frame_context"].set(state["frame"])

    def _p02_end_read_frame(self, token):
        state = self._p02_local
        state["frame_context"].reset(token)
        state["frame"],state["frame_thread"],state["read_frame"] = None,None,False

    @staticmethod
    def _p02_source_value(value):
        """Decode only Native's frozen builtin tree, never a live SDK object."""
        from decimal import Decimal
        if type(value) is not tuple or len(value) != 2:
            raise ValueError("P02_LOCAL_SOURCE_VALUE_INVALID")
        kind, payload = value
        if kind in {"str", "int", "float", "bool", "bytes", "NoneType"}:
            return payload
        if kind == "Decimal":
            number = Decimal(payload)
            if not number.is_finite():
                raise ValueError("P02_LOCAL_SOURCE_VALUE_INVALID")
            return number
        if kind in {"list", "tuple"}:
            return tuple(ExecutionEngine._p02_source_value(item) for item in payload)
        if kind == "dict":
            return {key: ExecutionEngine._p02_source_value(item) for key, item in payload}
        if kind == "OptionExerciseType":
            member = ExecutionEngine._p02_source_value(payload)
            if (type(member) is not tuple or len(member) != 2
                    or type(member[0]) is not int or type(member[1]) is not str):
                raise ValueError("P02_LOCAL_SOURCE_VALUE_INVALID")
            return dict(_native_type=kind, value=member)
        if kind in {"Contract", "Execution", "Order", "OrderState", "CommissionReport",
                "CommissionAndFeesReport", "SoftDollarTier"}:
            fields = ExecutionEngine._p02_source_value(payload)
            return dict(fields, _native_type=kind)
        raise ValueError("P02_LOCAL_SOURCE_VALUE_UNSUPPORTED")

    @staticmethod
    def _p02_callback_fields(ticket):
        names = {
            "execDetails": ("reqId", "contract", "execution"),
            "orderStatus": ("orderId", "status", "filled", "remaining", "avgFillPrice", "permId",
                "parentId", "lastFillPrice", "clientId", "whyHeld", "mktCapPrice"),
            "openOrder": ("orderId", "contract", "order", "orderState"),
            "commissionReport": ("commissionReport",),
            "positionMulti": ("reqId", "account", "modelCode", "contract", "pos", "avgCost"),
            "positionMultiEnd": ("reqId",),
            "accountSummary": ("reqId", "account", "tag", "value", "currency"),
            "accountSummaryEnd": ("reqId",),
        }.get(ticket.kind)
        if names is None or ticket.semantic_payload is None:
            raise ValueError("P02_LOCAL_CALLBACK_KIND_UNSUPPORTED")
        args, kwargs = ExecutionEngine._p02_source_value(ticket.semantic_payload)
        if (len(args) > len(names) or any(key not in names for key in kwargs)
                or any(name in kwargs for name in names[:len(args)])):
            raise ValueError("P02_LOCAL_CALLBACK_ARGUMENTS_INVALID")
        values = dict(zip(names, args)); values.update(kwargs)
        if set(values) != set(names):
            raise ValueError("P02_LOCAL_CALLBACK_ARGUMENTS_INVALID")
        return values

    @staticmethod
    def _p02_local_fingerprint(value):
        from decimal import Decimal
        def scalar(item):
            if isinstance(item, Mapping):
                return {str(key): scalar(value) for key, value in item.items()}
            if type(item) in (tuple, list):
                return [scalar(value) for value in item]
            if isinstance(item, datetime):
                return item.isoformat()
            if type(item) is Decimal:
                return str(item)
            if type(item) not in (str, int, float, bool, type(None)):
                raise ValueError("P02_LOCAL_FINGERPRINT_VALUE_UNSUPPORTED")
            return item
        return hashlib.sha256(json.dumps(scalar(value), sort_keys=True, allow_nan=False).encode()).hexdigest()

    def _p02_financial_bundle(self, *, lease, snapshot):
        """Read ONE closed actual standalone bundle; create no financial effects."""
        from decimal import Decimal
        try:
            from ibapi.common import UNSET_DOUBLE
        except ImportError:
            from ibapi.const import UNSET_DOUBLE  # Official SDK 10.50 moved constants.
        from src.storage.sqlite_store import _LocalCooldownFence
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        state, client = self._p02_local, self._p02_local["client"]
        if (type(lease) is not _LocalCooldownFence or lease.owner is not state["store_owner"]
                or not lease.validate() or not state["gate"].locked()
                or state.get("frame_thread") != get_ident() or not state.get("read_frame")
                or not self._p02_runtime_scope_valid() or state.get("financial_owners") is None):
            raise RuntimeError("P02_LOCAL_FINANCIAL_FRAME_UNAVAILABLE")
        cache = client.local_financial_cache_snapshot()
        occurrences = client.local_intake_occurrences()
        candidates = self.native_roundtrip_fee_candidates()
        if len(candidates) != 1:
            raise RuntimeError("P02_LOCAL_TERMINAL_ROUNDTRIP_UNAVAILABLE")
        root_id, candidate = next(iter(candidates.items()))
        root = self._native_orders[root_id]
        if root["request"].get("order_type") != "MKT":
            # This first subset has no retained limit-price contract to verify.
            raise RuntimeError("P02_LOCAL_ENTRY_PRICE_TERMS_UNSUPPORTED")
        if (getattr(self, "_prospective_decisions_by_order_id", {}).get(root_id) != root.get("decision_id")
                or set(self._prospective_decisions_by_order_id) != {root_id}):
            # This first same-process case retains its actual construction slot.
            # Matching rewritten request/SQL records cannot rebind that origin.
            raise RuntimeError("P02_LOCAL_ORIGINAL_DECISION_BINDING_UNAVAILABLE")
        children = [(order_id, order) for order_id, order in self._native_orders.items()
            if order.get("protection_parent_order_id") == root_id]
        if (len(children) != 1 or len(self._native_orders) != 2
                or root.get("request", {}).get("selected_stop_units")
                or root.get("unit_initial_protection_profile")
                or root.get("pmh_failure_exit") or root.get("partial_profit_action")
                or root.get("quarantine") or getattr(self.relationship_manager, "_relationship_plans", {})):
            raise RuntimeError("P02_LOCAL_STANDALONE_SCOPE_UNSUPPORTED")
        child_id, child = children[0]
        if (child.get("request", {}).get("order_type") != "STP"
                or child.get("request", {}).get("relationship_context")
                or child.get("requested") != root["requested"]
                or child.get("filled") != root["requested"]):
            raise RuntimeError("P02_LOCAL_SELECTED_STOP_BINDING_UNAVAILABLE")
        owned = {int(order["broker_order_id"]): (order_id, order)
            for order_id, order in ((root_id, root), (child_id, child))}
        if len(owned) != 2:
            raise RuntimeError("P02_LOCAL_NATIVE_ORDER_ID_CONFLICT")
        protection, registry = state["financial_owners"]
        p = protection._p02_local_source_frame(); r = registry._p02_local_source_frame()
        life = p["trades"].get(root.get("protection_trade_id") or root_id)
        if (not p["supported"] or not r["supported"] or life is None
                or life.state is not PositionLifecycleState.EXITED
                or life.filled_qty != 0 or life.exited_qty != root["requested"]
                or life.intended_qty != root["requested"] or life.stop is None
                or str(life.stop.broker_order_id) != str(child["broker_order_id"])
                or str(life.stop.entry_order_id) != str(root["broker_order_id"])
                or life.selected_stop_price != root["request"].get("stop_loss_price")
                or life.selected_target_price is not None or life.stop_legs
                or p["active_trade_ids"] or p["active_position_qty_by_symbol"]
                or p["pending_exit_requests"] or r["trades"]):
            raise RuntimeError("P02_LOCAL_PROTECTION_CLOSURE_UNAVAILABLE")
        lifecycle = self._trade_lifecycle_engine
        now = datetime.now(timezone.utc)
        fees = lifecycle.native_fee_feedback_snapshot(now=now,
            max_age_seconds=get_ibkr_snapshot_max_age_seconds(), expected_source_client=client)
        if (not fees["required"] or not fees["available"] or set(fees["states"]) != {root_id}
                or fees["states"][root_id]["state"] != "COMPLETE"
                or tuple(fees["states"][root_id]["basis_event_ids"]) != candidate["basis_event_ids"]):
            raise RuntimeError("P02_LOCAL_COMPLETE_FEES_REQUIRED")
        fee_evidence = [row for row in fees["evidence"] if row["root_order_id"] == root_id]
        if len(fee_evidence) != 1 or not fee_evidence[0]["matched_current_basis"]:
            raise RuntimeError("P02_LOCAL_FEE_BASIS_UNAVAILABLE")
        durable = lease.read_committed_accounting()
        def thaw(value):
            if isinstance(value, Mapping):
                return {key: thaw(item) for key, item in value.items()}
            if type(value) in (tuple, list):
                return [thaw(item) for item in value]
            return value
        durable = thaw(durable)
        financial = lifecycle._committed_accounting_from_reader(run_mode="PAPER",
            trading_day_for=self.daily_risk_governor.trading_day_for,
            reader=lambda **unused: deepcopy(durable), include_live=True, target_independent=True)
        if (not financial["available"] or financial["fee_coverage"] != "COMPLETE_DURABLE_BASIS"
                or root_id not in financial["verified_historical_roots"]):
            raise RuntimeError("P02_LOCAL_DURABLE_FINANCIAL_BASIS_UNAVAILABLE")
        fee_id = fee_evidence[0]["event_id"]
        fee_events = [row for row in durable["events"] if row["event_id"] == fee_id]
        if len(fee_events) != 1:
            raise RuntimeError("P02_LOCAL_DURABLE_FEE_EVENT_UNAVAILABLE")
        currency_audit = json.loads(fee_events[0]["payload_json"])["native_roundtrip_fee"]["account_currency_observation"]
        currency = client.local_request_completion("ACCOUNT_CURRENCY_STRICT", currency_audit["request_id"])
        if (currency is None or currency.currency != fee_evidence[0]["currency"]
                or currency.completed_at.isoformat() != currency_audit["completed_at"]
                or currency.client_id != currency_audit["client_id"]
                or currency.connection_epoch != currency_audit["connection_epoch"]):
            raise RuntimeError("P02_LOCAL_CURRENCY_SOURCE_COMPLETION_UNAVAILABLE")
        executions = {row["execution"]["execId"]: row["execution"] for row in candidate["fee_observations"]}
        views = {row["execution"]["execId"]: row for row in candidate["fee_observations"]}
        if (set(key for key, _ in cache["native_executions"]) != set(owned)
                or set(cache["commission_execution_ids"]) != set(executions)):
            raise RuntimeError("P02_LOCAL_UNCLASSIFIED_NATIVE_CACHE")
        bootstrap = {"INITIAL", "initial", "bind", "BASELINE", "managedAccounts", "nextValidId"}
        normalized, by_exec, by_report, by_open, by_status, position_receipts = {}, {}, {}, {}, {}, {}
        last_financial_revision = 0
        for ticket in occurrences:
            if client.local_intake_occurrence(ticket) is not ticket or ticket.failed or not ticket.finished:
                raise RuntimeError("P02_LOCAL_CALLBACK_OCCURRENCE_UNAVAILABLE")
            if ticket.kind in bootstrap:
                continue
            if (ticket.client_object_id != id(client) or ticket.client_id != client.client_id
                    or ticket.connection_epoch != client._position_connection_epoch
                    or ticket.accounts != (state["account"],) or ticket.publication is None):
                raise RuntimeError("P02_LOCAL_CALLBACK_SOURCE_UNAVAILABLE")
            fields, publication = self._p02_callback_fields(ticket), dict(ticket.publication)
            if publication["kind"] != ticket.kind:
                raise RuntimeError("P02_LOCAL_CALLBACK_PUBLICATION_CONFLICT")
            normalized[ticket.ticket_id] = (ticket.raw_fingerprint, ticket.publication)
            if ticket.kind == "execDetails":
                contract, execution = fields["contract"], fields["execution"]
                execution_id = execution.get("execId"); current = executions.get(execution_id)
                if (fields["reqId"] != -1 or current is None
                        or publication.get("execution_id") != execution_id
                        or publication.get("order_id") != current["orderId"]
                        or contract.get("conId") != current["conId"]
                        or contract.get("secType") != "STK" or contract.get("symbol") != current["symbol"]
                        or contract.get("currency") != fee_evidence[0]["currency"]
                        or execution.get("acctNumber") != current["account"]
                        or execution.get("clientId") != current["clientId"]
                        or any(execution.get(key) != current[key] for key in ("orderId", "side", "time"))
                        or any(Decimal(str(execution.get(key))) != current[key]
                            for key in ("shares", "price", "cumQty", "avgPrice"))):
                    raise RuntimeError("P02_LOCAL_EXECUTION_OCCURRENCE_CONFLICT")
                first_occurrence = execution_id not in by_exec
                old = by_exec.setdefault(execution_id, (contract, execution))
                if old != (contract, execution):
                    raise RuntimeError("P02_LOCAL_CORRECTED_EXECUTION_UNSUPPORTED")
                # An identical duplicate creates no new quantity/financial
                # basis and cannot require or renew the source position time.
                if first_occurrence:
                    last_financial_revision = max(last_financial_revision, ticket.revision_end)
            elif ticket.kind == "orderStatus":
                native_id = fields["orderId"]
                if native_id not in owned or publication.get("order_id") != native_id:
                    raise RuntimeError("P02_LOCAL_STATUS_OWNER_UNAVAILABLE")
                _, order = owned[native_id]
                filled, remaining = fields["filled"], fields["remaining"]
                prefix = [row for row in executions.values() if row["orderId"] == native_id
                    and row["cumQty"] <= Decimal(str(filled))]
                quantity = sum((row["shares"] for row in prefix), Decimal(0))
                notional = sum((row["shares"] * row["price"] for row in prefix), Decimal(0))
                if (type(filled) not in (int, float, Decimal) or type(remaining) not in (int, float, Decimal)
                        or filled != int(filled) or remaining != int(remaining)
                        or filled < 0 or remaining < 0 or filled + remaining != order["requested"]
                        or fields["clientId"] != client.client_id
                        or fields["parentId"] != (0 if native_id == int(root["broker_order_id"]) else int(root["broker_order_id"]))
                        or quantity != filled or (filled and notional / quantity != Decimal(str(fields["avgFillPrice"])))
                        or fields["status"] not in self.VALID_IBKR_STATUSES
                        or (fields["status"].upper() == "FILLED" and (remaining or filled != order["requested"]))):
                    raise RuntimeError("P02_LOCAL_STATUS_PREFIX_UNAVAILABLE")
                by_status[native_id] = fields
            elif ticket.kind == "openOrder":
                native_id, contract, order = fields["orderId"], fields["contract"], fields["order"]
                if native_id not in owned or publication.get("order_id") != native_id:
                    raise RuntimeError("P02_LOCAL_OPEN_ORDER_OWNER_UNAVAILABLE")
                _, retained = owned[native_id]; request = retained["request"]
                entry_ack = native_id == int(root["broker_order_id"])
                # Existing native owner terms: IbkrLiveBroker's MKT intake uses
                # DAY, its original protective STP uses GTC, and both native
                # builders enable outsideRth.  An unset price is the SDK's
                # actual sentinel, not a numeric price/tolerance/default target.
                if (order.get("tif") != ("DAY" if entry_ack else "GTC")
                        or order.get("outsideRth") is not True
                        or order.get("transmit") is not True
                        or order.get("lmtPrice") != UNSET_DOUBLE
                        or (entry_ack and order.get("auxPrice") != UNSET_DOUBLE)
                        or fields["orderState"].get("status") not in self.VALID_IBKR_STATUSES):
                    raise RuntimeError("P02_LOCAL_OPEN_ORDER_NATIVE_TERMS_UNAVAILABLE")
                if (contract.get("conId") != root["security_id"] or contract.get("symbol") != root["symbol"]
                        or contract.get("secType") != "STK" or contract.get("currency") != fee_evidence[0]["currency"]
                        or order.get("action") != ("BUY" if native_id == int(root["broker_order_id"]) else "SELL")
                        or order.get("orderType") != request["order_type"]
                        or order.get("totalQuantity") != retained["requested"]
                        or order.get("account") != state["account"]
                        or order.get("clientId") != client.client_id
                        or order.get("orderRef") != (root_id if native_id == int(root["broker_order_id"])
                            else "PROTECT|" + life.trade_id)
                        or order.get("parentId") != (0 if native_id == int(root["broker_order_id"]) else int(root["broker_order_id"]))
                        or (request["order_type"] == "STP" and order.get("auxPrice") != root["request"]["stop_loss_price"])):
                    raise RuntimeError("P02_LOCAL_OPEN_ORDER_BINDING_CONFLICT")
                if native_id in by_open and any(by_open[native_id][key] != fields[key]
                        for key in ("contract", "order")):
                    raise RuntimeError("P02_LOCAL_ORDER_AMENDMENT_UNSUPPORTED")
                by_open[native_id] = fields
            elif ticket.kind == "commissionReport":
                report = fields["commissionReport"]; view = views.get(report.get("execId"))
                amount_field = ("commissionAndFees" if report.get("_native_type") == "CommissionAndFeesReport"
                    else "commission")
                if (view is None or publication.get("execution_id") != report["execId"]
                        or Decimal(str(report.get(amount_field))) != view["amount"]
                        or report.get("currency") != view["report_currency"]):
                    raise RuntimeError("P02_LOCAL_FEE_OCCURRENCE_CONFLICT")
                previous_report = by_report.setdefault(report["execId"], report)
                if previous_report != report:
                    raise RuntimeError("P02_LOCAL_CORRECTED_FEE_OCCURRENCE_UNSUPPORTED")
            elif ticket.kind in {"accountSummary", "accountSummaryEnd"}:
                if (fields["reqId"] != currency.request_id
                        or publication.get("request_id") != currency.request_id
                        or publication.get("context_id") != currency.context_id
                        or ticket.ticket_id not in currency.callback_ticket_ids):
                    raise RuntimeError("P02_LOCAL_CURRENCY_OCCURRENCE_UNAVAILABLE")
            elif ticket.kind in {"positionMulti", "positionMultiEnd"}:
                receipt = client.local_request_completion("POSITIONS_MULTI", fields["reqId"])
                if (receipt is None or publication.get("request_id") != receipt.request_id
                        or publication.get("context_id") != receipt.context_id
                        or ticket.ticket_id not in receipt.callback_ticket_ids):
                    raise RuntimeError("P02_LOCAL_POSITION_OCCURRENCE_UNAVAILABLE")
                position_receipts[receipt.request_id] = receipt
            else:
                raise RuntimeError("P02_LOCAL_CALLBACK_KIND_UNSUPPORTED")
        if set(by_exec) != set(executions) or set(by_status) != set(owned) or set(by_open) != set(owned):
            raise RuntimeError("P02_LOCAL_SOURCE_OCCURRENCE_COVERAGE_MISSING")
        latest_fill = max(row["timestamp_utc"] for row in executions.values())
        positions = [receipt for receipt in position_receipts.values()
            if receipt.revision_start > last_financial_revision and receipt.completed_at >= latest_fill
            and 0 <= (now - receipt.completed_at).total_seconds() <= get_ibkr_snapshot_max_age_seconds()
            and all(row["quantity"] == 0 for row in receipt.rows)]
        if not positions:
            raise RuntimeError("P02_LOCAL_POST_FILL_FLAT_SOURCE_UNAVAILABLE")
        for native_id, raw in cache["order_status"]:
            if native_id not in by_status:
                raise RuntimeError("P02_LOCAL_UNCLASSIFIED_STATUS_CACHE")
            saved = self._p02_source_value(raw); expected = by_status[native_id]
            if any(saved.get(key) != expected[key] for key in ("status", "filled", "remaining", "avgFillPrice", "lastFillPrice")):
                raise RuntimeError("P02_LOCAL_STATUS_CACHE_CHANGED")
        for native_id, raw in cache["open_orders_snapshot"]:
            saved = self._p02_source_value(raw); expected = by_open.get(native_id)
            if expected is None or any(saved.get(key) != expected[key] for key in ("contract", "order", "orderState")):
                raise RuntimeError("P02_LOCAL_OPEN_CACHE_CHANGED")
        for raw in cache["executions_snapshot"]:
            saved = self._p02_source_value(raw); expected = by_exec.get(saved.get("execution", {}).get("execId"))
            if expected is None or (saved.get("contract"), saved.get("execution")) != expected:
                raise RuntimeError("P02_LOCAL_EXECUTION_CACHE_CHANGED")
        native_state = dict(version=1, mode="PAPER", orders=deepcopy(self._native_orders))
        matches = [row for row in durable["native_states"] if row.get("run_id") == self._storage_engine.run_id
            and json.loads(row["reason"]) == native_state]
        if len(matches) != 1:
            raise RuntimeError("P02_LOCAL_DURABLE_REQUEST_STATE_UNAVAILABLE")
        if not lease.validate() or self._p02_native_version(client.local_intake_snapshot()) != self._p02_native_version(snapshot):
            raise RuntimeError("P02_LOCAL_FINANCIAL_SOURCE_CHANGED")
        fingerprint = self._p02_local_fingerprint(dict(root=root_id, native_state=native_state,
            cache=cache, occurrences=normalized, fees=fee_evidence,
            financial_events=[row for row in financial["events"] if row["lifecycle_trade_id"] == root_id],
            protection_revision=p["revision"], registry_revision=r["revision"],
            position_request_id=max(positions, key=lambda row: row.revision_end).request_id))
        return dict(root_order_id=root_id, native_state=native_state,
            current_run_id=self._storage_engine.run_id, fingerprint=fingerprint,
            occurrences=normalized, owner_versions=self._p02_financial_owner_versions())

    def _p02_collected_read(self):
        """Inspect the actual collector's effects through the original journal."""
        state = self._p02_local
        client = state["client"]
        snapshot = client.local_intake_snapshot()
        if (state["uncertain"] or not self._p02_native_scope_valid(client)
                or self._p02_snapshot_field(snapshot,"inflight",())
                or getattr(self,"_native_quarantined",False)
                or getattr(self,"_failsafe_block_new_entries",False)):
            raise RuntimeError("P02_LOCAL_COLLECTED_SOURCE_UNAVAILABLE")
        for owner in state.get("financial_owners", ()):
            if not owner._p02_local_source_frame()["supported"]:
                raise RuntimeError("P02_LOCAL_FINANCIAL_OWNER_CHANGED")
        if not client._lock.acquire(blocking=False):
            raise RuntimeError("P02_LOCAL_NATIVE_CACHE_BUSY")
        try:
            nonempty = bool(any(client._exec_details_by_order.values()) or client._order_status
                or client._open_orders_snapshot or client._executions_snapshot
                or self._native_orders)
        finally:
            client._lock.release()
        if any(not row.get("terminal") or row.get("cached_update_in_progress")
                or row.get("owner_effect_pending") or row.get("lifecycle_application_rejected")
                or any(frame.get("state") != "COMPLETE" or frame.get("accounting_complete") is not True
                    for frame in row.get("canonical_feedback",()))
                for _,_,row in self._native_feedback_orders()):
            raise RuntimeError("P02_LOCAL_OWNED_REQUEST_UNRESOLVED")
        feedback = self._trade_lifecycle_engine.native_feedback_snapshot()
        if feedback.get("required") and not feedback.get("available"):
            raise RuntimeError("P02_LOCAL_CANONICAL_ACCOUNTING_UNAVAILABLE")
        storage = self._storage_engine.local_cooldown_state()
        with self._storage_engine.acquire_local_cooldown_fence(run_mode="PAPER",
                expected_revision=storage["revision"]) as fence:
            journal = fence.read_committed_accounting()
            bundle = self._p02_financial_bundle(lease=fence, snapshot=snapshot) if nonempty else None
            # A coherent successful read is evidence only of this local state.
            # It does not attest broker intake/history or restore ownership.
            fingerprint = hashlib.sha256(repr(journal).encode()).hexdigest()
            if not fence.validate() or self._p02_native_version(client.local_intake_snapshot()) != self._p02_native_version(snapshot):
                raise RuntimeError("P02_LOCAL_COLLECTED_SOURCE_CHANGED")
        return snapshot, fingerprint, bundle

    def _p02_after_actual_collection(self):
        state = self._p02_local
        if not state["gate"].acquire(blocking=False):
            return
        read_token = None
        try:
            read_token = self._p02_begin_read_frame()
            state["settlement_thread"] = get_ident()
            snapshot, fingerprint, bundle = self._p02_collected_read()
            dirty = tuple(self._p02_snapshot_field(snapshot,"dirty",()))
            for ticket in dirty:
                kind = self._p02_snapshot_field(ticket,"kind","")
                bootstrap = kind in {"INITIAL","initial","bind","BASELINE","managedAccounts","nextValidId"}
                if not bootstrap and (bundle is None or ticket.ticket_id not in bundle["occurrences"]):
                    return
                receipt = _P02LocalSettlement(self,state["client"],ticket,
                    self._p02_snapshot_field(snapshot,"revision"),fingerprint,
                    bundle["fingerprint"] if bundle is not None else None,
                    self._p02_local_fingerprint(bundle["occurrences"][ticket.ticket_id]) if not bootstrap else None)
                state["receipts"][id(ticket)] = receipt
                # Native verifies outside its I lock. The receipt came only
                # from the real collector's completed owner/read frame.
                state["client"].settle_local_intake(ticket,receipt)
                snapshot, fingerprint, bundle = self._p02_collected_read()
            if not self._p02_snapshot_field(snapshot,"dirty",()):
                state["synchronized"] = (self._p02_native_version(snapshot),state["revision"],
                    self._trade_lifecycle_engine._p02_local_revision,self._p02_financial_owner_versions())
        except Exception as exc:
            # Missing evidence never clears an existing safety/uncertainty latch.
            state["synchronized"] = None
            state["settlement_unavailable"] = str(exc)
        finally:
            state["receipts"].clear()
            state["settlement_thread"] = None
            if read_token is not None:
                self._p02_end_read_frame(read_token)
            state["gate"].release()

    def _verify_local_intake_settlement(self, client, ticket, committed_binding):
        state = getattr(self,"_p02_local",None)
        if (state is None or type(committed_binding) is not _P02LocalSettlement
                or state["receipts"].get(id(ticket)) is not committed_binding
                or committed_binding.owner is not self or committed_binding.client is not client
                or committed_binding.ticket is not ticket or state["client"] is not client):
            return False
        # Called only inside the still-owned collector verification frame;
        # ordinary callers cannot mint/serialize/renew this receipt.
        if not state["gate"].locked() or state.get("settlement_thread") != get_ident():
            return False
        snapshot, fingerprint, bundle = self._p02_collected_read()
        return bool(self._p02_snapshot_field(snapshot,"revision") == committed_binding.revision
            and fingerprint == committed_binding.journal_fingerprint
            and (bundle["fingerprint"] if bundle is not None else None) == committed_binding.financial_fingerprint
            and (committed_binding.occurrence_fingerprint is None or (bundle is not None
                and ticket.ticket_id in bundle["occurrences"]
                and self._p02_local_fingerprint(bundle["occurrences"][ticket.ticket_id])
                    == committed_binding.occurrence_fingerprint)))

    def observe_p02_local_cooldown(self, *, identity, context_fingerprint: str,
                                   assessed_at: datetime) -> _P02LocalObservation:
        state = getattr(self, "_p02_local", None)
        if (state is None or not isinstance(context_fingerprint,str) or not context_fingerprint
                or not isinstance(assessed_at,datetime) or assessed_at.utcoffset() is None
                or assessed_at > datetime.now(timezone.utc)):
            raise RuntimeError("P02_LOCAL_OBSERVATION_UNAVAILABLE")
        if not state["gate"].acquire(blocking=False):
            raise RuntimeError("P02_LOCAL_OWNER_BUSY")
        read_token = None
        try:
            read_token = self._p02_begin_read_frame()
            client = state["client"]
            snapshot = client.local_intake_snapshot()
            storage = self._storage_engine.local_cooldown_state()
            current = (self._p02_native_version(snapshot), state["revision"],
                self._trade_lifecycle_engine._p02_local_revision,self._p02_financial_owner_versions())
            if not self._p02_runtime_scope_valid():
                from src.strategies.statistical_intraday_momentum.strategy_policy import default_policy
                unavailable = dict(policy="P02_OBSERVABLE_LOCAL_COOLDOWN_V1",basis="OBSERVABLE_LOCAL_STATE",
                    client_scope=state["client_scope"],
                    available=False,local_condition_satisfied=False,timing="UNKNOWN",coverage="UNKNOWN",
                    broker_history_complete=False,admission_authorized=False,
                    duration_seconds=default_policy().activation.cooldown_seconds,last_entry_at=None,
                    expires_at=None,entries=(),scope={},findings=("P02_LOCAL_RUNTIME_SCOPE_CHANGED",),
                    journal_fingerprint=None,journal_read_available=False)
                evidence = _P02LocalObservation(self,identity,context_fingerprint,assessed_at,
                    (*current,storage["revision"],id(self._storage_engine),id(state["store_owner"])),
                    _p02_detach(unavailable))
                state["observations"][id(evidence)] = evidence
                return evidence
            findings = []
            for owner in state.get("financial_owners", ()):
                try:
                    if not owner._p02_local_source_frame()["supported"]:
                        raise RuntimeError("P02_LOCAL_FINANCIAL_OWNER_CHANGED")
                except Exception:
                    findings.append("P02_LOCAL_FINANCIAL_OWNER_CHANGED")
            if state["uncertain"]:
                findings.append(state["uncertain"])
            if (not self._p02_native_scope_valid(client)
                    or self._p02_snapshot_field(snapshot,"inflight",())
                    or self._p02_snapshot_field(snapshot,"dirty",())
                    or state["synchronized"] != current):
                findings.append("P02_LOCAL_INTAKE_NOT_SETTLED")
            if (getattr(self,"_native_quarantined",False)
                    or getattr(self,"_failsafe_block_new_entries",False)):
                findings.append("P02_LOCAL_EXISTING_SAFETY_VETO")
            with self._storage_engine.acquire_local_cooldown_fence(run_mode="PAPER",
                    expected_revision=storage["revision"]) as lease:
                observation = self._trade_lifecycle_engine._p02_local_journal_observation(
                    authority=self,lease=lease,account=state["account"],identity=identity,
                    run_mode="PAPER",assessed_at=assessed_at)
                observation["client_scope"] = state["client_scope"]
                after = client.local_intake_snapshot()
                if self._p02_native_version(after) != current[0] or not lease.validate():
                    findings.append("P02_LOCAL_SOURCE_CHANGED")
                observation["findings"] = sorted(set(observation["findings"] + findings))
                observation["available"] = observation["available"] and not findings
                observation["local_condition_satisfied"] = bool(observation["available"]
                    and observation["local_condition_satisfied"])
                source = (*current,lease.revision,id(self._storage_engine),id(lease.owner),
                    observation["governor_owner_id"])
            evidence = _P02LocalObservation(self,identity,context_fingerprint,assessed_at,
                source,_p02_detach(observation))
            state["observations"][id(evidence)] = evidence
            return evidence
        finally:
            if read_token is not None:
                self._p02_end_read_frame(read_token)
            state["gate"].release()

    def revalidate_p02_local_cooldown(self, observation, *, assessed_at: datetime,
                                      stage: str = "LOCAL_CHECK") -> bool:
        state = getattr(self,"_p02_local",None)
        if (type(observation) is not _P02LocalObservation or observation.owner is not self
                or state is None or state["observations"].get(id(observation)) is not observation
                or stage != "LOCAL_CHECK"):
            # Actual proposal/risk/final native entry is not enrolled by this
            # foundation. A component token never manufactures a green decision.
            return False
        fresh = self.observe_p02_local_cooldown(identity=observation.identity,
            context_fingerprint=observation.context_fingerprint,assessed_at=assessed_at)
        return bool(observation.local_condition_satisfied and fresh.local_condition_satisfied
            and observation.source_version == fresh.source_version
            and observation["journal_fingerprint"] == fresh["journal_fingerprint"]
            and fresh.assessed_at >= observation.assessed_at)

    def bind_native_order_scope(self, *, account, client, as_of, scope_identity=None) -> None:
        # Existing complete position-snapshot authority, not a caller config flag.
        self._native_scope = (account, client, as_of) if isinstance(account, str) and account.strip() and client is not None else None
        self._native_position_scope_identity = scope_identity if self._native_scope else None

    @property
    def paper_entry_capital_required(self) -> bool:
        from src.brokers.ibkr_live_broker import IbkrLiveBroker

        return (self.run_mode == RunMode.PAPER
                and isinstance(self._provider, IbkrExecutionProvider)
                and isinstance(self._provider.broker, IbkrLiveBroker))

    def collect_paper_entry_capital(self) -> PaperEntryCapital | None:
        if not self.paper_entry_capital_required:
            return None
        scope = self._native_scope
        client = self._native_callback_client()
        if scope is None or scope[1] is not client or not self._paper_order_scope_fresh(scope, datetime.now(timezone.utc)):
            return None
        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient

        position_identity = self._native_position_scope_identity
        if (not isinstance(client, IbkrClient) or position_identity is None
                or client.account_capital_scope(scope[0]) != position_identity):
            return None
        release = getattr(self, "_paper_release", None)
        result = client.account_capital_snapshot(expected_account=scope[0], require_settled_usd=release is not None)
        return PaperEntryCapital(client, scope[0], result, require_settled_usd=release is not None,
                                 entry_fee_ceiling=release.entry_fee_ceiling if release is not None else None)

    @staticmethod
    def _paper_order_scope_fresh(scope, now) -> bool:
        stamp = scope[2]
        return (isinstance(stamp, datetime) and stamp.utcoffset() is not None
                and 0 <= (now - stamp).total_seconds() <= get_ibkr_snapshot_max_age_seconds())

    def _paper_entry_capital(self, evidence, *, now) -> tuple[str | None, dict[str, float]]:
        if not isinstance(evidence, PaperEntryCapital):
            return "PAPER_CAPITAL_UNAVAILABLE", {}
        scope = self._native_scope
        if (scope is None or scope[0] != evidence.account or scope[1] is not evidence.client
                or self._native_callback_client() is not evidence.client):
            return "PAPER_CAPITAL_SCOPE_CHANGED", {}
        if not self._paper_order_scope_fresh(scope, now):
            return "PAPER_CAPITAL_POSITION_SCOPE_STALE", {}
        if (self._native_position_scope_identity is None
                or evidence.client.account_capital_scope(evidence.account) != self._native_position_scope_identity):
            return "PAPER_CAPITAL_POSITION_SCOPE_CHANGED", {}
        return evidence.inspect(now)

    def paper_entry_capital_rejection(self, evidence) -> str | None:
        return self._paper_entry_capital(evidence, now=datetime.now(timezone.utc))[0]

    def _save_native_orders(self) -> None:
        from copy import deepcopy
        state = {"version": 1, "mode": self.run_mode.value, "orders": deepcopy(self._native_orders)}
        try:
            self._storage_engine.store_execution_order_state(
                "execution.native_orders.v1:" + self.run_mode.value, state, expected=self._native_state)
            self._native_state = state
        except BaseException:
            self._native_quarantined = True
            self._failsafe_block_new_entries = True
            self._mark_capital_recovery_failed("NATIVE_ORDER_STATE_PERSISTENCE_UNRESOLVED")
            raise

    def _load_native_orders(self) -> None:
        if self._native_loaded:
            if self._native_quarantined:
                raise RuntimeError("NATIVE_ORDER_RECOVERY_REQUIRED")
            return
        store = self._storage_engine
        if (store is None or not getattr(store, "enabled", False) or getattr(store, "backend", None) != "sqlite"
                or not callable(getattr(store, "store_execution_order_state", None))):
            raise RuntimeError("NATIVE_ORDER_STORAGE_UNAVAILABLE")
        state = store.fetch_management_state("execution.native_orders.v1:" + self.run_mode.value)
        self._native_loaded = True
        self._native_state = state
        if state is not None:
            # No process-local accounting/manager effect can be reconstructed from
            # a request snapshot. Restored records are inspection-only, no replay.
            self._native_quarantined = True
            self._failsafe_block_new_entries = True
            if hasattr(self, "post_fill_lifecycle"):
                self._mark_capital_recovery_failed("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")

    @staticmethod
    def _native_restart_read(row, name, default=None):
        if isinstance(row, dict):
            return row.get(name, default)
        return getattr(row, name, default)

    def _paper_native_restart_snapshot(self) -> dict:
        """Validate one exact supervised ABCD position and its working stop."""
        state = self._native_state
        if (self.run_mode != RunMode.PAPER or not self.paper_entry_capital_required
                or not isinstance(state, dict) or state.get("version") != 1
                or state.get("mode") != "PAPER" or not isinstance(state.get("orders"), dict)):
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        retained = state["orders"]
        roots = [(key, row) for key, row in retained.items()
                 if isinstance(row, dict) and row.get("protection_parent_order_id") is None]
        if len(retained) != 2 or len(roots) != 1:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        root_id, root = roots[0]
        children = [(key, row) for key, row in retained.items()
                    if isinstance(row, dict) and row.get("protection_parent_order_id") == root_id]
        if len(children) != 1:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        child_id, child = children[0]
        request = root.get("request")
        stop_request = child.get("request")
        forbidden = ("quarantine", "cached_update_in_progress", "owner_effect_pending",
                     "lifecycle_application_rejected", "unresolved_update", "pending_initial_stop_identity")
        standalone_child_forbidden = (
            "action", "owner_effect_version", "close_role", "unit_profit_exit",
            "unit_amendment", "unit_close_coverage_confirmed", "unit_connection_epoch",
            "unit_client_id", "unit_initial_protection_profile", "pmh_failure_exit",
            "pmh_management_expired", "stop_price_revision", "shutdown_cancel_sent",
        )
        feedback = [item for row in (root, child) for item in row.get("canonical_feedback", [])]
        try:
            stop = Decimal(str(request["stop_loss_price"]))
            limit = Decimal(str(request["limit_price"]))
            root_native_raw = root["broker_order_id"]
            child_native_raw = child["broker_order_id"]
            if isinstance(root_native_raw, bool) or isinstance(child_native_raw, bool):
                raise ValueError("boolean native order identity")
            root_native = int(root_native_raw)
            child_native = int(child_native_raw)
            scope = (root["native_client_id"], root["native_connection_epoch"],
                     root["native_account_scope_generation"])
            perm_id = child["broker_perm_id"]
            con_id = root["security_id"]
            child_notional = Decimal(str(child["notional"]))
            expected_stop_request = asdict(BrokerOrderRequest(
                client_order_id=child_id,
                symbol=root["symbol"],
                direction="SELL",
                quantity=1,
                order_type="STP",
                trader_type=request.get("trader_type"),
                strategy_name=request.get("strategy_name"),
                setup_family_id=request.get("setup_family_id"),
                trigger_id=request.get("trigger_id"),
                target_model=request.get("target_model"),
            ))
            valid = (
                type(root_id) is str and bool(root_id) and root_id == request["client_order_id"]
                and type(child_id) is str and bool(child_id) and child_id == stop_request["client_order_id"]
                and request["setup_family_id"] == "ABCD"
                and request.get("relationship_context") is None
                and request["strategy_name"] in {"RossMomentumStrategyV1", "ross_momentum"}
                and request["quantity"] == 1 and type(request["quantity"]) is int
                and request["order_type"] == "LMT" and request.get("take_profit_price") is None
                and stop.is_finite() and limit.is_finite() and Decimal(0) < stop < limit
                and root.get("mode") == "PAPER" and root.get("side") in {"LONG", "BUY"}
                and root.get("symbol") == str(request["symbol"]).upper()
                and root.get("requested") == root.get("filled") == 1
                and root.get("terminal") is True and str(root.get("status")).upper() == "FILLED"
                and root_native > 0 and child_native > 0 and root_native != child_native
                and type(con_id) is int and con_id > 0
                and type(root.get("account")) is str and bool(root["account"])
                and all(type(value) is int and value >= 0 for value in scope) and scope[0] > 0
                and child.get("account") == root["account"]
                and child.get("mode") == root["mode"] == "PAPER"
                and child.get("symbol") == root["symbol"] and child.get("side") == "SELL"
                and all(child.get(key, root[key]) == root[key] for key in (
                    "native_client_id", "native_connection_epoch",
                    "native_account_scope_generation") if key in child)
                and child.get("security_id", con_id) == con_id
                and stop_request == expected_stop_request
                and not isinstance(child["notional"], bool)
                and child_notional.is_finite() and child_notional == 0
                and not any(key in child for key in standalone_child_forbidden)
                and child.get("requested") == 1 and child.get("filled") == 0
                and child.get("terminal") is False
                and str(child.get("status")).upper() in {"SUBMITTED", "PRESUBMITTED"}
                and child.get("protection_trade_id") == root_id
                and child.get("decision_id") == root.get("decision_id")
                and type(perm_id) is int and 0 < perm_id < 2**63 - 1
                and not any(key in row for row in (root, child) for key in forbidden)
                and all(isinstance(item, dict) and item.get("state") == "COMPLETE"
                        and item.get("accounting_complete") is True for item in feedback)
            )
        except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
            valid = False
        if not valid:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")

        client = self._native_callback_client()
        if (client is None or getattr(client, "client_id", None) != scope[0]
                or getattr(client, "_position_connection_epoch", None) != scope[1]):
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        positions_result = client.position_snapshot()
        completed_at = getattr(positions_result, "completed_at", None)
        try:
            snapshot_age = (datetime.now(timezone.utc) - completed_at).total_seconds()
            current_scope = client.account_capital_scope(root["account"])
            position_snapshot_valid = (
                getattr(positions_result, "status", None) == "COMPLETE"
                and getattr(positions_result, "account", None) == root["account"]
                and getattr(positions_result, "scope_identity", None) == scope
                and current_scope == scope
                and completed_at.tzinfo is not None
                and completed_at.utcoffset() is not None
                and 0 <= snapshot_age <= get_ibkr_snapshot_max_age_seconds()
            )
        except (AttributeError, TypeError, ValueError):
            position_snapshot_valid = False
        if not position_snapshot_valid:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        positions = [row for row in list(getattr(positions_result, "rows", ()) or ())
                     if Decimal(str(self._native_restart_read(row, "position", 0))) != 0]
        if len(positions) != 1:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        position = positions[0]
        contract = self._native_restart_read(position, "contract")
        try:
            position_valid = (
                self._native_restart_read(position, "account") == root["account"]
                and self._native_restart_read(position, "symbol") == root["symbol"]
                and Decimal(str(self._native_restart_read(position, "position"))) == Decimal(1)
                and getattr(contract, "conId", None) == con_id
                and getattr(contract, "symbol", None) == root["symbol"]
                and getattr(contract, "secType", None) == "STK"
            )
        except (InvalidOperation, TypeError, ValueError):
            position_valid = False
        if not position_valid:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")

        broker_orders = list(self._provider.get_open_orders(
            require_complete=True, expected_client=client))
        if len(broker_orders) != 1:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        try:
            account_orders = self._paper_release.observe_account_orders(client)
            account_rows = tuple(account_orders.rows)
        except (AttributeError, TypeError, ValueError):
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED") from None
        if len(account_rows) != 1:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        account_order = account_rows[0]
        observed = broker_orders[0]
        metadata = self._native_restart_read(observed, "metadata", {}) or {}
        try:
            order_valid = (
                self._native_restart_read(observed, "order_id") == str(child_native)
                and self._native_restart_read(observed, "symbol") == root["symbol"]
                and str(self._native_restart_read(observed, "status", "")).upper()
                    in {"SUBMITTED", "PRESUBMITTED"}
                and str(self._native_restart_read(observed, "order_type", "")).upper() == "STP"
                and str(self._native_restart_read(observed, "parent_order_id")) == str(root_native)
                and metadata.get("side") == "SELL"
                and type(metadata.get("quantity")) is int
                and type(metadata.get("native_quantity")) is int
                and metadata.get("quantity") == metadata.get("native_quantity") == 1
                and Decimal(str(metadata.get("stop_price"))) == stop
                and metadata.get("trade_id") == root_id
                and metadata.get("order_ref") == "PROTECT|" + root_id
                and type(metadata.get("con_id")) is int and metadata.get("con_id") == con_id
                and type(metadata.get("perm_id")) is int and metadata.get("perm_id") == perm_id
                and metadata.get("account") == root["account"]
                and type(metadata.get("client_id")) is int and metadata.get("client_id") == scope[0]
            )
        except (InvalidOperation, TypeError, ValueError):
            order_valid = False
        if not order_valid:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        try:
            account_order_valid = (
                account_order.account == root["account"]
                and account_order.order_id == child_native
                and account_order.client_id == scope[0]
                and account_order.perm_id == perm_id
                and account_order.con_id == con_id
                and account_order.symbol == root["symbol"]
                and account_order.parent_id == root_native
                and account_order.order_ref == "PROTECT|" + root_id
                and account_order.action.upper() == "SELL"
                and account_order.order_type.upper() == "STP"
                and account_order.status.upper() in {"SUBMITTED", "PRESUBMITTED"}
                and Decimal(str(account_order.total_quantity)) == Decimal(1)
                and Decimal(str(account_order.stop_price)) == stop
            )
        except (AttributeError, InvalidOperation, TypeError, ValueError):
            account_order_valid = False
        if not account_order_valid:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        fingerprint = (
            root_id, child_id, root["account"], root["symbol"], con_id, scope,
            str(root_native), str(child_native), str(stop), perm_id,
            request["strategy_name"], request.get("trader_type"),
            request["setup_family_id"], request.get("trigger_id"),
            request.get("target_model"),
            account_order.account, account_order.order_id, account_order.client_id,
            account_order.perm_id, account_order.con_id, account_order.symbol,
            account_order.parent_id, account_order.order_ref,
            account_order.action.upper(), account_order.order_type.upper(),
            account_order.status.upper(), str(account_order.total_quantity),
            str(account_order.stop_price),
        )
        return {
            "root_id": root_id, "child_id": child_id, "root": root, "child": child,
            "positions": positions, "orders": broker_orders, "scope": scope,
            "account": root["account"], "completed_at": positions_result.completed_at,
            "fingerprint": fingerprint,
        }

    def _restore_paper_native_restart(self, recovery: dict) -> None:
        root_id, child_id = recovery["root_id"], recovery["child_id"]
        root, child = recovery["root"], recovery["child"]
        canonical = list(self._trade_lifecycle_engine.get_open_lifecycle_trades()
                         if self._trade_lifecycle_engine is not None else [])
        life = self.post_fill_lifecycle.get_trade(root_id)
        try:
            accounting = canonical[0]
            request = root["request"]
            stop = Decimal(str(request["stop_loss_price"]))
            entry = Decimal(str(accounting.entry_avg_price))
            valid = (
                len(canonical) == 1 and accounting.lifecycle_trade_id == root_id
                and accounting.symbol == root["symbol"] and accounting.quantity_open == 1
                and accounting.quantity_closed == 0 and accounting.status in {"OPEN", "PARTIALLY_CLOSED"}
                and entry.is_finite() and entry > 0
                and Decimal(str(accounting.stop_price)) == stop
                and accounting.strategy_name == request["strategy_name"]
                and set(accounting.source_order_ids) == {str(root["broker_order_id"])}
                and life is not None and life.trade_id == root_id
                and life.symbol == root["symbol"] and life.filled_qty == 1
                and life.exited_qty == 0 and life.target is None and life.stop is not None
                and str(life.stop.broker_order_id) == str(child["broker_order_id"])
                and Decimal(str(life.stop.trigger_price)) == stop
                and life.stop.quantity == 1
            )
        except (AttributeError, IndexError, InvalidOperation, TypeError, ValueError):
            valid = False
        if not valid:
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        life.stop.entry_order_id = str(root["broker_order_id"])
        life.stop.entry_intent_id = root_id
        life.stop.lifecycle_trade_id = root_id
        life.stop.strategy_owner = root["request"]["strategy_name"]
        life.preserve_selected_protection = True
        life.selected_stop_price = float(root["request"]["stop_loss_price"])
        self._native_orders = deepcopy(self._native_state["orders"])
        self.bind_native_order_scope(
            account=recovery["account"], client=self._native_callback_client(),
            as_of=recovery["completed_at"], scope_identity=recovery["scope"])
        self.position_records[root_id] = {
            "trade_id": root_id, "symbol": root["symbol"], "direction": root["side"],
            "order_type": root["request"]["order_type"],
            "strategy_name": root["request"]["strategy_name"], "filled_qty": 1,
            "remaining_qty": 0, "entry_price": float(accounting.entry_avg_price),
            "timestamp": time.time(), "lifecycle": {"success": True, "recovered": True},
        }


    def _native_callback_client(self):
        manager = getattr(self._provider.broker, "connection_manager", None)
        client = getattr(manager, "existing_client", None)
        # Existing test/legacy boundary compatibility, not the live manager API.
        return client if client is not None else getattr(manager, "optional_client", None)

    def _native_entry_dispatch_fingerprint(self, request, client, order_id, contract, order) -> str:
        """Freeze a finalized standalone entry descriptor for local journaling."""
        from ibapi.common import UNSET_INTEGER

        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient

        scope, identity = self._native_scope, self._native_position_scope_identity
        if (self.run_mode not in {RunMode.PAPER, RunMode.LIVE}
                or get_config("RUN_MODE_EFFECTIVE") != self.run_mode.value
                or not isinstance(client, IbkrClient) or self._native_callback_client() is not client
                or scope is None or scope[1] is not client
                or not self._paper_order_scope_fresh(scope, datetime.now(timezone.utc))
                or not _valid_native_order_allocation(order_id)
                or type(identity) is not tuple or len(identity) != 3
                or any(type(part) is not int or part < 0 for part in identity)
                or identity[0] >= UNSET_INTEGER
                or client.account_capital_scope(scope[0], request_ids=(order_id,)) != identity):
            raise RuntimeError("NATIVE_ENTRY_DISPATCH_SCOPE_UNVERIFIED")
        try:
            descriptors = IbkrClient.local_native_order_fingerprint(contract, order)
            if (not self._prospective_decisions_by_order_id.get(request.client_order_id)
                    or type(request.quantity) is not int or request.quantity <= 0
                    or request.direction.upper() not in {"LONG", "BUY"} or request.relationship_context
                    or contract.symbol != request.symbol.upper() or contract.secType != "STK"
                    or contract.currency != "USD" or type(contract.conId) is not int
                    or not 0 <= contract.conId < UNSET_INTEGER
                    or order.account != scope[0] or order.orderRef != request.client_order_id
                    or order.action != "BUY" or isinstance(order.totalQuantity, bool)
                    or order.totalQuantity != request.quantity or order.orderType != request.order_type):
                raise ValueError("Standalone native descriptor does not match the scoped request")
            if self.run_mode == RunMode.LIVE:
                limit, stop = Decimal(str(request.limit_price)), Decimal(str(request.stop_loss_price))
                if (request.strategy_name not in {"RossMomentumStrategyV1", "ross_momentum"}
                        or request.setup_family_id != "ABCD" or request.quantity != 1 or contract.conId <= 0
                        or identity[0] <= 0
                        or request.order_type != "LMT" or request.selected_stop_units
                        or contract.exchange != "SMART" or order.tif != "DAY" or order.outsideRth is not False
                        or order.parentId != 0 or order.transmit is not True or request.take_profit_price is not None
                        or not (limit.is_finite() and stop.is_finite() and 0 < stop < limit)
                        or Decimal(str(order.lmtPrice)) != limit):
                    raise ValueError("Unsupported one-share Live entry descriptor")
            facts = (self.run_mode.value, scope[0], scope[2].isoformat(), identity, order_id,
                     self._prospective_decisions_by_order_id[request.client_order_id],
                     json.dumps(asdict(request), sort_keys=True, allow_nan=False), descriptors)
        except (AttributeError, InvalidOperation, RuntimeError, TypeError, ValueError) as exc:
            raise RuntimeError("NATIVE_ENTRY_DISPATCH_DESCRIPTOR_UNVERIFIED") from exc
        return hashlib.sha256(repr(facts).encode("utf-8")).hexdigest()

    def _commit_native_entry_dispatch(self, request, client, order_id, contract, order, prepared) -> dict:
        # The existing native final admission invokes this under the client
        # lock. A durable request record conveys no broker or fill authority.
        current = self._native_entry_dispatch_fingerprint
        if type(prepared) is not str or current(request, client, order_id, contract, order) != prepared:
            raise RuntimeError("NATIVE_ENTRY_DISPATCH_PREPARATION_CHANGED")
        retained = self._retain_native_request(request, security_id=contract.conId,
            allocated_native_order_id=order_id, dispatch_fingerprint=prepared)
        try:
            if current(request, client, order_id, contract, order) != prepared:
                raise RuntimeError("NATIVE_ENTRY_DISPATCH_PREPARATION_CHANGED")
        except RuntimeError:
            self._quarantine_native_update(retained)
            raise
        return retained

    def _retain_native_request(self, request, *, security_id=None,
                               allocated_native_order_id=None, dispatch_fingerprint=None) -> dict:
        self._load_native_orders()
        scope = self._native_scope
        client = self._native_callback_client()
        if scope is None or scope[1] is not client:
            raise RuntimeError("NATIVE_ORDER_ACCOUNT_SCOPE_UNAVAILABLE")
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        if not 0 <= (datetime.now(timezone.utc) - scope[2]).total_seconds() <= get_ibkr_snapshot_max_age_seconds():
            raise RuntimeError("NATIVE_ORDER_SCOPE_STALE")
        decision = self._prospective_decisions_by_order_id.get(request.client_order_id)
        if (not decision or request.client_order_id in self._native_orders or request.quantity <= 0
                or request.relationship_context or request.direction.upper() not in {"LONG", "BUY"}):
            raise RuntimeError("NATIVE_ORDER_BINDING_INVALID")
        native_entry = self.paper_entry_capital_required
        allocated = None
        if native_entry or allocated_native_order_id is not None:
            if not _valid_native_order_allocation(allocated_native_order_id):
                raise RuntimeError("NATIVE_ORDER_ALLOCATION_INVALID")
            allocated = str(allocated_native_order_id)
            if any(allocated in (owner.get("allocated_native_order_id"), str(owner.get("broker_order_id")))
                   for owner in self._selected_order_records().values()):
                raise RuntimeError("NATIVE_ORDER_ALLOCATION_CONFLICT")
        order = {"request": asdict(request), "decision_id": decision, "account": scope[0],
            "mode": self.run_mode.value, "symbol": request.symbol.upper(), "side": request.direction.upper(), "requested": request.quantity, "filled": 0, "notional": 0.,
            "terminal": False, "status": "DISPATCH_UNCERTAIN", "broker_order_id": None,
            "native_client_id": getattr(client, "client_id", None),
            "native_connection_epoch": getattr(client, "_position_connection_epoch", None)}
        if type(security_id) is int and security_id > 0:
            order["security_id"] = security_id
        if allocated is not None:
            # Preserve the exact attempted identity across an interrupted send.
            # Only the response/callback path binds the broker order separately.
            order["allocated_native_order_id"] = allocated
        if dispatch_fingerprint is not None:
            order["native_dispatch_fingerprint"] = dispatch_fingerprint
        if native_entry or dispatch_fingerprint is not None:
            order["native_account_scope_generation"] = self._native_position_scope_identity[2]
        self._native_orders[request.client_order_id] = order
        self._save_native_orders()  # Before dispatch; lost ack never implies absence.
        return order

    def _relationship_unit_plan_scope(self, plan):
        original = plan.orders.get(plan.initial_order_id, {})
        return bool(original.get("unit_initial_protection_profile")
            or original.get("request", {}).get("selected_stop_units")
            or getattr(self, "_relationship_units_owned_here", set()).intersection(plan.orders))

    def _selected_order_records(self):
        """Ephemeral view of original records; each order has ONE durable owner."""
        records = dict(self._native_orders)
        manager = getattr(self, "relationship_manager", None)
        for plan in getattr(manager, "_relationship_plans", {}).values():
            initial = plan.orders.get(plan.initial_order_id, {})
            if not self._relationship_unit_plan_scope(plan):
                continue
            from src.strategies.ross_momentum.strategy_policy import RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
            if initial.get("unit_initial_protection_profile") != RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE:
                raise RuntimeError("RELATIONSHIP_UNIT_PROFILE_UNSUPPORTED")
            if plan.initial_order_id not in getattr(self, "_relationship_units_owned_here", set()):
                raise RuntimeError("RELATIONSHIP_UNIT_RESTART_RECONCILIATION_REQUIRED")
            if records.keys() & plan.orders.keys():
                raise RuntimeError("SELECTED_ORDER_MULTIPLE_OWNERS")
            records.update(plan.orders)
        return records

    def _selected_order_plan(self, order_id):
        manager = getattr(self, "relationship_manager", None)
        matches = [p for p in getattr(manager, "_relationship_plans", {}).values()
            if order_id in p.orders and self._relationship_unit_plan_scope(p)]
        if len(matches) > 1 or (matches and order_id in self._native_orders):
            raise RuntimeError("SELECTED_ORDER_MULTIPLE_OWNERS")
        return matches[0] if matches else None

    def _save_selected_orders(self, order_id):
        plan = self._selected_order_plan(order_id)
        if plan is None:
            return self._save_native_orders()
        try:
            self.relationship_manager._save_relationship_state()
        except BaseException:
            self._native_quarantined = self._failsafe_block_new_entries = True
            raise

    def _save_all_selected_orders(self):
        self._save_native_orders()
        manager = getattr(self, "relationship_manager", None)
        if any(self._relationship_unit_plan_scope(p)
                for p in getattr(manager, "_relationship_plans", {}).values()):
            try:
                manager._save_relationship_state()
            except BaseException:
                self._native_quarantined = self._failsafe_block_new_entries = True
                raise

    def _selected_committed_order(self, order_id):
        plan = self._selected_order_plan(order_id)
        if plan is None:
            return (self._native_state or {}).get("orders", {}).get(order_id, {})
        manager = self.relationship_manager
        state = manager._persistence.fetch_management_state(manager._state_namespace) or {}
        return state.get("plans", {}).get(plan.relationship_id, {}).get("orders", {}).get(order_id, {})

    def _relationship_unit_request_scope_available(self, request):
        from src.strategies.ross_momentum.strategy_policy import selected_relationship_unit_stop_profile
        from src.config.config_resolver import get_ross_synthetic_relationship_base_size
        base_size = get_ross_synthetic_relationship_base_size()
        if (not selected_relationship_unit_stop_profile(asdict(request))
                or base_size <= 1
                or type(request.quantity) is not int or not 1 <= request.quantity <= base_size):
            return False
        scope = getattr(self, "_native_scope", None)
        try:
            client = self._native_callback_client()
        except Exception:
            return False
        if (type(scope) is not tuple or len(scope) != 3 or scope[1] is not client
                or client is None or type(getattr(client, "_position_connection_epoch", None)) is not int
                or type(getattr(client, "client_id", None)) is not int):
            return False
        try:
            connected = client.isConnected()
            age_seconds = (datetime.now(timezone.utc) - scope[2]).total_seconds()
        except Exception:
            return False
        return connected is True and 0 <= age_seconds <= get_ibkr_snapshot_max_age_seconds()

    def _retain_relationship_unit_request(self, request, plan):
        scope = self._native_scope
        client = self._native_callback_client()
        from src.strategies.ross_momentum.strategy_policy import RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
        if (not self._relationship_unit_request_scope_available(request)
                or plan.initial_order_id != request.client_order_id):
            raise RuntimeError("RELATIONSHIP_UNIT_INITIAL_SCOPE_UNAVAILABLE")
        original = plan.orders[request.client_order_id]
        if original.get("filled") or original.get("terminal") or original.get("owner_effect_version") != 1:
            raise RuntimeError("RELATIONSHIP_UNIT_INITIAL_BINDING_INVALID")
        original.update(account=scope[0], mode=self.run_mode.value, symbol=request.symbol.upper(),
            side=request.direction.upper(), status="DISPATCH_UNCERTAIN",
            unit_initial_protection_profile=RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
            unit_connection_epoch=client._position_connection_epoch, unit_client_id=client.client_id)
        owned = getattr(self, "_relationship_units_owned_here", set())
        owned.add(request.client_order_id)
        self._relationship_units_owned_here = owned
        self._save_selected_orders(request.client_order_id)

    def _execution_log(self, stage: str, **payload: object) -> None:
        fields = []
        for key, value in payload.items():
            if value is None:
                continue
            fields.append(f"{key}={value}")
        suffix = f" {' '.join(fields)}" if fields else ""
        print(f"[EXECUTION][{stage}]{suffix}")

    def _resolve_provider(
        self, provider: Optional[ExecutionProvider]
    ) -> Optional[ExecutionProvider]:
        if not self.execution_enabled:
            return None
        if self.run_mode == RunMode.PAPER:
            if isinstance(provider, IbkrExecutionProvider):
                print("[EXECUTION][PAPER] IBKR paper submission provider active")
                return provider
            if provider is not None and not isinstance(provider, PaperExecutionProvider):
                print("[EXECUTION][PAPER] Unsupported provider type; falling back to PaperExecutionProvider")
            return provider if isinstance(provider, PaperExecutionProvider) else PaperExecutionProvider(
                price_feed=self.price_feed,
                trade_registry=self.trade_registry,
                event_collector=self.event_collector,
                run_mode=self.run_mode,
            )
        if provider is None:
            raise RuntimeError(
                "Execution provider missing in live execution mode. "
                "Verify TWS/Gateway connectivity, unified runtime authority allows orders, "
                "IBKR_ORDER_SUBMISSION_ENABLED=true, IBKR_READONLY_ENABLED=false, and IBKR_LIVE_PORT=7496."
            )
        return provider

    def _recover_startup_state(self) -> None:
        # Persisted native dispatch is inspection-only after process loss. Read
        # it BEFORE generic recovery can adopt protection or rebuild financial
        # projections from external flat/incomplete facts. A real Core owns a
        # storage engine; storage/read/JSON errors must not become empty state.
        store = self._storage_engine
        live_sqlite_journal = (
            self.run_mode == RunMode.LIVE
            and isinstance(self._provider, IbkrExecutionProvider)
            and getattr(store, "enabled", False)
            and getattr(store, "backend", None) == "sqlite"
        )
        if ((self.run_mode == RunMode.PAPER or live_sqlite_journal) and self._provider is not None
                and self._provider.is_live() and store is not None):
            try:
                self._load_native_orders()
            except RuntimeError as exc:
                if (str(exc) != "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
                        or not self._native_quarantined or self.startup_recovery_complete()):
                    raise
                return  # Final native recovery waits for TradeManagementEngine ownership.
        release = getattr(self, "_paper_release", None)

        def check_clean_start():
            if not self.paper_entry_capital_required:
                raise RuntimeError("PAPER_RELEASE_NATIVE_PAPER_REQUIRED")
            try:
                self.broker.ensure_connection()
            except Exception:
                raise RuntimeError("PAPER_RELEASE_NATIVE_CONNECTION_UNAVAILABLE") from None
            client = self._native_callback_client()
            positions = release.check_start(client, self, datetime.now(timezone.utc),
                                            require_recovery=False)
            self.bind_native_order_scope(
                account=positions.account, client=client, as_of=positions.completed_at,
                scope_identity=positions.scope_identity)
            evidence = self.collect_paper_entry_capital()
            rejection = self.paper_entry_capital_rejection(evidence)
            if rejection:
                raise RuntimeError(rejection)

        authority = StartupRecoveryAuthority(
            run_mode=self.run_mode.value,
            provider=self._provider,
            post_fill_lifecycle=self.post_fill_lifecycle,
            trade_registry=self.trade_registry,
            trade_lifecycle_engine=self._trade_lifecycle_engine,
            clean_start_check=check_clean_start if release is not None else None,
        )
        result = authority.run()
        self.startup_recovery_state = result.state
        self.startup_recovery_result = result
        self._failsafe_block_new_entries = result.state != RecoveryState.RECOVERY_COMPLETE
        if hasattr(self.post_fill_lifecycle, "set_startup_recovery_complete"):
            self.post_fill_lifecycle.set_startup_recovery_complete(
                result.state == RecoveryState.RECOVERY_COMPLETE
            )
        provider_name = self._provider.name() if self._provider is not None else "NONE"
        print(
            "[RECOVERY][STARTUP] "
            f"provider={provider_name} state={result.state.value} "
            f"open_positions={result.positions_count} open_orders={result.orders_count}"
        )

    def _paper_native_restart_financial_snapshot(self) -> dict:
        capital_names = (
            "_reservations", "_used_exposure_by_symbol", "_used_exposure_by_strategy",
            "_recovered_trade_ids", "recovery_failed", "recovery_failure_reason",
        )
        allocation_names = (
            "_reservations", "_used_exposure_by_strategy",
            "_open_positions_by_strategy", "_daily_trade_count_by_strategy",
        )
        return {
            "capital": {
                name: deepcopy(getattr(self.capital_authority, name))
                for name in capital_names
            },
            "allocation": {
                name: deepcopy(getattr(self.strategy_allocation_authority, name))
                for name in allocation_names
            },
            "daily_state": deepcopy(self.daily_risk_governor.state),
            "daily_decision": deepcopy(self.daily_risk_governor.last_decision),
        }

    def _restore_paper_native_restart_financial_snapshot(self, snapshot: dict | None) -> None:
        if snapshot is None:
            return
        for name, value in snapshot["capital"].items():
            setattr(self.capital_authority, name, value)
        for name, value in snapshot["allocation"].items():
            setattr(self.strategy_allocation_authority, name, value)
        self.daily_risk_governor.state = snapshot["daily_state"]
        self.daily_risk_governor.last_decision = snapshot["daily_decision"]

    def _rollback_paper_native_restart(
            self, trade_management_engine, root_id: str | None, financial_snapshot: dict | None,
            seen_exec_ids_snapshot: set[str] | None = None) -> None:
        """Remove only transient restart bindings; durable lifecycle facts remain."""
        self._native_quarantined = True
        self._failsafe_block_new_entries = True
        self._native_orders = {}
        if root_id:
            self.position_records.pop(root_id, None)
        self._native_scope = None
        self._native_position_scope_identity = None
        self._relationship_open_orders = []
        self._relationship_orders_asof = None
        getattr(trade_management_engine, "_positions", {}).clear()
        getattr(trade_management_engine, "_pending_exit", {}).clear()
        getattr(trade_management_engine, "_relationship_plans", {}).clear()
        getattr(trade_management_engine, "_parents", {}).clear()
        seen_exec_ids = getattr(trade_management_engine, "_seen_exec_ids", set())
        seen_exec_ids.clear()
        seen_exec_ids.update(seen_exec_ids_snapshot or ())
        getattr(self.trade_registry, "_active_trades", []).clear()
        getattr(self.post_fill_lifecycle, "_trades", {}).clear()
        getattr(self.post_fill_lifecycle, "_active_trade_ids", set()).clear()
        getattr(self.post_fill_lifecycle, "_active_position_qty_by_symbol", {}).clear()
        getattr(self.post_fill_lifecycle, "_pending_exit_requests", {}).clear()
        self.post_fill_lifecycle.set_startup_recovery_complete(False)
        self._restore_paper_native_restart_financial_snapshot(financial_snapshot)

    def finalize_native_startup_recovery(self, trade_management_engine) -> bool:
        """Complete one exact PAPER restart while quarantine remains latched."""
        if self.startup_recovery_block_reason() != "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED":
            return False
        if (self.run_mode != RunMode.PAPER
                or getattr(self, "relationship_manager", None) is not trade_management_engine):
            return False
        root_id = None
        financial_snapshot = None
        seen_exec_ids_snapshot = set(getattr(trade_management_engine, "_seen_exec_ids", set()))
        try:
            if (not self._native_quarantined or self._native_orders or self.position_records
                    or self.trade_registry.snapshot()
                    or trade_management_engine.snapshot_positions()
                    or getattr(trade_management_engine, "_pending_exit", {})
                    or getattr(trade_management_engine, "_relationship_plans", {})
                    or getattr(trade_management_engine, "_parents", {})
                    or seen_exec_ids_snapshot
                    or getattr(self.post_fill_lifecycle, "_trades", {})
                    or getattr(self.post_fill_lifecycle, "_active_trade_ids", set())
                    or getattr(self.post_fill_lifecycle, "_active_position_qty_by_symbol", {})
                    or getattr(self.post_fill_lifecycle, "_pending_exit_requests", {})):
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            broker = self.broker
            if broker is None or not callable(getattr(broker, "ensure_connection", None)):
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            broker.ensure_connection()
            recovery = self._paper_native_restart_snapshot()
            financial_snapshot = self._paper_native_restart_financial_snapshot()
            root_id = recovery["root_id"]
            root = recovery["root"]
            request = root["request"]
            hints = {
                root["symbol"]: {
                    "trader_type": request["trader_type"],
                    "strategy_name": request["strategy_name"],
                    "stop_loss_price": request["stop_loss_price"],
                    "take_profit_price": request.get("take_profit_price"),
                }
            }
            authority = StartupRecoveryAuthority(
                run_mode=self.run_mode.value,
                provider=self._provider,
                post_fill_lifecycle=self.post_fill_lifecycle,
                trade_registry=self.trade_registry,
                trade_lifecycle_engine=self._trade_lifecycle_engine,
                broker_positions_snapshot=recovery["positions"],
                broker_orders_snapshot=recovery["orders"],
                allow_protection_repair=False,
                position_hints=hints,
            )
            result = authority.run()
            if result.state != RecoveryState.RECOVERY_COMPLETE:
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            current = self._paper_native_restart_snapshot()
            if current["fingerprint"] != recovery["fingerprint"]:
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            canonical, = self._trade_lifecycle_engine.get_open_lifecycle_trades()
            bound = trade_management_engine.bind_recovered_native_position(
                symbol=root["symbol"],
                quantity=canonical.quantity_open,
                entry_price=canonical.entry_avg_price,
                entry_timestamp=canonical.opened_at,
                strategy_name=request["strategy_name"],
                setup_family=request["setup_family_id"],
                stop_loss_price=request["stop_loss_price"],
                take_profit_price=request.get("take_profit_price"),
                target_model=request.get("target_model"),
                reference_order_id=root_id,
                execution_ids=tuple(canonical.source_execution_ids),
            )
            if bound.reference_order_id != root_id:
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            self._restore_paper_native_restart(current)
            recovered_trade = self.trade_registry.get_trade(
                root["symbol"], request["trader_type"])
            if (recovered_trade is None or recovered_trade.quantity != 1
                    or recovered_trade.strategy_name != request["strategy_name"]):
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            self.startup_recovery_state = result.state
            self.startup_recovery_result = result
            self.post_fill_lifecycle.set_startup_recovery_complete(True)
            self._recover_capital_state()
            if not self.startup_recovery_complete():
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            self.daily_risk_governor.recover(
                run_mode=self.run_mode.value,
                recovery_complete=True,
                event_collector=self.event_collector,
                storage_engine=self._storage_engine,
                trade_lifecycle_engine=self._trade_lifecycle_engine,
                provider=self._provider,
            )
            if (not self.startup_recovery_complete()
                    or self._native_feedback_blocks_new_entries()
                    or set(self._native_orders) != {recovery["root_id"], recovery["child_id"]}
                    or len(trade_management_engine.snapshot_positions()) != 1):
                raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            self._trade_lifecycle_engine.bind_recovered_paper_abcd_entry(
                root_id, current["root"], current["child"])
            self._native_quarantined = False
            self._failsafe_block_new_entries = False
            return True
        except Exception:
            self._rollback_paper_native_restart(
                trade_management_engine, root_id, financial_snapshot, seen_exec_ids_snapshot)
            self._mark_capital_recovery_failed("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
            return False

    def startup_recovery_complete(self) -> bool:
        return self.startup_recovery_state == RecoveryState.RECOVERY_COMPLETE

    def startup_recovery_block_reason(self) -> str:
        if self.startup_recovery_result is not None and self.startup_recovery_result.reason:
            return str(self.startup_recovery_result.reason)
        return self.startup_recovery_state.value

    def _recover_capital_state(self) -> None:
        if not self.startup_recovery_complete():
            return
        if getattr(self.capital_authority, 'capital_scope', None) is not None:
            # Enrolled capital is restored by read-only authoritative load.
            # Never use this legacy rebuild route for any related effect owner.
            self.capital_authority._capital_projection()
            if self.capital_authority.recovery_failed:
                self._mark_capital_recovery_failed(self.capital_authority.recovery_failure_reason)
            return
        lifecycle_trades: list[object] = []
        if self._trade_lifecycle_engine is not None:
            getter = getattr(self._trade_lifecycle_engine, "get_open_lifecycle_trades", None)
            if callable(getter):
                lifecycle_trades = list(getter() or [])
        if not lifecycle_trades:
            lifecycle_trades = list(getattr(self.post_fill_lifecycle, "_trades", {}).values())
        self.strategy_allocation_authority.recover_from_lifecycle(lifecycle_trades)
        self.capital_authority.recover_from_lifecycle(lifecycle_trades)

        broker_orders: list[object] = []
        if self._provider is not None:
            try:
                broker_orders = list(self._provider.get_open_orders() or [])
                self._relationship_open_orders = broker_orders
                self._relationship_orders_asof = datetime.now(timezone.utc)
            except Exception as exc:
                if self.run_mode == RunMode.LIVE:
                    self._mark_capital_recovery_failed(f"CAPITAL_OPEN_ORDER_RECOVERY_FAILED:{exc}")
                return
        self.capital_authority.recover_from_open_orders(broker_orders)
        if self.run_mode == RunMode.LIVE and getattr(self.capital_authority, "recovery_failed", False):
            reason = getattr(self.capital_authority, "recovery_failure_reason", "CAPITAL_RECOVERY_FAILED")
            self._mark_capital_recovery_failed(str(reason))

    def _mark_capital_recovery_failed(self, reason: str) -> None:
        self.startup_recovery_state = RecoveryState.RECOVERY_FAILED
        self.startup_recovery_result = StartupRecoveryResult(
            state=RecoveryState.RECOVERY_FAILED,
            reason=reason,
        )
        self._failsafe_block_new_entries = True
        if hasattr(self.post_fill_lifecycle, "set_startup_recovery_complete"):
            self.post_fill_lifecycle.set_startup_recovery_complete(False)
        print(f"[CAPITAL][RECOVER] status=FAILED reason={reason}")

    def _strategy_allocation_admission_check(self, risk_decision: RiskDecision) -> Optional[ExecutionResult]:
        direction = str(getattr(risk_decision, "direction", "") or "").upper()
        if direction not in {"BUY", "LONG", "SHORT"}:
            return None
        account = self._capital_account_snapshot(risk_decision)
        if self.paper_entry_capital_required and not account["broker_truth_available"]:
            return self._blocked_execution_from_risk_decision(risk_decision, rationale="PAPER_CAPITAL_INVALIDATED")
        context = self._strategy_allocation_context(risk_decision)
        requested_quantity = self._effective_quantity_from_risk_decision(risk_decision)
        decision = self.strategy_allocation_authority.evaluate_entry(
            run_mode=self.run_mode.value,
            strategy_id=getattr(risk_decision, "strategy_name", None) or "UNKNOWN",
            symbol=risk_decision.symbol,
            side=direction,
            requested_quantity=requested_quantity,
            reference_price=self._entry_reservation_price(risk_decision),
            available_capital=account.get("available_capital"),
            account_equity=account.get("account_equity"),
            current_strategy_exposure=context["current_strategy_exposure"],
            current_strategy_open_positions=context["current_strategy_open_positions"],
            current_symbol_position_exists=bool(context["current_symbol_position_exists"]),
            strategy_daily_trade_count=context["strategy_daily_trade_count"],
            recovery_complete=self.startup_recovery_complete(),
            broker_truth_available=bool(account["broker_truth_available"]),
            intent_id=getattr(risk_decision, "intent_id", None),
            reserve=True,
            audit_payload={
                "risk_decision_id": getattr(risk_decision, "decision_id", None),
                "intent_id": getattr(risk_decision, "intent_id", None),
                "trader_type": getattr(risk_decision, "trader_type", None),
            },
        )
        risk_decision.strategy_allocation_decision = decision
        risk_decision.strategy_allocation_decision_id = decision.decision_id
        if not decision.executable:
            print(
                "[STRATEGY_ALLOC][BLOCKED] "
                f"strategy_id={decision.strategy_id} symbol={risk_decision.symbol} "
                f"status={decision.status.value} reason={decision.reason}"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"STRATEGY_ALLOC_{decision.status.value}:{decision.reason}",
            )
        if decision.approved_quantity < int(getattr(risk_decision, "max_position_size", 0) or 0):
            risk_decision.max_position_size = decision.approved_quantity
        return None

    def _strategy_allocation_context(self, risk_decision: RiskDecision) -> dict[str, float | int | bool]:
        strategy_id = str(getattr(risk_decision, "strategy_name", "") or "UNKNOWN").upper()
        symbol = str(getattr(risk_decision, "symbol", "") or "").upper()
        strategy_exposure = 0.0
        strategy_open_positions = 0
        current_symbol_position_exists = False
        injected_lifecycle_trades, post_fill_lifecycle_trades = self._strategy_allocation_lifecycle_sources()
        lifecycle_trades = injected_lifecycle_trades or post_fill_lifecycle_trades
        if lifecycle_trades:
            for trade in lifecycle_trades:
                trade_strategy = self._lifecycle_trade_strategy_id(trade)
                if trade_strategy != strategy_id:
                    continue
                qty = self._lifecycle_trade_open_quantity(trade)
                price = self._lifecycle_trade_entry_price(trade)
                if qty <= 0:
                    continue
                strategy_open_positions += 1
                strategy_exposure += float(qty) * price
                if str(getattr(trade, "symbol", "") or "").upper() == symbol:
                    current_symbol_position_exists = True
            if not current_symbol_position_exists:
                current_symbol_position_exists = self._lifecycle_sources_have_symbol_position(
                    strategy_id,
                    symbol,
                    injected_lifecycle_trades + post_fill_lifecycle_trades,
                )
        else:
            for trade in self.trade_registry.snapshot():
                trade_strategy = str(getattr(trade, "strategy_name", "") or "UNKNOWN").upper()
                if trade_strategy != strategy_id:
                    continue
                qty = int(getattr(trade, "quantity", 0) or 0)
                price = float(getattr(trade, "entry_price", 0.0) or 0.0)
                if qty <= 0:
                    continue
                strategy_open_positions += 1
                strategy_exposure += float(qty) * price
                if str(getattr(trade, "symbol", "") or "").upper() == symbol:
                    current_symbol_position_exists = True
        return {
            "current_strategy_exposure": strategy_exposure,
            "current_strategy_open_positions": strategy_open_positions,
            "current_symbol_position_exists": current_symbol_position_exists,
            "strategy_daily_trade_count": 0,
        }

    def _strategy_allocation_lifecycle_sources(self) -> tuple[list[object], list[object]]:
        injected_trades: list[object] = []
        if self._trade_lifecycle_engine is not None:
            getter = getattr(self._trade_lifecycle_engine, "get_open_lifecycle_trades", None)
            if callable(getter):
                injected_trades = list(getter() or [])

        return injected_trades, self._post_fill_lifecycle_open_trades()

    def _lifecycle_sources_have_symbol_position(
        self,
        strategy_id: str,
        symbol: str,
        lifecycle_trades: list[object],
    ) -> bool:
        for trade in lifecycle_trades:
            if self._lifecycle_trade_strategy_id(trade) != strategy_id:
                continue
            if self._lifecycle_trade_open_quantity(trade) <= 0:
                continue
            if str(getattr(trade, "symbol", "") or "").upper() == symbol:
                return True
        return False

    def _post_fill_lifecycle_open_trades(self) -> list[object]:
        trades = list(getattr(self.post_fill_lifecycle, "_trades", {}).values())
        return [trade for trade in trades if self._is_open_lifecycle_trade(trade)]

    @staticmethod
    def _lifecycle_trade_strategy_id(trade: object) -> str:
        return str(
            getattr(trade, "strategy_name", None)
            or getattr(trade, "strategy_id", None)
            or "UNKNOWN"
        ).upper()

    @staticmethod
    def _lifecycle_trade_open_quantity(trade: object) -> int:
        quantity_open = getattr(trade, "quantity_open", None)
        if quantity_open is not None:
            return int(quantity_open or 0)
        filled_qty = int(getattr(trade, "filled_qty", 0) or 0)
        exited_qty = int(getattr(trade, "exited_qty", 0) or 0)
        return max(0, filled_qty - exited_qty)

    @staticmethod
    def _lifecycle_trade_entry_price(trade: object) -> float:
        return float(
            getattr(trade, "entry_avg_price", None)
            or getattr(trade, "avg_fill_price", None)
            or getattr(trade, "entry_price", 0.0)
            or 0.0
        )

    @classmethod
    def _is_open_lifecycle_trade(cls, trade: object) -> bool:
        state = getattr(trade, "state", None)
        state_value = str(getattr(state, "value", state) or "").upper()
        if state_value in {"EXITED", "LIFECYCLE_FAILURE", "CLOSED"}:
            return False
        return cls._lifecycle_trade_open_quantity(trade) > 0

    def _capital_admission_check(self, risk_decision: RiskDecision) -> Optional[ExecutionResult]:
        direction = str(getattr(risk_decision, "direction", "") or "").upper()
        if direction not in {"BUY", "LONG", "SHORT"}:
            return None
        account = self._capital_account_snapshot(risk_decision)
        if self.paper_entry_capital_required and not account["broker_truth_available"]:
            return self._blocked_execution_from_risk_decision(risk_decision, rationale="PAPER_CAPITAL_INVALIDATED")
        context = self._capital_portfolio_context(risk_decision.symbol)
        requested_quantity = self._effective_quantity_from_risk_decision(risk_decision)
        decision = self.capital_authority.evaluate_entry(
            run_mode=self.run_mode.value,
            strategy_id=getattr(risk_decision, "strategy_name", None) or "UNKNOWN",
            symbol=risk_decision.symbol,
            side=direction,
            requested_quantity=requested_quantity,
            reference_price=self._entry_reservation_price(risk_decision),
            account_equity=account.get("account_equity"),
            available_capital=account.get("available_capital"),
            buying_power=account.get("buying_power"),
            current_total_exposure=context["current_total_exposure"],
            current_symbol_exposure=context["current_symbol_exposure"],
            current_open_positions=context["current_open_positions"],
            current_symbol_position_exists=bool(context["current_symbol_position_exists"]),
            max_open_positions=self._evaluated_limit(risk_decision, "max_open_positions"),
            max_position_notional=self._evaluated_limit(risk_decision, "max_position_notional"),
            max_total_exposure=self._evaluated_limit(risk_decision, "max_total_exposure"),
            max_symbol_exposure=self._evaluated_limit(risk_decision, "max_symbol_exposure"),
            recovery_complete=self.startup_recovery_complete(),
            risk_approved=bool(getattr(risk_decision, "allowed", False)),
            broker_truth_available=account["broker_truth_available"],
            intent_id=getattr(risk_decision, "intent_id", None),
            reserve=True,
            audit_payload={
                "risk_decision_id": getattr(risk_decision, "decision_id", None),
                "intent_id": getattr(risk_decision, "intent_id", None),
                "trader_type": getattr(risk_decision, "trader_type", None),
            },
        )
        risk_decision.capital_decision = decision
        risk_decision.capital_decision_id = decision.decision_id
        if not decision.executable:
            print(
                "[CAPITAL][BLOCKED] "
                f"symbol={risk_decision.symbol} status={decision.status.value} reason={decision.reason}"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"CAPITAL_{decision.status.value}:{decision.reason}",
            )
        if decision.approved_quantity < int(getattr(risk_decision, "max_position_size", 0) or 0):
            strategy_decision_id = getattr(risk_decision, "strategy_allocation_decision_id", None)
            if strategy_decision_id:
                self.strategy_allocation_authority.resize_reservation(
                    decision_id=strategy_decision_id,
                    quantity=decision.approved_quantity,
                    notional=decision.approved_notional,
                    reason="P7_CAPITAL_REDUCED",
                )
            risk_decision.max_position_size = decision.approved_quantity
        return None

    def _capital_portfolio_context(self, symbol: str) -> dict[str, float | int]:
        total_exposure = 0.0
        symbol_exposure = 0.0
        symbol_position_exists = False
        open_positions = self.trade_registry.count_active()
        lifecycle_trades: list[object] = []
        if self._trade_lifecycle_engine is not None:
            getter = getattr(self._trade_lifecycle_engine, "get_open_lifecycle_trades", None)
            if callable(getter):
                lifecycle_trades = list(getter() or [])
        if lifecycle_trades:
            open_positions = len(lifecycle_trades)
            for trade in lifecycle_trades:
                qty = int(getattr(trade, "quantity_open", 0) or 0)
                price = float(getattr(trade, "entry_avg_price", 0.0) or 0.0)
                notional = float(qty) * price
                total_exposure += notional
                if str(getattr(trade, "symbol", "") or "").upper() == str(symbol or "").upper():
                    symbol_position_exists = symbol_position_exists or qty > 0
                    symbol_exposure += notional
        else:
            for trade in self.trade_registry.snapshot():
                qty = int(getattr(trade, "quantity", 0) or 0)
                price = float(getattr(trade, "entry_price", 0.0) or 0.0)
                notional = float(qty) * price
                total_exposure += notional
                if str(getattr(trade, "symbol", "") or "").upper() == str(symbol or "").upper():
                    symbol_position_exists = symbol_position_exists or qty > 0
                    symbol_exposure += notional
        return {
            "current_total_exposure": total_exposure,
            "current_symbol_exposure": symbol_exposure,
            "current_open_positions": open_positions,
            "current_symbol_position_exists": symbol_position_exists,
        }

    @staticmethod
    def _entry_reservation_price(risk_decision: RiskDecision) -> float:
        spend = getattr(risk_decision, "paper_entry_spend", None)
        if spend is None:
            return float(getattr(risk_decision, "entry_price", 0.0) or 0.0)
        price = float(spend)
        return math.nextafter(price, math.inf) if Decimal(str(price)) < spend else price

    def _capital_account_snapshot(self, risk_decision: RiskDecision) -> dict[str, float | bool | None]:
        if self.paper_entry_capital_required:
            reason, values = self._paper_entry_capital(
                getattr(risk_decision, "paper_entry_capital", None), now=datetime.now(timezone.utc),
            )
            if reason:
                return {"broker_truth_available": False}
            return {**values, "broker_truth_available": True,
                    "available_capital": max(0.0, min(values.values()))}
        evaluated = getattr(risk_decision, "evaluated_limits", {}) or {}
        equity = self._float_or_none(
            evaluated.get("account_equity")
            or evaluated.get("equity")
            or evaluated.get("net_liquidation")
        )
        available = self._float_or_none(
            evaluated.get("available_capital")
            or evaluated.get("available_funds")
            or evaluated.get("AvailableFunds")
        )
        buying_power = self._float_or_none(evaluated.get("buying_power") or evaluated.get("BuyingPower"))
        truth_available = equity is not None and available is not None and buying_power is not None
        if truth_available:
            return {
                "account_equity": equity,
                "available_capital": available,
                "buying_power": buying_power,
                "broker_truth_available": True,
            }
        for source in (
            self._provider,
            getattr(self._provider, "broker", None) if self._provider is not None else None,
            getattr(getattr(self._provider, "broker", None), "client", None) if self._provider is not None else None,
        ):
            summary = self._read_account_summary(source)
            if not summary:
                continue
            equity = self._float_or_none(
                summary.get("NetLiquidation")
                or summary.get("net_liquidation")
                or summary.get("account_equity")
                or summary.get("equity")
            )
            available = self._float_or_none(
                summary.get("AvailableFunds")
                or summary.get("available_funds")
                or summary.get("available_capital")
            )
            buying_power = self._float_or_none(summary.get("BuyingPower") or summary.get("buying_power"))
            if equity is not None and available is not None and buying_power is not None:
                return {
                    "account_equity": equity,
                    "available_capital": available,
                    "buying_power": buying_power,
                    "broker_truth_available": True,
                }
        return {
            "account_equity": None,
            "available_capital": None,
            "buying_power": None,
            "broker_truth_available": False,
        }

    @staticmethod
    def _read_account_summary(source: object | None) -> dict:
        if source is None:
            return {}
        method = getattr(source, "get_account_summary", None)
        if callable(method):
            try:
                summary = method()
            except Exception:
                return {}
            return dict(summary or {}) if isinstance(summary, dict) else {}
        summary = getattr(source, "account_summary", None)
        return dict(summary or {}) if isinstance(summary, dict) else {}

    @staticmethod
    def _float_or_none(value: object) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _evaluated_limit(risk_decision: RiskDecision, name: str) -> float | int | None:
        evaluated = getattr(risk_decision, "evaluated_limits", {}) or {}
        value = evaluated.get(name)
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def refresh_relationship_order_snapshot(self) -> None:
        """Reuse fresh canonical orders, refreshing expired active-plan evidence."""
        manager = getattr(self, "relationship_manager", None)
        if manager is None or not manager._relationship_plans or self._provider is None:
            return
        plans = list(manager._relationship_plans.values())
        flat_terminal = (not manager.snapshot_positions()
            and not any(p.pending_stop_cancel or any(not o["terminal"] for o in p.orders.values()) for p in plans))
        if flat_terminal and all(p.reconciled for p in plans):
            return
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        now = datetime.now(timezone.utc)
        stamp = getattr(self, "_relationship_orders_asof", None)
        if (stamp and 0 <= (now - stamp).total_seconds() <= get_ibkr_snapshot_max_age_seconds()
                and not any(p.pending_stop_cancel or p.pending_stop_resize for p in plans)
                and not (flat_terminal and any(not p.reconciled for p in plans))):
            return
        self._relationship_orders_asof = None
        try:
            orders = list(self._provider.get_open_orders() or [])
        except Exception:
            return  # stale evidence cannot reconcile a restored plan
        self._relationship_open_orders = orders
        self._relationship_orders_asof = datetime.now(timezone.utc)
        self._bind_owned_reduction_identities(orders)
        def read(row, key):
            return row.get(key) if isinstance(row, dict) else getattr(row, key, None)
        active_ids = {str(read(o, "order_id")) for o in orders
                      if str(read(o, "status") or "").upper() not in {"CANCELLED", "CANCELED", "FILLED", "INACTIVE"}}
        cleaned = self._confirm_relationship_stop_resizes(orders)
        for plan in plans:
            if plan.pending_stop_cancel and plan.pending_stop_cancel not in active_ids:
                plan.pending_stop_cancel = None
                cleaned = True
        if cleaned:
            manager._save_relationship_state()
            self._run_protection_reconciliation(open_orders=orders, reason="relationship_stop_cleanup")

    def _bind_owned_reduction_identities(self, orders: list[object]) -> None:
        """Bind a late native identity only to one exact retained owned request."""
        from numbers import Number
        manager = self.relationship_manager
        def read(row, key):
            return row.get(key) if isinstance(row, dict) else getattr(row, key, None)
        for plan in manager._relationship_plans.values():
            for action_id, owned in plan.orders.items():
                request = owned.get("request")
                if owned["action"] != "REDUCE" or owned["terminal"] or owned.get("broker_order_id") or not request:
                    continue
                context = request.get("relationship_context") or {}
                if (request.get("client_order_id") != action_id or request.get("symbol") != plan.symbol
                        or request.get("direction") != "SELL" or request.get("quantity") != owned["requested"]
                        or context.get("relationship_id") != plan.relationship_id
                        or context.get("management_action_id") != action_id or context.get("action") != "REDUCE"):
                    continue
                candidates = [row for row in orders if (read(row, "metadata") or {}).get("order_ref") == action_id]
                if len(candidates) != 1:
                    continue
                matches = []
                for row in candidates:
                    metadata = read(row, "metadata") or {}
                    quantity = metadata.get("native_quantity")
                    con_id = metadata.get("con_id")
                    if (str(read(row, "symbol") or "").upper() != plan.symbol
                            or metadata.get("order_ref") != action_id
                            or str(metadata.get("side") or "").upper() != "SELL"
                            or str(read(row, "order_type") or "").upper() != str(request.get("order_type") or "").upper()
                            or type(con_id) is not int or plan.security_id != f"conId:{con_id}"
                            or isinstance(quantity, bool) or not isinstance(quantity, Number)
                            or not math.isfinite(quantity) or quantity != owned["requested"]
                            or str(read(row, "status") or "").upper() not in {"SUBMITTED", "PRESUBMITTED", "PENDINGSUBMIT", "PENDINGCANCEL"}
                            or not str(read(row, "order_id") or "").isdigit()
                            or int(read(row, "order_id")) <= 0):
                        continue
                    matches.append(str(read(row, "order_id")))
                if (len(matches) == 1
                        and sum(str(read(row, "order_id")) == matches[0] for row in orders) == 1
                        and not any(str(other_plan.protection_broker_order_id) == matches[0]
                            for other_plan in manager._relationship_plans.values())
                        and not any(other.get("broker_order_id") == matches[0]
                        for other_plan in manager._relationship_plans.values() for other in other_plan.orders.values())):
                    owned["broker_order_id"] = matches[0]
                    manager._save_relationship_state()
            manager.cancel_excess_milestone_orders(plan)

    def _confirmed_stop_quantity(self, *, symbol, life, orders: list[object], stop_filled=0) -> float | None:
        # Shared canonical snapshot rule for existing resize confirmation and
        # active relationship management; never query or infer an acknowledgement.
        if life is None or life.stop is None:
            return None
        if life.selected_stop_units:
            return self._confirm_selected_unit_stops(life, orders)
        def read(row, key):
            return row.get(key) if isinstance(row, dict) else getattr(row, key, None)
        matches = [o for o in orders if str(read(o, "order_id")) == str(life.stop.broker_order_id)
                   and str(read(o, "symbol") or "").upper() == symbol
                   and str(read(o, "status") or "").upper() in {"SUBMITTED", "PRESUBMITTED"}]
        if len(matches) != 1:
            return None
        metadata = read(matches[0], "metadata") or {}
        if any(isinstance(metadata.get(key), bool) for key in ("quantity", "stop_price")):
            return None
        quantity = self._float_or_none(metadata.get("quantity"))
        price = self._float_or_none(metadata.get("stop_price"))
        if (quantity is not None and math.isfinite(quantity) and quantity - stop_filled == life.filled_qty
                and str(metadata.get("side") or "").upper() == "SELL"
                and price is not None and math.isfinite(price) and price >= life.stop.trigger_price):
            return quantity
        return None

    def _confirmed_relationship_stop_quantity(self, plan, life, orders: list[object]) -> float | None:
        filled = plan.orders.get(f"{plan.relationship_id}:stop:{life.stop.broker_order_id}", {}).get("filled", 0) if life and life.stop else 0
        return self._confirmed_stop_quantity(symbol=plan.symbol, life=life, orders=orders, stop_filled=filled)

    def relationship_protection_confirmed(self, plan) -> bool:
        life = self.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
        return self._confirmed_relationship_stop_quantity(plan, life,
            getattr(self, "_relationship_open_orders", [])) is not None

    def _confirm_relationship_stop_resizes(self, orders: list[object]) -> bool:
        manager = getattr(self, "relationship_manager", None)
        if manager is None:
            return False
        changed = False
        for plan in manager._relationship_plans.values():
            if not plan.pending_stop_resize:
                continue
            life = self.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
            quantity = self._confirmed_relationship_stop_quantity(plan, life, orders)
            if quantity is not None:
                plan.pending_stop_resize = False
                if not life.selected_stop_units:
                    life.stop.quantity = int(quantity)
                changed = True
                manager._save_relationship_state()
        return changed

    def _run_protection_reconciliation(self, *, open_orders: list[object] | None = None, reason: str = "runtime") -> None:
        if self._provider is None:
            return
        try:
            broker_orders = list(open_orders) if open_orders is not None else list(self._provider.get_open_orders())
        except Exception as exc:
            print(f"[LIFECYCLE][RECONCILIATION][ERROR] stage=fetch_open_orders reason={exc}")
            return
        self._relationship_open_orders = broker_orders
        self._relationship_orders_asof = datetime.now(timezone.utc)
        summary = self.post_fill_lifecycle.reconcile_orders(broker_orders, repair=True)
        self._confirm_relationship_stop_resizes(broker_orders)
        manager = getattr(self, "relationship_manager", None)
        unresolved = any(p.pending_stop_resize or p.pending_stop_cancel or any(
            o.get("lifecycle_application_rejected") or o.get("cached_update_in_progress") or o.get("owner_effect_pending") for o in p.orders.values())
            for p in manager._relationship_plans.values()) if manager else False
        self._failsafe_block_new_entries = bool(summary.get("block_new_entries", False)) or unresolved or self._native_quarantined or any(o.get("cached_update_in_progress") or not o.get("broker_order_id") or o.get("quarantine") for o in self._native_orders.values())
        print(
            "[LIFECYCLE][RECONCILIATION][SUMMARY] "
            f"stage={reason} findings={len(summary.get('findings', []))} repaired={summary.get('repaired', 0)} "
            f"orphans={len(summary.get('orphan_orders', []))} block_new_entries={self._failsafe_block_new_entries}"
        )

    @staticmethod
    def _max_attempts(trader_type: str) -> int:
        normalized = (trader_type or "").upper()
        limits = get_config("EXECUTION_MAX_ATTEMPTS_BY_TRADER")
        if normalized in limits:
            return int(limits[normalized])
        return int(limits.get("DEFAULT", 1))

    @staticmethod
    def _client_order_id(
        symbol: str, trader_type: str, strategy_name: str, direction: str, created_tick: int
    ) -> str:
        key = f"{symbol}|{trader_type}|{strategy_name}|{direction}|{created_tick}"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    def process_pending_orders(self, tick: int) -> List[ExecutionResult]:
        due_orders = self.pending_book.due_orders(tick)
        results: List[ExecutionResult] = []
        if due_orders:
            print(f"[PENDING] Processing {len(due_orders)} pending orders for tick={tick}")
        for order in due_orders:
            self.pending_book.remove(order.client_order_id)
            results.append(self._route_order(order))
        return results

    def execute(self, intents: list[object]) -> list[ExecutionResult]:
        results: list[ExecutionResult] = []
        for intent in intents or []:
            normalized = self._risk_decision_from_intent(intent)
            if normalized is None:
                continue
            results.append(self.execute_trade(normalized))
        return results

    def _risk_decision_from_intent(self, intent: object) -> Optional[RiskDecision]:
        action = str(getattr(intent, "action", "") or "").upper()
        if action not in {"EXIT", "ADD"}:
            return None
        strategy = str(getattr(intent, "strategy_name", "") or "").upper()
        if action == "ADD" and "ROSS" in strategy:
            # Ross exposure must arrive as an actual RiskDecision, never a
            # management label converted into permission and a synthetic stop.
            print("[EXECUTION][BLOCK] reason=ROSS_ADD_REQUIRES_RISK_DECISION")
            return None
        symbol = str(getattr(intent, "symbol", "") or "").upper()
        quantity = int(getattr(intent, "quantity", 0) or 0)
        if not symbol or quantity <= 0:
            return None
        side = "SELL" if action == "EXIT" else "BUY"
        reason = str(getattr(intent, "reason", "") or "TRADE_MANAGEMENT")
        decision_id = f"mgmt-{action.lower()}-{symbol}-{uuid.uuid4().hex[:8]}"
        tick = self.current_tick if self.current_tick is not None else 0
        price = float(self.price_feed.price_for(symbol, tick))
        stop_loss_price = price - 0.01 if side == "BUY" else price + 0.01
        return RiskDecision(
            symbol=symbol,
            allowed=True,
            max_position_size=quantity,
            risk_level="LOW",
            rationale=f"TRADE_MANAGEMENT:{reason}",
            trader_type="MANUAL",
            strategy_name="TRADE_MANAGEMENT",
            direction=side,
            stop_loss_price=stop_loss_price,
            take_profit_price=None,
            reason_code=f"TRADE_MANAGEMENT_{action}",
            decision_id=decision_id,
            intent_id=f"{decision_id}:{datetime.now(timezone.utc).isoformat()}",
            relationship_context=({"relationship_id": intent.relationship_id,
                "management_action_id": intent.management_action_id, "action": "REDUCE"}
                if getattr(intent, "relationship_id", None) else None),
        )

    def execute_trade(self, risk_decision: Optional[RiskDecision]) -> ExecutionResult:
        coordinated = self._execute_relationship_one_share_milestone(risk_decision)
        if coordinated is not None:
            return coordinated
        result = self._execute_trade(risk_decision)
        context = getattr(risk_decision, "relationship_context", None) or {}
        manager = getattr(self, "relationship_manager", None)
        plan = manager._relationship_plans.get(context.get("relationship_id")) if manager else None
        action_id = context.get("management_action_id")
        order = plan.orders.get(action_id) if plan and action_id else None
        if order is not None and not order.get("request") and not order.get("broker_order_id") and not result.attempted:
            # Definitive pre-dispatch rejection is distinct from uncertain submit.
            result.relationship_context = {**context, "pre_dispatch_blocked": True}
            result.client_order_id = action_id
            manager.on_relationship_order_update(relationship_id=plan.relationship_id, order_id=action_id,
                cumulative_quantity=order["filled"], average_price=None, terminal=True, status="PRE_DISPATCH_BLOCKED")
        return result

    def _execute_relationship_one_share_milestone(
        self, risk_decision: Optional[RiskDecision]
    ) -> ExecutionResult | None:
        """Convert the exact retained total-one STP; never add a second SELL."""
        exact_milestone = (
            getattr(risk_decision, "rationale", None)
            == "TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R"
        )
        raw_context = getattr(risk_decision, "relationship_context", None)
        context = raw_context if isinstance(raw_context, dict) else None
        relationship_id = context.get("relationship_id") if context is not None else None
        action_id = context.get("management_action_id") if context is not None else None
        manager = getattr(self, "relationship_manager", None)
        plans = getattr(manager, "_relationship_plans", None)
        plan = plans.get(relationship_id) if (isinstance(plans, dict)
            and isinstance(relationship_id, str)) else None
        from src.strategies.ross_momentum.strategy_policy import (
            RELATIONSHIP_ONE_SHARE_EXIT_REASONS,
        )
        management_rationale = getattr(risk_decision, "rationale", None)
        management_reason = (management_rationale.removeprefix("TRADE_MANAGEMENT:")
            if isinstance(management_rationale, str)
            and management_rationale.startswith("TRADE_MANAGEMENT:") else None)
        valid_binding = (
            context is not None
            and context.get("action") == "REDUCE"
            and isinstance(relationship_id, str)
            and bool(relationship_id.strip())
            and isinstance(action_id, str)
            and bool(action_id.strip())
        )
        if not valid_binding and not exact_milestone:
            malformed_final_binding = bool(
                management_reason in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
                and raw_context is not None
                and (context is None or bool(context))
            )
            orders = getattr(plan, "orders", None)
            working = ([(order_id, order) for order_id, order in orders.items()
                if isinstance(order, dict) and order.get("terminal") is False]
                if isinstance(orders, dict) else [])
            try:
                positions = getattr(manager, "_positions", {}) if manager is not None else {}
                position = positions.get(getattr(plan, "symbol", None)) if isinstance(positions, dict) else None
                retained_final_exit = bool(
                    context is not None
                    and context.get("action") == "REDUCE"
                    and isinstance(relationship_id, str) and relationship_id.strip()
                    and management_reason in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
                    and management_reason != "TARGET_HIT"
                    and len(working) == 1
                    and manager._one_share_unit_protection(plan, working[0][1])
                    and position is not None
                    and position.relationship_id == relationship_id
                    and type(position.quantity) is int and position.quantity == 1
                    and position.exit_stage == "FINAL"
                    and getattr(plan, "symbol", None) in manager._pending_exit
                    and getattr(plan, "final_exit_order_id", None) == working[0][0]
                    and getattr(plan, "final_exit_reason", None) == management_reason
                )
            except (AttributeError, KeyError, TypeError, ValueError):
                retained_final_exit = False
            if not retained_final_exit and not malformed_final_binding:
                return None
        if not valid_binding:
            reason = "RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID"
            return ExecutionResult(
                symbol=getattr(risk_decision, "symbol", None) or "UNKNOWN",
                trader_type=getattr(risk_decision, "trader_type", None) or "UNKNOWN",
                attempted=False,
                status="BLOCKED",
                rationale=reason,
                direction="SELL",
                quantity=1,
                requested_quantity=1,
                remaining_quantity=1,
                fill_status="NONE",
                client_order_id=None,
                relationship_context=None,
                rejection_reason=reason,
            )
        orders = getattr(plan, "orders", None)
        child = orders.get(action_id) if isinstance(orders, dict) else None

        def blocked(reason):
            return ExecutionResult(symbol=getattr(risk_decision, "symbol", None)
                    or getattr(plan, "symbol", None) or "UNKNOWN",
                trader_type=getattr(risk_decision, "trader_type", None) or "UNKNOWN",
                attempted=False, status="BLOCKED", rationale=reason,
                direction="SELL", quantity=1, requested_quantity=1,
                remaining_quantity=1, fill_status="NONE", client_order_id=None,
                relationship_context={**context, "coordination_preflight_blocked": True},
                rejection_reason=reason)

        if plan is None or child is None:
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")
        if not isinstance(child, dict):
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")
        plan_relationship_id = getattr(plan, "relationship_id", None)
        plan_symbol = getattr(plan, "symbol", None)
        plan_milestone_order_id = getattr(plan, "milestone_order_id", None)
        if (not isinstance(plan_relationship_id, str) or not plan_relationship_id
                or not isinstance(plan_symbol, str) or not plan_symbol):
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")
        # A fresh reduction and an ordinary reserved final exit are the only
        # relationship-bound rows that may still use the generic router. Any
        # retained/noncanonical REDUCE identity is a same-ID coordination
        # candidate and must never fall through to a second SELL.
        def canonical_suffix(prefix: str) -> bool:
            suffix = action_id[len(prefix):] if action_id.startswith(prefix) else ""
            return (
                bool(suffix)
                and suffix.isascii()
                and suffix.isdecimal()
                and (suffix == "0" or not suffix.startswith("0"))
            )

        fresh_shape = (
            set(child) == {"action", "requested", "filled", "notional", "terminal"}
            and type(child.get("requested")) is int and child["requested"] > 0
            and type(child.get("filled")) is int and child["filled"] == 0
            and type(child.get("notional")) is float and child["notional"] == 0.0
            and child.get("terminal") is False
        )
        binding_matches_plan = plan_relationship_id == relationship_id
        generic_reduction = (
            binding_matches_plan
            and child.get("action") == "REDUCE"
            and canonical_suffix(f"{plan_relationship_id}:2R:")
            and fresh_shape
        )
        generic_final_exit = (
            binding_matches_plan
            and child.get("action") == "EXIT"
            and canonical_suffix(f"{plan_relationship_id}:exit:")
            and fresh_shape
        )
        retained_final_exit = (
            not exact_milestone
            and child.get("action") == "EXIT"
            and management_reason in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
            and management_reason != "TARGET_HIT"
            and getattr(plan, "final_exit_order_id", None) == action_id
            and getattr(plan, "final_exit_reason", None) == management_reason
        )
        if not exact_milestone:
            if (generic_final_exit
                    and plan_milestone_order_id != action_id
                    and getattr(risk_decision, "direction", None) == "SELL"
                    and getattr(risk_decision, "symbol", None) == plan_symbol
                    and type(getattr(risk_decision, "max_position_size", None)) is int
                    and risk_decision.max_position_size == child["requested"]):
                return None
            if not retained_final_exit:
                return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")
        if plan_milestone_order_id != action_id:
            if exact_milestone:
                return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")
        if (exact_milestone and generic_reduction
                and getattr(risk_decision, "direction", None) == "SELL"
                and getattr(risk_decision, "symbol", None) == plan_symbol
                and type(getattr(risk_decision, "max_position_size", None)) is int
                and risk_decision.max_position_size == child["requested"]):
            return None
        initial_order_id = getattr(plan, "initial_order_id", None)
        parent = orders.get(initial_order_id) if isinstance(initial_order_id, str) else None
        if not isinstance(parent, dict) or not isinstance(parent.get("request"), dict):
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")
        initial = parent["request"]

        from src.strategies.ross_momentum.strategy_policy import (
            RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE,
            RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE,
            selected_relationship_one_share_exit_profile,
            selected_relationship_one_share_2r_profile,
        )
        position = manager._positions.get(plan.symbol)
        coordination_profile = (RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE
            if exact_milestone else RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE)
        selected_profile = (selected_relationship_one_share_2r_profile(initial)
            if exact_milestone else selected_relationship_one_share_exit_profile(initial))
        if (selected_profile != coordination_profile
                or not manager._one_share_unit_protection(plan, child)
                or position is None or position.relationship_id != plan.relationship_id
                or type(position.quantity) is not int or position.quantity != 1
                or not plan.reconciled or plan.paused or plan.pending_stop_resize or plan.pending_stop_cancel
                or getattr(risk_decision, "symbol", None) != plan.symbol
                or getattr(risk_decision, "direction", None) != "SELL"
                or type(getattr(risk_decision, "max_position_size", None)) is not int
                or risk_decision.max_position_size != 1
                or (exact_milestone and (
                    plan.milestone_consumed or plan.milestone_quantity != 1
                    or plan.milestone_filled != 0 or plan.milestone_price is None
                    or position.current_price < plan.milestone_price
                    or getattr(risk_decision, "rationale", None)
                        != "TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R"))
                or (not exact_milestone and (
                    position.exit_stage != "FINAL"
                    or plan.symbol not in manager._pending_exit
                    or management_reason not in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
                    or management_reason == "TARGET_HIT"
                    or plan.final_exit_order_id != action_id
                    or plan.final_exit_reason != management_reason))):
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID")

        # Same-ID conversion bypasses generic routing. Check management
        # authority before reserving the stop and again at the adapter boundary.
        def management_permitted():
            return (self.run_mode == RunMode.PAPER
                    and self._autonomous_recovery_preflight_check(risk_decision) is None
                    and self._preflight_check(risk_decision) is None)

        if not management_permitted():
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_BLOCKED")

        retained_parent = deepcopy(initial)
        retained_position = position
        failure = {
            "profile": coordination_profile,
            "occurrence": initial.get("setup_metadata"),
            **({"entry_fill_price": plan.e0,
                "original_stop": plan.original_stop,
                "milestone": plan.milestone_price}
               if exact_milestone else {"rationale": risk_decision.rationale,
                   "final_reason": management_reason}),
            "relationship_id": plan.relationship_id,
            "management_action_id": action_id,
        }

        def authorization_guard(now):
            amendment = child.get("unit_amendment") or {}
            return bool(
                management_permitted()
                and manager._relationship_plans.get(plan.relationship_id) is plan
                and manager._positions.get(plan.symbol) is retained_position
                and parent.get("request") == retained_parent
                and plan.orders.get(action_id) is child
                and plan.reconciled and not plan.paused
                and not plan.pending_stop_resize and not plan.pending_stop_cancel
                and retained_position.relationship_id == plan.relationship_id
                and type(retained_position.quantity) is int and retained_position.quantity == 1
                and child.get("action") == "EXIT"
                and child.get("close_role") == ("REDUCTION" if exact_milestone else "FAILURE")
                and amendment.get("coordination_profile") == coordination_profile
                and amendment.get("status") == "DISPATCH_UNCERTAIN"
                and not child.get("terminal") and child.get("filled") == 0
                and (bool(plan.milestone_order_id == action_id
                    and not plan.milestone_consumed and plan.milestone_quantity == 1
                    and plan.milestone_filled == 0 and plan.milestone_price == failure["milestone"]
                    and retained_position.current_price >= plan.milestone_price)
                    if exact_milestone else bool(retained_position.exit_stage == "FINAL"
                        and plan.symbol in manager._pending_exit
                        and plan.final_exit_order_id == action_id
                        and plan.final_exit_reason == failure["final_reason"]
                        and failure["rationale"] == risk_decision.rationale))
            )

        if not self._request_selected_unit_exit(plan.initial_order_id, failure, decision=risk_decision,
                authorization_guard=authorization_guard):
            return blocked("RELATIONSHIP_ONE_SHARE_2R_COORDINATION_BLOCKED")
        return ExecutionResult(symbol=plan.symbol,
            trader_type=getattr(risk_decision, "trader_type", None) or "UNKNOWN",
            attempted=True, status="Submitted",
            rationale=("RELATIONSHIP_ONE_SHARE_2R_SAME_ID_CONFIRMED" if exact_milestone
                else "RELATIONSHIP_ONE_SHARE_FINAL_SAME_ID_CONFIRMED"),
            direction="SELL", quantity=1, requested_quantity=1,
            filled_quantity=0, remaining_quantity=1, fill_status="NONE",
            client_order_id=action_id, ibkr_order_id=int(child["broker_order_id"]),
            relationship_context=dict(context),
            acknowledged_at=datetime.now(timezone.utc).isoformat())

    def _execute_trade(self, risk_decision: Optional[RiskDecision]) -> ExecutionResult:
        """
        Convert a risk decision into a broker request and route through the broker adapter.
        """

        self._execution_log(
            "INTENT_RECEIVED",
            symbol=getattr(risk_decision, "symbol", "UNKNOWN") if risk_decision else "UNKNOWN",
            intent_id=getattr(risk_decision, "intent_id", None) if risk_decision else None,
            strategy_id=getattr(risk_decision, "strategy_name", None) if risk_decision else None,
            run_mode=self.run_mode.value,
            side=getattr(risk_decision, "direction", None) if risk_decision else None,
            qty=getattr(risk_decision, "max_position_size", None) if risk_decision else None,
            entry_price=getattr(risk_decision, "entry_price", None) if risk_decision else None,
            order_type="MKT",
        )
        if risk_decision is not None:
            context = getattr(risk_decision, "relationship_context", None) or {}
            if (context and risk_decision.allowed and not risk_decision.execution_blocked
                    and self.run_mode == RunMode.PAPER and self._provider is not None and self._provider.is_live()):
                from src.strategies.ross_momentum.strategy_policy import native_multi_relationship_action_veto
                from src.config.config_resolver import get_ross_synthetic_relationship_base_size
                manager = getattr(self, "relationship_manager", None)
                quantity = getattr(risk_decision, "max_position_size", None)
                initial = context.get("action") == "ENTRY"
                if ((not initial and native_multi_relationship_action_veto(manager, context)) or (initial and
                        (type(quantity) is not int or not 0 < quantity <= get_ross_synthetic_relationship_base_size()))):
                    return ExecutionResult(symbol=risk_decision.symbol, trader_type=risk_decision.trader_type or "UNKNOWN",
                        attempted=False, status="BLOCKED", rationale="RELATIONSHIP_NATIVE_SIZE_OR_MANAGEMENT_VETO")
            action = "SUBMIT" if getattr(risk_decision, 'allowed', False) else "SKIP"
            reason = getattr(risk_decision, 'rationale', None) or getattr(risk_decision, 'reason_code', None) or 'NO_REASON'
            print(f"[EXECUTION] symbol={risk_decision.symbol} action={action} reason={reason}")
            broker_state = "UNAVAILABLE"
            broker = getattr(self._provider, "broker", None) if self._provider is not None else None
            if broker is not None and hasattr(broker, "health"):
                try:
                    broker_state = "CONNECTED" if bool((broker.health() or {}).get("connected", False)) else "DISCONNECTED"
                except Exception:
                    broker_state = "DEGRADED"
            elif self._provider is not None:
                broker_state = "SIMULATED_PROVIDER"
            print(f"[EXECUTION][MODE] mode={self.run_mode.value} broker_connection_state={broker_state}")
        if risk_decision is None:
            print("[EXECUTION] No execution performed — placeholder path")
            return ExecutionResult(
                symbol="UNKNOWN",
                trader_type="MANUAL",
                attempted=False,
                status="SKIPPED",
                rationale="No risk decision provided; nothing to execute in teaching mode.",
            )

        if self.paper_entry_capital_required and str(risk_decision.direction).upper() == "SHORT":
            return self._blocked_execution_from_risk_decision(
                risk_decision, rationale="PAPER_NATIVE_SHORT_LIFECYCLE_UNSUPPORTED")
        if (self.run_mode == RunMode.PAPER and self._provider is not None and self._provider.is_live()
                and str(risk_decision.direction).upper() in {"LONG", "BUY", "SHORT"}):
            try:
                self._load_native_orders()  # Before any new admission/reservation, even without a scope.
            except RuntimeError:
                return self._blocked_execution_from_risk_decision(risk_decision, rationale="NATIVE_ORDER_RECOVERY_OR_STORAGE_BLOCKED")
        if self.startup_recovery_complete():
            daily_risk_result = self._daily_risk_preflight_check(risk_decision)
            if daily_risk_result is not None:
                return daily_risk_result

        autonomous_recovery_result = self._autonomous_recovery_preflight_check(risk_decision)
        if autonomous_recovery_result is not None:
            return autonomous_recovery_result

        tick = self.current_tick if self.current_tick is not None else 0
        if getattr(risk_decision, "entry_price", None) is None:
            risk_decision.entry_price = self.price_feed.price_for(risk_decision.symbol, tick)
        if self.run_mode in {RunMode.PAPER, RunMode.LIVE} and getattr(risk_decision, "stop_loss_price", None) is None:
            fallback_stop = getattr(risk_decision, "invalidation_level", None)
            if fallback_stop is None and getattr(risk_decision, "entry_price", None) is not None:
                fallback_stop = compute_stop_price(
                    float(risk_decision.entry_price),
                    str(getattr(risk_decision, "direction", "LONG") or "LONG"),
                    pattern_name=getattr(risk_decision, "pattern_name", None),
                    strategy_name=getattr(risk_decision, "strategy_name", None),
                )
            risk_decision.stop_loss_price = fallback_stop

        idempotency_key = self._resolve_idempotency_key(risk_decision, tick)
        if self._is_duplicate(idempotency_key):
            return self._duplicate_result(risk_decision, idempotency_key)
        risk_decision.idempotency_key = idempotency_key

        if any(not o["terminal"] and o["symbol"] == risk_decision.symbol.upper() for o in self._native_orders.values()):
            return self._blocked_execution_from_risk_decision(risk_decision, rationale="NATIVE_ORDER_UNRESOLVED")
        preflight_result = self._preflight_check(risk_decision)
        if preflight_result is not None:
            return preflight_result

        gate_result = self._session_gate_check(risk_decision)
        if gate_result is not None:
            return gate_result

        paper_entry = self.paper_entry_capital_required and str(risk_decision.direction).upper() in {"LONG", "BUY", "SHORT"}
        if paper_entry:
            reason = self.paper_entry_capital_rejection(getattr(risk_decision, "paper_entry_capital", None))
            if reason:
                return self._blocked_execution_from_risk_decision(risk_decision, rationale=reason)
            if (getattr(self, "_paper_release", None) is not None
                    and getattr(risk_decision, "paper_entry_spend", None) is None):
                return self._blocked_execution_from_risk_decision(risk_decision, rationale="PAPER_RELEASE_CASH_BOUND_UNAVAILABLE")

        strategy_allocation_result = self._strategy_allocation_admission_check(risk_decision)
        if strategy_allocation_result is not None:
            return strategy_allocation_result

        capital_result = self._capital_admission_check(risk_decision)
        if capital_result is not None:
            self._release_strategy_allocation_for_decision(risk_decision, reason="P7_CAPITAL_BLOCKED")
            return capital_result

        order = self._order_from_risk_decision(risk_decision, tick)
        required_fields_check = self._validate_required_order_fields(risk_decision, order)
        if required_fields_check is not None:
            self._release_strategy_allocation_for_order(order, reason="ORDER_FIELD_VALIDATION_FAILED")
            self._release_capital_for_order(order, reason="ORDER_FIELD_VALIDATION_FAILED")
            return required_fields_check
        if paper_entry:
            return self._route_order(order, paper_entry_risk=risk_decision)
        return self._route_order(order)

    def _session_gate_check(self, risk_decision: RiskDecision) -> Optional[ExecutionResult]:
        if os.getenv("TEST_PIPELINE_MODE") == "LIVE":
            print("[EXECUTION] test_pipeline_override=True")
            return None

        if self.run_mode == RunMode.PAPER:
            return None

        # THA controls time eligibility in orchestrator; execution no longer applies
        # independent session/prep-only vetoes.
        print("[EXECUTION][SESSION_GATE] bypassed authority=THA")
        return None

    def force_flatten_symbol(self, symbol: str, *, reason: str) -> None:
        normalized = str(symbol or "").upper()
        if not normalized:
            return
        print(f"[EXECUTION][FORCE_FLAT] symbol={normalized} reason={reason}")
        self.event_collector.emit(
            event_type="FORCE_FLAT_REQUESTED",
            source="ExecutionEngine",
            payload={"symbol": normalized, "reason": reason},
        )

    @staticmethod
    def _execution_context(risk_decision: RiskDecision) -> dict:
        evaluated = getattr(risk_decision, "evaluated_limits", {}) or {}
        session = str(evaluated.get("session") or "UNKNOWN").upper()
        execution_allowed = bool(evaluated.get("execution_allowed", True))
        execution_ready = bool(evaluated.get("execution_ready", True))
        prep_only = bool(evaluated.get("prep_only", False))
        return {
            "session": session,
            "execution_allowed": execution_allowed,
            "execution_ready": execution_ready,
            "prep_only": prep_only,
        }

    def _preflight_check(self, risk_decision: RiskDecision) -> Optional[ExecutionResult]:
        broker = getattr(self._provider, "broker", None)
        provider_ready = self._provider is not None
        broker_connected = True
        if broker is not None and hasattr(broker, "health"):
            try:
                health = broker.health()
                broker_connected = bool(health.get("connected", True))
            except Exception:
                broker_connected = False
        self._execution_log(
            "PRECHECK",
            symbol=risk_decision.symbol,
            intent_id=getattr(risk_decision, "intent_id", None),
            strategy_id=getattr(risk_decision, "strategy_name", None),
            run_mode=self.run_mode.value,
            side=getattr(risk_decision, "direction", None),
            qty=getattr(risk_decision, "max_position_size", None),
            execution_enabled=self.execution_enabled,
            broker_ready=provider_ready,
            broker_connected=broker_connected,
        )
        if not self.startup_recovery_complete():
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"STARTUP_RECOVERY_NOT_COMPLETE:{self.startup_recovery_block_reason()}",
            )
        if self.stop_controller.is_breaker_tripped():
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="CIRCUIT_BREAKER_TRIPPED",
            )
        if self.run_mode == RunMode.READ_ONLY:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="LIVE_READ_ONLY_BLOCK",
            )
        if self.run_mode == RunMode.SIM:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"RUN_MODE_BLOCK:{self.run_mode.value}",
            )
        if self.run_mode not in {RunMode.PAPER, RunMode.LIVE}:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"RUN_MODE_BLOCK:{self.run_mode.value}",
            )
        if (self._failsafe_block_new_entries or self._native_feedback_blocks_new_entries()) and str(getattr(risk_decision, "direction", "")).upper() in {"BUY", "LONG"}:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="LIFECYCLE_FAILSAFE_BLOCK_NEW_ENTRIES",
            )
        if not self.execution_enabled:
            print("[EXECUTION][BLOCKED] reason=EXECUTION_DISABLED")
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="EXECUTION_DISABLED",
            )
        if not getattr(risk_decision, "decision_id", None):
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=DECISION_ARTIFACT_MISSING,
            )
        if get_ibkr_readonly_enabled() and self.run_mode == RunMode.LIVE:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="BROKER_READONLY_BLOCK",
            )
        if self.run_mode == RunMode.LIVE and not getattr(risk_decision, "allowed", True):
            effective_quantity = self._effective_quantity_from_risk_decision(risk_decision)
            return ExecutionResult(
                symbol=risk_decision.symbol,
                trader_type=risk_decision.trader_type,
                attempted=False,
                status="BLOCKED",
                rationale="Risk engine blocked this trade; no execution attempted.",
                direction=risk_decision.direction,
                quantity=effective_quantity,
                stop_loss_price=risk_decision.stop_loss_price,
                take_profit_price=risk_decision.take_profit_price,
                requested_quantity=effective_quantity,
                filled_quantity=0,
                remaining_quantity=effective_quantity,
            )
        if self.run_mode == RunMode.LIVE and bool(getattr(risk_decision, "validation_override", False)):
            print(
                "[EXECUTION][BLOCK] "
                f"symbol={risk_decision.symbol} reason=VALIDATION_OVERRIDE_LIVE_PROTECTION"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="VALIDATION_OVERRIDE_LIVE_PROTECTION",
            )
        if not provider_ready:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="BROKER_PROVIDER_NOT_READY",
            )
        if not broker_connected:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="BROKER_NOT_CONNECTED",
            )
        requested_quantity = int(getattr(risk_decision, "max_position_size", 0) or 0)
        if requested_quantity <= 0:
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="INVALID_ORDER_QUANTITY",
            )
        duplicate = self.trade_registry.get_trade(
            risk_decision.symbol,
            getattr(risk_decision, "trader_type", "MANUAL"),
        )
        direction = str(getattr(risk_decision, "direction", "")).upper()
        reason_code = str(getattr(risk_decision, "reason_code", "") or "").upper()
        if (
            duplicate is not None
            and direction in {"LONG", "BUY"}
            and reason_code != "TRADE_MANAGEMENT_ADD"
            and (getattr(risk_decision, "relationship_context", None) or {}).get("action") != "ADD"
        ):
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="DUPLICATE_POSITION_CONFLICT",
            )
        return None

    def _autonomous_recovery_preflight_check(self, risk_decision: RiskDecision) -> Optional[ExecutionResult]:
        authority = getattr(self, "autonomous_recovery_authority", None)
        if authority is None:
            return None
        is_new_entry = self._autonomous_recovery_is_new_entry(risk_decision)
        decision = self._resolve_autonomous_recovery_decision(authority, risk_decision)
        blocks_entry = is_new_entry and decision.blocks_new_entries
        blocks_management = (not is_new_entry) and not decision.allows_existing_position_management
        if blocks_entry or blocks_management:
            print(
                "[AUTONOMOUS_RECOVERY][BLOCKED] "
                f"symbol={risk_decision.symbol} status={decision.recovery_status.value} "
                f"reason={decision.rationale}"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"AUTONOMOUS_RECOVERY_{decision.recovery_status.value}:{decision.rationale}",
            )
        return None

    def _resolve_autonomous_recovery_decision(
        self,
        authority: AutonomousRecoveryAuthority,
        risk_decision: RiskDecision,
    ) -> AutonomousRecoveryDecision:
        current = authority.current_decision()
        if current is not None:
            return current
        return authority.evaluate(
            run_mode=self.run_mode.value,
            broker_connected=True,
            broker_truth_available=True,
            storage_available=True,
            storage_replay_required=False,
            event_replay_complete=True,
            daily_risk_recovered=True,
            lifecycle_recovered=True,
            order_state_known=True,
            audit_payload={
                "source": "ExecutionEngine",
                "symbol": getattr(risk_decision, "symbol", None),
                "strategy_name": getattr(risk_decision, "strategy_name", None),
                "intent_id": getattr(risk_decision, "intent_id", None),
                "risk_decision_id": getattr(risk_decision, "decision_id", None),
                "force_execute": bool(getattr(risk_decision, "force_execute", False)),
            },
            event_collector=self.event_collector,
        )

    @staticmethod
    def _autonomous_recovery_is_new_entry(risk_decision: RiskDecision) -> bool:
        direction = str(getattr(risk_decision, "direction", "") or "").upper()
        reason_code = str(getattr(risk_decision, "reason_code", "") or "").upper()
        if "REPAIR" in reason_code or "EXIT" in reason_code:
            return False
        if direction in {"BUY", "LONG", "SHORT"}:
            return True
        return False

    def _daily_risk_preflight_check(self, risk_decision: RiskDecision) -> Optional[ExecutionResult]:
        if self.daily_risk_governor is None:
            return None
        is_new_entry = self._daily_risk_is_new_entry(risk_decision)
        decision = self.daily_risk_governor.evaluate(
            run_mode=self.run_mode.value,
            recovery_complete=self.startup_recovery_complete(),
            is_new_entry=is_new_entry,
            now=self._daily_risk_evaluation_time(risk_decision),
            event_collector=self.event_collector,
            storage_engine=self._storage_engine,
            trade_lifecycle_engine=self._trade_lifecycle_engine,
            provider=self._provider,
            audit_payload={
                "source": "ExecutionEngine",
                "symbol": getattr(risk_decision, "symbol", None),
                "strategy_name": getattr(risk_decision, "strategy_name", None),
                "intent_id": getattr(risk_decision, "intent_id", None),
                "risk_decision_id": getattr(risk_decision, "decision_id", None),
                "force_execute": bool(getattr(risk_decision, "force_execute", False)),
            },
        )
        blocks_entry = is_new_entry and decision.blocks_new_entries
        blocks_management = (not is_new_entry) and not decision.allows_existing_position_management
        if blocks_entry or blocks_management:
            print(
                "[DAILY_RISK][BLOCKED] "
                f"symbol={risk_decision.symbol} status={decision.status.value} reason={decision.reason}"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale=f"DAILY_RISK_{decision.status.value}:{decision.reason}",
            )
        return None

    def _daily_risk_evaluation_time(self, risk_decision: RiskDecision) -> datetime:
        for candidate in (
            getattr(risk_decision, "timestamp", None),
            getattr(risk_decision, "created_at", None),
            self._latest_event_timestamp(),
        ):
            resolved = self._coerce_daily_risk_datetime(candidate)
            if resolved is not None:
                return resolved
        return datetime.now(timezone.utc)

    def _latest_event_timestamp(self) -> object:
        snapshot_all = getattr(self.event_collector, "snapshot_all", None)
        if not callable(snapshot_all):
            return None
        try:
            events = snapshot_all()
        except Exception:
            return None
        for event in reversed(events):
            timestamp = getattr(event, "timestamp", None)
            if timestamp is not None:
                return timestamp
        return None

    @staticmethod
    def _coerce_daily_risk_datetime(value: object) -> Optional[datetime]:
        if value is None:
            return None
        if isinstance(value, datetime):
            resolved = value
        else:
            try:
                resolved = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                return None
        if resolved.tzinfo is None:
            return resolved.replace(tzinfo=timezone.utc)
        return resolved
    @staticmethod
    def _daily_risk_is_new_entry(risk_decision: RiskDecision) -> bool:
        direction = str(getattr(risk_decision, "direction", "") or "").upper()
        if direction in {"BUY", "LONG", "SHORT"}:
            return True
        return False

    def _resolve_idempotency_key(self, risk_decision: RiskDecision, tick: int) -> str:
        payload = {
            "symbol": risk_decision.symbol,
            "trader_type": risk_decision.trader_type,
            "strategy_name": risk_decision.strategy_name,
            "direction": risk_decision.direction,
            "requested_quantity": getattr(risk_decision, "max_position_size", 1),
            "stop_loss_price": risk_decision.stop_loss_price,
            "take_profit_price": risk_decision.take_profit_price,
            "tick": tick,
        }
        payload_components = [f"{key}={payload[key]}" for key in sorted(payload)]
        payload_fingerprint = "|".join(payload_components)

        decision_id = getattr(risk_decision, "decision_id", None)
        if decision_id:
            base = f"decision:{decision_id}|{payload_fingerprint}"
        else:
            intent_id = getattr(risk_decision, "intent_id", None)
            if intent_id:
                base = f"intent:{intent_id}|{payload_fingerprint}"
            else:
                base = f"payload:{payload_fingerprint}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]

    def _is_duplicate(self, idempotency_key: str) -> bool:
        if idempotency_key in self._seen_idempotency_keys:
            return True
        self._seen_idempotency_keys.add(idempotency_key)
        return False

    def _duplicate_result(
        self, risk_decision: RiskDecision, idempotency_key: str
    ) -> ExecutionResult:
        effective_quantity = self._effective_quantity_from_risk_decision(risk_decision)
        self.event_collector.emit(
            event_type="ORDER_BLOCKED_READONLY",
            source="ExecutionEngine",
            payload={
                "symbol": risk_decision.symbol,
                "trader_type": risk_decision.trader_type,
                "strategy_name": risk_decision.strategy_name,
                "direction": risk_decision.direction,
                "requested_quantity": effective_quantity,
                "run_mode": self.run_mode.value,
                "execution_enabled": self.execution_enabled,
                "readonly_enabled": get_ibkr_readonly_enabled(),
                "reason": "IDEMPOTENT_DUPLICATE",
                "idempotency_key": idempotency_key,
            },
        )
        return ExecutionResult(
            symbol=risk_decision.symbol,
            trader_type=risk_decision.trader_type,
            attempted=False,
            status="DUPLICATE",
            rationale="Duplicate intent detected; skipping submission.",
            direction=risk_decision.direction,
            quantity=effective_quantity,
            stop_loss_price=risk_decision.stop_loss_price,
            take_profit_price=risk_decision.take_profit_price,
            requested_quantity=effective_quantity,
            filled_quantity=0,
            remaining_quantity=effective_quantity,
            fill_status="NONE",
            note="IDEMPOTENT_DUPLICATE",
            rejection_reason="IDEMPOTENT_DUPLICATE",
            client_order_id=idempotency_key,
        )

    def _order_from_risk_decision(
        self, risk_decision: RiskDecision, tick: int
    ) -> BrokerOrderRequest:
        if getattr(risk_decision, "force_execute", False):
            print(f"[ORDER][FORCED_CREATE] symbol={risk_decision.symbol}")
        self._assert_execution_enabled_for_order_construction("risk decision")
        raw_quantity = int(getattr(risk_decision, "max_position_size", 0) or 0)
        if str(getattr(risk_decision, "strategy_name", "")).upper() == "LIVE_EXECUTION_PROBE":
            raw_quantity = 1
        if raw_quantity <= 0:
            raise RuntimeError("INVALID_INTERNAL_ORDER_QUANTITY")
        requested_quantity = self._clamp_order_quantity(raw_quantity, symbol=risk_decision.symbol)
        print(f"[EXECUTION][SIZE_ACCEPT] symbol={risk_decision.symbol} approved_quantity={requested_quantity}")
        client_order_id = f"{risk_decision.decision_id}-{uuid.uuid4().hex[:8]}"
        context = getattr(risk_decision, "relationship_context", None) or {}
        if context.get("management_action_id"):
            client_order_id = context["management_action_id"]
        bounded_entry = getattr(risk_decision, "paper_entry_spend", None) is not None
        order_type = "LMT" if bounded_entry else "MKT"
        print(
            "[ORDER][BUILD] "
            f"symbol={risk_decision.symbol} order_type={order_type} qty={requested_quantity} side=BUY"
        )
        request = BrokerOrderRequest(
            client_order_id=client_order_id,
            symbol=risk_decision.symbol,
            direction=risk_decision.direction,
            quantity=requested_quantity,
            order_type=order_type,
            limit_price=float(risk_decision.entry_price) if bounded_entry else None,
            trader_type=risk_decision.trader_type,
            strategy_name=risk_decision.strategy_name,
            attempt_number=1,
            created_tick=tick,
            stop_loss_price=risk_decision.stop_loss_price,
            take_profit_price=risk_decision.take_profit_price,
            pattern_name=getattr(risk_decision, "pattern_name", None),
            invalidation_level=getattr(risk_decision, "invalidation_level", None),
            next_retry_tick=None,
            setup_family_id=getattr(risk_decision, "setup_family_id", None),
            trigger_id=getattr(risk_decision, "trigger_id", None),
            target_model=getattr(risk_decision, "target_model", None),
            relationship_context=getattr(risk_decision, "relationship_context", None),
            setup_metadata=getattr(risk_decision, "setup_metadata", None),
            management_session_plan=getattr(risk_decision, "management_session_plan", None),
        )
        from src.config.config_resolver import get_ross_synthetic_unit_stops
        if not request.relationship_context and get_ross_synthetic_unit_stops() and request.quantity > 1:
            from src.strategies.ross_momentum.strategy_policy import selected_one_share_profit_profile
            if request.relationship_context or not selected_one_share_profit_profile(asdict(request)):
                raise RuntimeError("SELECTED_UNIT_STOP_FAMILY_NOT_ENROLLED")
            from dataclasses import replace
            request = replace(request, selected_stop_units=True)
        from src.config.config_resolver import get_ross_synthetic_relationship_base_size
        provider = getattr(self, "_provider", None)
        if (getattr(self, "run_mode", None) == RunMode.PAPER
                and provider is not None and provider.is_live()
                and request.relationship_context
                and request.relationship_context.get("action") in {"ENTRY", "REENTRY"}
                and (request.relationship_context.get("action") == "ENTRY" or request.quantity == 1)
                and get_ross_synthetic_relationship_base_size() > 1):
            from dataclasses import replace
            request = replace(request, selected_stop_units=True)
        self._prospective_decisions_by_order_id.clear()  # One execution-thread construction/handoff slot.
        self._prospective_decisions_by_order_id[client_order_id] = risk_decision.decision_id
        capital_decision = getattr(risk_decision, "capital_decision", None)
        if isinstance(capital_decision, CapitalDecision):
            self._capital_decisions_by_order_id[client_order_id] = capital_decision.decision_id
            self.capital_authority.attach_order(
                decision_id=capital_decision.decision_id,
                order_id=client_order_id,
            )
        strategy_allocation_decision = getattr(risk_decision, "strategy_allocation_decision", None)
        if isinstance(strategy_allocation_decision, StrategyAllocationDecision):
            self._strategy_allocation_decisions_by_order_id[client_order_id] = (
                strategy_allocation_decision.decision_id
            )
            self.strategy_allocation_authority.attach_order(
                decision_id=strategy_allocation_decision.decision_id,
                order_id=client_order_id,
                global_capital_decision_id=getattr(risk_decision, "capital_decision_id", None),
            )
        return request

    @staticmethod
    def route_order(request: BrokerOrderRequest) -> str:
        # future: select best venue
        return "IBKR_SMART"

    @staticmethod
    def submission_confirmed(result: ExecutionResult) -> bool:
        """Accepted native result with retained callback acknowledgement evidence."""
        return ExecutionResult.submission_confirmed(result)

    def _check_native_paper_entry(self, request, risk_decision, client, contract, native_order, *, prepare=False):
        evidence = getattr(risk_decision, "paper_entry_capital", None)
        now = datetime.now(timezone.utc)
        reason, values = self._paper_entry_capital(evidence, now=now)
        if reason or client is not evidence.client:
            raise RuntimeError(reason or "PAPER_CAPITAL_CLIENT_CHANGED")

        side = "SELL" if request.direction.upper() == "SHORT" else "BUY"
        if (contract.symbol != request.symbol.upper() or contract.secType != "STK" or contract.currency != "USD"
                or native_order.action != side or native_order.totalQuantity != request.quantity
                or native_order.orderType != request.order_type):
            raise RuntimeError("PAPER_NATIVE_ENTRY_MISMATCH")
        if prepare:
            if (native_order.account not in ("", evidence.account)
                    or native_order.orderRef not in ("", request.client_order_id)):
                raise RuntimeError("PAPER_NATIVE_ENTRY_IDENTITY_CONFLICT")
            native_order.account = evidence.account
            native_order.orderRef = request.client_order_id
        elif native_order.account != evidence.account or native_order.orderRef != request.client_order_id:
            raise RuntimeError("PAPER_NATIVE_ENTRY_IDENTITY_CONFLICT")

        from src.domain.volume_evidence import ross_entry_volume_rejection

        volume = getattr(risk_decision, "volume_evidence", None)
        context = {"symbol": request.symbol, "strategy_name": request.strategy_name, "volume_evidence": volume}
        reason = ross_entry_volume_rejection(
            context, self.run_mode, client_id=client.client_id, connection_epoch=client._position_connection_epoch,
            con_id=contract.conId if not prepare or contract.conId else None,
        )
        if reason:
            raise RuntimeError(reason)
        if volume is not None:
            if not client.ross_volume_source_current(volume):
                raise RuntimeError("ROSS_VOLUME_SOURCE_INVALIDATED")
            if prepare:
                contract.conId = volume["con_id"]

        price = getattr(risk_decision, "entry_price", None)
        if (isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price)
                or price <= 0 or request.quantity * price > min(values.values())):
            raise RuntimeError("INSUFFICIENT_CAPITAL")
        required_spend = request.quantity * price
        if getattr(self, "_paper_release", None) is not None:
            if prepare:
                native_order.outsideRth = False
            if not evidence.require_settled_usd:
                raise RuntimeError("PAPER_RELEASE_CASH_BOUND_UNAVAILABLE")
            reason, spend = evidence.bounded_entry_spend(price, request.quantity, request.direction, now=now)
            if reason:
                raise RuntimeError(reason)
            try:
                limit = Decimal(str(price))
                native_matches_limit = (Decimal(str(native_order.lmtPrice)) == limit
                                        and Decimal(str(request.limit_price)) == limit)
            except InvalidOperation:
                native_matches_limit = False
            if (not native_matches_limit or native_order.orderType != "LMT"
                    or contract.exchange != "SMART" or native_order.overridePercentageConstraints
                    or native_order.parentId != 0 or native_order.outsideRth is not False
                    or native_order.notHeld or native_order.algoStrategy or native_order.discretionaryAmt
                    or native_order.whatIf or not native_order.transmit or native_order.tif != "DAY"
                    or native_order.adjustedOrderType or native_order.trailingPercent != sys.float_info.max
                    or spend != getattr(risk_decision, "paper_entry_spend", None)):
                raise RuntimeError("PAPER_RELEASE_NATIVE_LIMIT_PRICE_MISMATCH")
            required_spend = self._entry_reservation_price(risk_decision)
            if spend > min(Decimal(str(value)) for value in values.values()):
                raise RuntimeError("PAPER_RELEASE_CASH_ONLY_SPEND_UNAVAILABLE")
        owners = (
            (self.capital_authority, self._capital_decisions_by_order_id),
            (self.strategy_allocation_authority, self._strategy_allocation_decisions_by_order_id),
        )
        for owner, decisions in owners:
            decision_id = decisions.get(request.client_order_id)
            if not decision_id or not any(
                reservation.decision_id == decision_id
                and reservation.order_id == request.client_order_id
                and reservation.symbol == request.symbol
                and reservation.remaining_quantity >= request.quantity
                and reservation.remaining_notional >= required_spend
                for reservation in owner.active_reservations.values()
            ):
                raise RuntimeError("PAPER_CAPITAL_RESERVATION_UNAVAILABLE")

    def _route_order(self, request: BrokerOrderRequest, *, paper_entry_risk=None) -> ExecutionResult:
        paper_entry = self.paper_entry_capital_required and request.direction.upper() in {"LONG", "BUY", "SHORT"}
        if paper_entry and request.direction.upper() == "SHORT":
            reason = "PAPER_NATIVE_SHORT_LIFECYCLE_UNSUPPORTED"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            return self._blocked_execution_from_request(request, rationale=reason)
        evidence = getattr(paper_entry_risk, "paper_entry_capital", None)
        if paper_entry:
            reason = self.paper_entry_capital_rejection(evidence)
            if reason:
                self._release_strategy_allocation_for_order(request, reason=reason)
                self._release_capital_for_order(request, reason=reason)
                return self._blocked_execution_from_request(request, rationale=reason)
        # Recheck at the actual route, after order construction/preflight and
        # before native ownership/reservation or any provider dispatch.
        if (str(request.direction).upper() in {"BUY", "LONG"}
                and self._native_feedback_blocks_new_entries()):
            reason = "NATIVE_CANONICAL_FEEDBACK_UNAVAILABLE"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            return self._blocked_execution_from_request(request, rationale=reason)
        readonly = get_ibkr_readonly_enabled()
        submission_enabled = bool(get_config("IBKR_ORDER_SUBMISSION_ENABLED"))
        print("[EXECUTION][GATE]", f"execution_enabled={self.execution_enabled}", f"readonly={readonly}", f"submission_enabled={submission_enabled}")
        if not self.execution_enabled:
            print("[EXECUTION][BLOCKED] reason=EXECUTION_DISABLED")
            self._release_strategy_allocation_for_order(request, reason="EXECUTION_DISABLED")
            self._release_capital_for_order(request, reason="EXECUTION_DISABLED")
            return self._blocked_execution_from_request(request)
        if self._provider is None:
            raise RuntimeError("ExecutionEngine execution provider missing for execution path.")
        context = request.relationship_context or {}
        from src.config.config_resolver import get_ross_synthetic_relationship_base_size
        from src.strategies.ross_momentum.strategy_policy import BULL_FLAG_MICRO_MANAGEMENT_PROFILE
        relationship_base_size = get_ross_synthetic_relationship_base_size()
        relationship_unit_shape = (
            context.get("profile") == BULL_FLAG_MICRO_MANAGEMENT_PROFILE
            and context.get("action") in {"ENTRY", "REENTRY"}
            and request.take_profit_price is None
            and type(request.quantity) is int and request.quantity > 0
            and relationship_base_size > 1
        )
        if self.run_mode == RunMode.LIVE and relationship_unit_shape:
            reason = "RELATIONSHIP_UNIT_LIVE_SCOPE_UNAVAILABLE"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            return self._blocked_execution_from_request(request, rationale=reason)
        if (self.run_mode == RunMode.PAPER and relationship_unit_shape
                and context.get("action") == "REENTRY" and request.quantity != 1):
            reason = "RELATIONSHIP_UNIT_REENTRY_QUANTITY_UNSUPPORTED"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            return self._blocked_execution_from_request(request, rationale=reason)
        # Generic broker/account effects retain their existing PAPER/LIVE owner.
        # Selected relationship-unit callbacks are a narrower PAPER-only grant;
        # LIVE must not inherit that unit-stop lifecycle from generic ownership.
        native_owned = self.run_mode in {RunMode.PAPER, RunMode.LIVE} and self._provider.is_live()
        relationship_units_owned = self.run_mode == RunMode.PAPER and self._provider.is_live()
        if (context and request.selected_stop_units and relationship_units_owned
                and not self._relationship_unit_request_scope_available(request)):
            reason = "RELATIONSHIP_UNIT_INITIAL_SCOPE_UNAVAILABLE"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            return self._blocked_execution_from_request(request, rationale=reason)
        if (context and request.selected_stop_units and not relationship_units_owned
                and not isinstance(self._provider, PaperExecutionProvider)):
            reason = "RELATIONSHIP_UNIT_PROVIDER_SCOPE_UNAVAILABLE"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            return self._blocked_execution_from_request(request, rationale=reason)
        if context and request.selected_stop_units and not relationship_units_owned:
            # The in-memory PAPER provider has no broker callback/account owner
            # to retain. Preserve its established aggregate one-share stop path
            # instead of fabricating native unit ownership.
            from dataclasses import replace
            request = replace(request, selected_stop_units=False)
        if self.run_mode == RunMode.LIVE and str(request.strategy_name or "").upper() == "LIVE_EXECUTION_PROBE" and str(request.direction).upper() == "LONG":
            print(f"[PROBE][BUY] symbol={request.symbol} qty={request.quantity}")
            self._require_exit_stage.add(request.client_order_id)
        if str(request.direction).upper() == "SELL" and self._get_open_trades_for_symbol(request.symbol):
            print(f"[EXECUTION][CLOSE] symbol={request.symbol} qty={request.quantity}")
            print(f"[EXIT][SUBMIT] symbol={request.symbol} qty={request.quantity} order_id={request.client_order_id}")
        print("[ORDER_SUBMIT]", f"symbol={request.symbol}", f"side={request.direction}", f"qty={request.quantity}")
        print(
            f"[IBKR][ORDER_SUBMIT] order_id={request.client_order_id} symbol={request.symbol} "
            f"side={request.direction} qty={request.quantity} mode={self.run_mode.value}"
        )
        self._record_order_stage(request.client_order_id, "SUBMIT")
        self._execution_log(
            "SUBMIT",
            symbol=request.symbol,
            strategy_id=request.strategy_name,
            run_mode=self.run_mode.value,
            side=request.direction,
            qty=request.quantity,
            order_type=request.order_type,
            broker_order_id=request.client_order_id,
        )
        print(
            f"[ORDER][SUBMIT] order_id={request.client_order_id} symbol={request.symbol} "
            f"side={request.direction} qty={request.quantity} order_type={request.order_type}"
        )
        print(
            "[EXECUTION][AUDIT] "
            f"symbol={request.symbol} "
            f"side={request.direction} "
            f"size={request.quantity} "
            f"session={getattr(request, 'session', 'UNKNOWN')} "
            f"strategy={request.strategy_name or 'UNKNOWN'} "
            f"pattern={request.pattern_name or 'UNKNOWN'} "
            f"capital={request.quantity} "
            f"ibkr_order_id={request.client_order_id} "
            f"route={self.route_order(request)}"
        )
        print(
            f"[ORDER_ROUTE_ATTEMPT] symbol={request.symbol} qty={request.quantity} type={request.order_type}"
        )
        if context and context.get("action") in {"ENTRY", "REENTRY", "ADD"}:
            manager = getattr(self, "relationship_manager", None)
            if manager is None or not manager.register_relationship_order(
                relationship_id=context["relationship_id"], symbol=request.symbol,
                security_id=context["security_id"], parent_id=context["parent_id"], child_id=context["child_id"],
                order_id=request.client_order_id, quantity=request.quantity, stop=request.stop_loss_price,
                action=context["action"]):
                return ExecutionResult(symbol=request.symbol, trader_type=request.trader_type or "UNKNOWN",
                    attempted=False, status="BLOCKED", rationale="RELATIONSHIP_RESERVATION_BLOCK")
        if context:
            from dataclasses import asdict
            manager = getattr(self, "relationship_manager", None)
            plan = manager._relationship_plans.get(context.get("relationship_id")) if manager else None
            if (plan is None or request.client_order_id not in plan.orders
                    or plan.orders[request.client_order_id]["terminal"] or plan.pending_stop_resize):
                return ExecutionResult(symbol=request.symbol, trader_type=request.trader_type or "UNKNOWN",
                    attempted=False, status="BLOCKED", rationale="RELATIONSHIP_ORDER_NOT_RESERVED")
            plan.orders[request.client_order_id]["request"] = asdict(request)
            # Only newly dispatched native owned requests enter prospective evidence.
            decisions = getattr(self, "_prospective_decisions_by_order_id", {})
            owned = plan.orders[request.client_order_id]
            version = owned.get("owner_effect_version")
            if version is not None and (type(version) is not int or version != 1):
                raise ValueError("OWNER_EFFECT_VERSION_INVALID")
            decision_id = decisions.get(request.client_order_id)
            if owned.get("owner_effect_version") == 1:
                decision_id = owned.get("decision_id")
            if native_owned:
                if not decision_id:
                    raise RuntimeError("OWNER_EFFECT_DECISION_ID_UNAVAILABLE")
                owned["owner_effect_version"] = 1
                owned["decision_id"] = decision_id
                scope = self._native_scope
                client = self._native_callback_client()
                if scope is None or scope[1] is not client:
                    raise RuntimeError("NATIVE_FEEDBACK_ACCOUNT_SCOPE_UNAVAILABLE")
                binding = dict(account=scope[0], native_client_id=getattr(client, "client_id", None),
                    native_connection_epoch=getattr(client, "_position_connection_epoch", None))
                root = plan.orders[plan.initial_order_id]
                if request.client_order_id != plan.initial_order_id and any(root.get(k) != v for k,v in binding.items()):
                    raise RuntimeError("NATIVE_FEEDBACK_ORIGINAL_SCOPE_CHANGED")
                if any(k in owned and owned[k] != v for k,v in binding.items()):
                    raise RuntimeError("NATIVE_FEEDBACK_RETAINED_SCOPE_CHANGED")
                owned.update(binding)
            manager._save_relationship_state()
            if native_owned:
                self._storage_engine.validate_owner_effect_storage()
            if request.selected_stop_units and relationship_units_owned:
                self._retain_relationship_unit_request(request, plan)
            decisions.pop(request.client_order_id, None)
        standalone = None
        retain_standalone = (not context and self.run_mode == RunMode.PAPER and self._provider.is_live()
                             and request.direction.upper() in {"LONG", "BUY"})
        before_dispatch = None
        dispatch_committed = False
        consume_release = None
        prepared_dispatch = None
        if paper_entry:
            def prepare(client, order_id, contract, native_order):
                nonlocal before_dispatch, consume_release, prepared_dispatch
                try:
                    self._check_native_paper_entry(request, paper_entry_risk, client, contract, native_order, prepare=True)
                    guard = getattr(self, "paper_release_guard", None)
                    if guard is not None:
                        consume_release = guard(
                            request, client, contract, native_order, datetime.now(timezone.utc))
                    if retain_standalone:
                        prepared_dispatch = self._native_entry_dispatch_fingerprint(
                            request, client, order_id, contract, native_order)
                except RuntimeError as exc:
                    before_dispatch = str(exc)
                    raise

            def commit(client, order_id, contract, native_order):
                nonlocal before_dispatch, dispatch_committed, standalone
                try:
                    self._check_native_paper_entry(request, paper_entry_risk, client, contract, native_order)
                except RuntimeError as exc:
                    before_dispatch = str(exc)
                    raise
                # This durable local preparation precedes the only native send.
                # Any failure after this point remains uncertain.
                dispatch_committed = True
                if retain_standalone:
                    standalone = self._commit_native_entry_dispatch(
                        request, client, order_id, contract, native_order, prepared_dispatch)
                    self._check_native_paper_entry(request, paper_entry_risk, client, contract, native_order)
                if consume_release is not None:
                    consume_release()

        elif retain_standalone:
            standalone = self._retain_native_request(request)
        try:
            if paper_entry:
                result = self._provider.place_order(request, entry_admission=(prepare, commit))
            else:
                result = self._provider.place_order(request)
        except Exception as exc:
            if context:
                plan.orders[request.client_order_id]["submission_uncertain_at"] = datetime.now(timezone.utc).isoformat()
                manager._save_relationship_state()
            elif standalone is not None or dispatch_committed:
                self._failsafe_block_new_entries = True
            else:
                self._release_strategy_allocation_for_order(request, reason="ENTRY_SUBMISSION_FAILURE")
                self._release_capital_for_order(request, reason="ENTRY_SUBMISSION_FAILURE")
            return ExecutionResult(
                symbol=request.symbol,
                trader_type=request.trader_type or "UNKNOWN",
                attempted=False,
                status="SUBMISSION_UNKNOWN" if context or standalone is not None or dispatch_committed else "FAILED",
                relationship_context=request.relationship_context,
                rationale=f"ENTRY_SUBMISSION_FAILURE:{exc}",
                direction=request.direction,
                quantity=request.quantity,
                stop_loss_price=request.stop_loss_price,
                take_profit_price=request.take_profit_price,
                requested_quantity=request.quantity,
                filled_quantity=0,
                remaining_quantity=request.quantity,
                fill_status="NONE",
                note="ENTRY_SUBMISSION_FAILURE",
                rejection_reason="ENTRY_SUBMISSION_FAILURE",
                attempt_number=request.attempt_number,
                client_order_id=request.client_order_id,
            )
        if paper_entry and not dispatch_committed:
            reason = before_dispatch or result.rejection_reason or result.rationale or "PAPER_FINAL_ADMISSION_UNAVAILABLE"
            self._release_strategy_allocation_for_order(request, reason=reason)
            self._release_capital_for_order(request, reason=reason)
            if context:
                manager.on_relationship_order_update(relationship_id=plan.relationship_id, order_id=request.client_order_id,
                    cumulative_quantity=0, average_price=None, terminal=True, status="PRE_DISPATCH_BLOCKED")
            return self._blocked_execution_from_request(request, rationale=reason)
        if paper_entry and retain_standalone and standalone is None:
            # The callback attempted to retain the request before submitting.
            # Persistence failure is quarantined by the same native owner.
            self._failsafe_block_new_entries = True
            return self._blocked_execution_from_request(request, rationale="NATIVE_ORDER_RECOVERY_OR_STORAGE_BLOCKED")
        if standalone is not None:
            native = getattr(result, "ibkr_order_id", None)
            if native is not None:
                if isinstance(native, bool) or not str(native).isdigit() or int(native) <= 0:
                    self._native_quarantined = True
                    raise ValueError("NATIVE_ORDER_ID_INVALID")
                native = str(native)
                allocated = standalone.get("allocated_native_order_id")
                if allocated is not None and native != allocated:
                    self._quarantine_native_update(standalone, {"orderId": native})
                    raise ValueError("NATIVE_ORDER_ALLOCATION_CONFLICT")
                if any(o is not standalone and o.get("broker_order_id") == native for o in self._native_orders.values()):
                    self._native_quarantined = True
                    raise ValueError("NATIVE_ORDER_ID_CONFLICT")
                standalone["broker_order_id"] = native
            if not standalone.get("broker_order_id"):
                self._failsafe_block_new_entries = True
            standalone["last_response"] = {"status": str(result.status), "filled": result.filled_quantity, "remaining": result.remaining_quantity}
            if paper_entry:
                standalone["last_response"]["acknowledged"] = self.submission_confirmed(result)
            self._save_native_orders()  # Failure retains pre-dispatch uncertainty.
            if paper_entry:
                # The route response can report a synchronous fill. Account
                # ownership still requires the attributable native callback.
                result.filled_quantity = 0
                result.remaining_quantity = request.quantity
                result.fill_status = "NONE"
                result.average_fill_price = None
                result.entry_price = None
        from src.brokers.sim_broker import SimBroker
        deterministic_result = (isinstance(self._provider, PaperExecutionProvider)
            and isinstance(self._provider.broker, SimBroker)
            and str(result.status).upper() in {"SIMULATED", "NOT_FILLED", "EXPIRED", "REJECTED", "BLOCKED", "FAILED", "RETRY_SCHEDULED"})
        if context and not deterministic_result and not getattr(result, "ibkr_order_id", None) and str(result.status).upper() in {"FAILED", "BLOCKED", "EXPIRED", "RETRY_SCHEDULED"}:
            order = plan.orders[request.client_order_id]
            order["submission_uncertain_at"] = datetime.now(timezone.utc).isoformat()
            order["provider_status"] = result.status
            manager._save_relationship_state()
            result.status = "SUBMISSION_UNKNOWN"
            self._record_fill_and_position(request, result)
            return result
        self._execution_log(
            "SUBMIT_RESULT",
            symbol=request.symbol,
            strategy_id=request.strategy_name,
            run_mode=self.run_mode.value,
            side=request.direction,
            qty=request.quantity,
            broker_order_id=getattr(result, "client_order_id", None) or request.client_order_id,
            status=getattr(result, "status", None),
            reason=getattr(result, "rejection_reason", None) or getattr(result, "rationale", None),
        )
        print(
            "[EXECUTION][SUBMIT_RESULT] "
            f"symbol={request.symbol} order_id={getattr(result, 'ibkr_order_id', None)} "
            f"status={getattr(result, 'status', None)}"
        )
        result = self._confirm_broker_ack(request, result)
        if context and str(result.status).upper() == "SUBMISSION_UNKNOWN":
            order = plan.orders[request.client_order_id]
            order["submission_uncertain_at"] = datetime.now(timezone.utc).isoformat()
            manager._save_relationship_state()
        if self.submission_confirmed(result):
            print(f"[ORDER_SUBMITTED] symbol={request.symbol} qty={request.quantity} type={request.order_type}")
            print(f"[EXECUTION] SUBMITTED symbol={request.symbol} qty={request.quantity} "
                  f"order_id={result.ibkr_order_id}")
            if str(request.direction).upper() == "SELL":
                print(f"[EXIT][SUBMIT] symbol={request.symbol} qty={request.quantity} "
                      f"broker_order_id={result.ibkr_order_id}")
        self._log_ibkr_status(request, result)
        if standalone is None:
            self._record_fill_and_position(request, result)
        self._run_live_probe_exit_if_needed(request, result)
        if not paper_entry:
            self._validate_trace_integrity(request.client_order_id)
        if not self._provider.is_live():
            print(
                f"[EXECUTION] {self.run_mode.value} mode active — "
                f"provider={self._provider.name()} deterministic flow."
            )
        else:
            print("[EXECUTION] LIVE broker order routed.")
        retry_enqueued = self._schedule_retry(request, result)
        if context and deterministic_result and not retry_enqueued:
            result.relationship_context = {**context, "deterministic_attempt_terminal": True}
        self._release_capital_for_terminal_result(
            request,
            result,
            retry_enqueued=retry_enqueued,
        )
        self._release_strategy_allocation_for_terminal_result(
            request,
            result,
            retry_enqueued=retry_enqueued,
        )
        self._run_protection_reconciliation(reason="post_order_route")
        return result

    def _validate_required_order_fields(
        self, risk_decision: RiskDecision, request: BrokerOrderRequest
    ) -> Optional[ExecutionResult]:
        entry_price = getattr(risk_decision, "entry_price", None)
        quantity = getattr(request, "quantity", None)
        side = getattr(request, "direction", None)
        if entry_price is None or quantity is None or side is None:
            print(
                "[EXECUTION][BLOCK] "
                f"symbol={request.symbol} reason=invalid_order_fields "
                f"entry_price={entry_price} quantity={quantity} side={side}"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="invalid_order_fields",
            )
        stop_loss_price = getattr(request, "stop_loss_price", None)
        side_upper = str(side).upper()
        if self.run_mode in {RunMode.PAPER, RunMode.LIVE} and side_upper in {"LONG", "BUY"} and stop_loss_price is None:
            print(
                "[EXECUTION][BLOCK] "
                f"symbol={request.symbol} trader_type={request.trader_type} reason=missing_stop_loss_price"
            )
            return self._blocked_execution_from_risk_decision(
                risk_decision,
                rationale="MISSING_STOP_LOSS_PRICE",
            )
        if self.run_mode in {RunMode.PAPER, RunMode.LIVE} and side_upper in {"LONG", "BUY"} and stop_loss_price is not None:
            try:
                validate_stop_price(
                    side=side_upper,
                    stop_price=float(stop_loss_price),
                    entry_price=float(entry_price),
                )
            except StopAuthorityError as exc:
                print(
                    "[EXECUTION][BLOCK] "
                    f"symbol={request.symbol} trader_type={request.trader_type} reason={exc.reason_code}"
                )
                return self._blocked_execution_from_risk_decision(
                    risk_decision,
                    rationale=exc.reason_code,
                )
        return None

    def _confirm_broker_ack(
        self, request: BrokerOrderRequest, result: ExecutionResult
    ) -> ExecutionResult:
        if not self._provider.is_live():
            return result
        ibkr_order_id = getattr(result, "ibkr_order_id", None)
        status_raw = str(getattr(result, "status", "") or "")
        status_upper = status_raw.upper()
        if status_upper in {"REJECTED", "CANCELLED", "CANCELED", "INACTIVE"}:
            # Definitive terminal status needs no positive submission ack;
            # preserve relationship identity for terminal result processing.
            return result
        if ibkr_order_id is None or status_raw not in self.VALID_IBKR_STATUSES:
            # Missing/unsupported acknowledgement evidence is not a terminal
            # broker rejection. Keep identity and exposure until reconciliation.
            self.execution_integrity_flag = True
            result.status = "SUBMISSION_UNKNOWN"
            return result

        broker_status = "Submitted"
        if status_upper in {"FILLED"} or getattr(result, "filled_quantity", 0) > 0:
            broker_status = "Filled"
        print(
            f"[IBKR][ORDER_ACK] order_id={ibkr_order_id} status={broker_status} "
            f"symbol={request.symbol}"
        )
        print(f"[ORDER][ACK] order_id={ibkr_order_id} status={broker_status}")
        print(f"[EXECUTION][ORDER_TRACK] order_id={ibkr_order_id} status={broker_status}")
        self._execution_log(
            "ORDER_STATUS",
            symbol=request.symbol,
            strategy_id=request.strategy_name,
            run_mode=self.run_mode.value,
            side=request.direction,
            qty=request.quantity,
            broker_order_id=ibkr_order_id,
            status=broker_status,
        )
        self._record_order_stage(request.client_order_id, "ACK")
        return result

    def _owner_effect_binding(self, request, result, owner: str, effect: str, delta: int, price: float) -> dict | None:
        manager = getattr(self, "relationship_manager", None)
        context = request.relationship_context or {}
        plan = manager._relationship_plans.get(context.get("relationship_id")) if manager else None
        owned = plan.orders.get(request.client_order_id) if plan else None
        if not owned or owned.get("owner_effect_version") is None:
            return None
        if type(owned.get("owner_effect_version")) is not int or owned["owner_effect_version"] != 1:
            raise ValueError("OWNER_EFFECT_VERSION_INVALID")
        binding = {"version": 1, "mode": self.run_mode.value, "security_id": plan.security_id,
            "symbol": plan.symbol, "relationship_id": plan.relationship_id, "decision_id": owned.get("decision_id"),
            "order_id": request.client_order_id, "native_order_id": str(owned.get("broker_order_id") or ""),
            "owner": owner, "effect": effect, "cumulative_quantity": int(result.filled_quantity),
            "delta_quantity": delta, "average_price": float(result.average_fill_price or result.entry_price or 0), "delta_price": price}
        self._storage_engine._owner_effect_record(binding, phase="PREPARED")
        return binding

    def _qualified_initial_stop(self, request):
        return (
            self.paper_entry_capital_required
            and request.setup_family_id in (
                "ABCD", "MICRO_PULLBACK", "HOD_BREAK", "FIRST_PULLBACK", "KEY_LEVEL_BREAK",
                "OPENING_RANGE_BREAKOUT", "OPENING_DRIVE", "CONSOLIDATION_BREAKOUT", "FLAT_TOP_BREAKOUT",
                "CUP_HANDLE", "EMA_PULLBACK", "VWAP_PULLBACK", "TREND_CONTINUATION_STAIR_STEP",
                "PREMARKET_HIGH_BREAK", "BULL_FLAG", "VWAP_RECLAIM_CONTINUATION",
            )
            and request.quantity == 1
            and not request.relationship_context
            and not request.selected_stop_units
        )

    def _record_abcd_initial_stop_identity(self, parent, stop, inventory, original_scope):
        # Record original broker evidence only. This evidence never adopts a
        # position or grants authority to modify an order on restart.
        if (parent["request"].get("setup_family_id") != "ABCD"
                or original_scope is None or original_scope is not self._native_scope):
            return
        account, client, _ = original_scope
        observed_at = datetime.now(timezone.utc)
        identity = (parent["native_client_id"], parent["native_connection_epoch"],
                    parent.get("native_account_scope_generation"))
        perm_id = stop.metadata.get("perm_id")
        if (type(perm_id) is not int or not 0 < perm_id < 2**63 - 1
                or type(stop.metadata.get("client_id")) is not int
                or any(type(value) is not int or value < 0 for value in identity)
                or identity[0] == 0 or account != parent["account"]
                or client is not self._native_callback_client()
                or self._native_position_scope_identity != identity
                or client.account_capital_scope(account) != identity
                or not self._paper_order_scope_fresh(original_scope, observed_at)
                or sum(row.metadata.get("perm_id") == perm_id for row in inventory) != 1):
            return
        parent.setdefault("pending_initial_stop_identity", {
            "perm_id": perm_id,
            "order_id": stop.order_id,
            "parent_order_id": stop.parent_order_id,
            "account": account,
            "client_id": identity[0],
            "con_id": stop.metadata["con_id"],
            "order_ref": stop.metadata["order_ref"],
            "quantity": 1,
            "stop_price": float(stop.metadata["stop_price"]),
        })

    def _submit_qualified_initial_stop(self, parent, **stop_request):
        client = self._native_callback_client()
        scope = self._native_scope
        con_id = parent.get("security_id")
        family = parent["request"]["setup_family_id"]
        if (scope is None or scope[1] is not client or scope[0] != parent.get("account")
                or type(con_id) is not int or con_id <= 0 or client is None):
            raise RuntimeError(f"{family}_INITIAL_STOP_SCOPE_UNAVAILABLE")
        account = scope[0]
        parent_key = parent["request"]["client_order_id"]
        parent_id = int(parent["broker_order_id"])
        stop_price = parent["request"]["stop_loss_price"]

        def authorize(dispatch_client, _, contract, native_order):
            exposure = self.position_records.get(parent_key, {})
            if (dispatch_client is not client or self._native_callback_client() is not client
                    or self._native_scope != scope or self._native_orders.get(parent_key) is not parent
                    or parent.get("quarantine") or self._native_quarantined
                    or parent.get("account") != account or parent.get("security_id") != con_id
                    or parent.get("side") not in {"LONG", "BUY"}
                    or exposure.get("filled_qty") != 1
                    or int(parent["broker_order_id"]) != parent_id
                    or parent["request"]["stop_loss_price"] != stop_price
                    or client.account_capital_scope(account) != (
                        parent.get("native_client_id"), parent.get("native_connection_epoch"),
                        parent.get("native_account_scope_generation"))
                    or contract.conId != con_id or contract.symbol != parent["symbol"]
                    or contract.secType != "STK" or contract.currency != "USD"
                    or native_order.account not in ("", account)
                    or native_order.orderRef != "PROTECT|" + parent_key
                    or native_order.parentId != parent_id
                    or native_order.action != "SELL" or native_order.totalQuantity != 1
                    or native_order.orderType != "STP" or native_order.auxPrice != stop_price):
                raise RuntimeError(f"{family}_INITIAL_STOP_BINDING_CHANGED")
            native_order.account = account

        return self._provider.place_stop_order(
            **stop_request, final_entry_admission=authorize, con_id=con_id)

    def _record_fill_and_position(self, request: BrokerOrderRequest, result: ExecutionResult) -> None:
        # The broker callback carries fill facts; protection belongs to the
        # risk-approved request and must survive into recurring management.
        result.stop_loss_price = request.stop_loss_price
        result.take_profit_price = request.take_profit_price
        result.strategy_name = request.strategy_name
        result.setup_family_id = request.setup_family_id
        result.trigger_id = request.trigger_id
        result.target_model = request.target_model
        result.relationship_context = request.relationship_context
        result.client_order_id = request.client_order_id
        context = request.relationship_context or {}
        manager = getattr(self, "relationship_manager", None)
        plan = manager._relationship_plans.get(context.get("relationship_id")) if manager else None
        stored_order = plan.orders.get(request.client_order_id) if plan else None
        if stored_order is not None and getattr(result, "ibkr_order_id", None) is not None:
            if (stored_order.get("owner_effect_version") is not None and stored_order.get("broker_order_id")
                    and str(stored_order["broker_order_id"]) != str(result.ibkr_order_id)):
                raise ValueError("OWNER_EFFECT_NATIVE_ID_CONFLICT")
            stored_order["broker_order_id"] = str(result.ibkr_order_id)
            manager._save_relationship_state()
        filled_quantity = int(getattr(result, "filled_quantity", 0) or 0)
        if filled_quantity <= 0:
            return
        cumulative_quantity = filled_quantity
        previous = self.position_records.get(request.client_order_id, {})
        if not previous and stored_order is not None and stored_order["filled"]:
            previous = {"filled_qty": stored_order["filled"], "entry_price": stored_order["notional"] / stored_order["filled"]}

        native_owned = self._selected_order_records().get(request.client_order_id)
        native_parent, native_life = self._native_protection_owner(native_owned) if native_owned is not None else (None, None)
        if request.relationship_context or native_owned is not None:
            filled_quantity -= int(previous.get("filled_qty", 0))
            if filled_quantity <= 0:
                return
        remaining_quantity = int(getattr(result, "remaining_quantity", 0) or 0)
        fill_track_status = "PARTIAL_FILL" if remaining_quantity > 0 else "Filled"
        ibkr_order_id = getattr(result, "ibkr_order_id", None)
        if ibkr_order_id is not None:
            print(
                "[EXECUTION][ORDER_TRACK] "
                f"order_id={ibkr_order_id} status={fill_track_status} "
                f"filled={filled_quantity} remaining={remaining_quantity}"
            )
        entry_price = getattr(result, "entry_price", None) or getattr(result, "average_fill_price", None)
        direction_upper = str(request.direction).upper()
        fill_price = self._float_or_none(entry_price) or 0.0
        cumulative_price = fill_price
        if (request.relationship_context or native_owned is not None) and int(previous.get("filled_qty", 0)):
            fill_price = (cumulative_quantity * fill_price - int(previous["filled_qty"]) * float(previous["entry_price"])) / filled_quantity
        prospective = bool(stored_order and stored_order.get("owner_effect_version") is not None)
        pending = {"cumulative_quantity": cumulative_quantity, "average_price": float(entry_price or 0), "version": 1}
        if prospective:
            stored_order["owner_effect_pending"] = pending
            manager._save_relationship_state()
        try:
            if direction_upper in {"LONG", "BUY", "SHORT"}:
                self._convert_strategy_allocation_for_fill(request, filled_quantity=filled_quantity, fill_price=fill_price,
                    **({"effect_evidence": self._owner_effect_binding(request, result, "allocation", "CONVERT", filled_quantity, fill_price)} if prospective else {}))
                self._convert_capital_for_fill(request, filled_quantity=filled_quantity, fill_price=fill_price,
                    **({"effect_evidence": self._owner_effect_binding(request, result, "capital", "CONVERT", filled_quantity, fill_price)} if prospective else {}))
            elif direction_upper == "SELL":
                entry_request = plan.orders.get(plan.initial_order_id, {}).get("request", {}) if plan else (native_parent["request"] if native_parent else {})
                owner_strategy = entry_request.get("strategy_name") or request.strategy_name
                release_price = fill_price
                if plan is not None or native_parent is not None:
                    lifecycle = (self.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
                        if plan else native_life)
                    position = manager.snapshot_positions().get(request.symbol)
                    # Exposure is entry cost, not exit proceeds; PnL retains fill_price.
                    release_price = float(lifecycle.avg_fill_price if lifecycle is not None
                                          else position.entry_price if position is not None else 0.0)
                self.strategy_allocation_authority.release_exposure(
                    strategy_id=owner_strategy or "UNKNOWN",
                    quantity=filled_quantity,
                    price=release_price,
                    reason="EXIT_FILL",
                    **({"effect_evidence": self._owner_effect_binding(request, result, "allocation", "RELEASE", filled_quantity, release_price)} if prospective else {}),
                )
                self.capital_authority.release_exposure(
                    symbol=request.symbol,
                    quantity=filled_quantity,
                    price=release_price,
                    strategy_id=owner_strategy,
                    reason="EXIT_FILL",
                    **({"effect_evidence": self._owner_effect_binding(request, result, "capital", "RELEASE", filled_quantity, release_price)} if prospective else {}),
                )
            if prospective:
                stored_order.pop("owner_effect_pending")
                manager._save_relationship_state()
        except BaseException:
            if prospective:
                stored_order["owner_effect_pending"] = pending
                plan.paused = True
                self._mark_capital_recovery_failed("OWNER_EFFECT_EVIDENCE_RECOVERY_REQUIRED")
                # Existing last durable pending record survives even if saving
                # the additional in-memory pause is itself unavailable.
            raise
        print(
            f"[ORDER][FILL] order_id={request.client_order_id} "
            f"symbol={request.symbol} qty={filled_quantity} entry_price={entry_price}"
        )
        self._execution_log(
            "FILL",
            symbol=request.symbol,
            strategy_id=request.strategy_name,
            run_mode=self.run_mode.value,
            side=request.direction,
            qty=filled_quantity,
            entry_price=entry_price,
            broker_order_id=request.client_order_id,
            status=getattr(result, "status", None),
        )
        self._record_order_stage(request.client_order_id, "FILL")
        self.position_records[request.client_order_id] = {
            "trade_id": request.client_order_id,
            "symbol": str(request.symbol).upper(),
            "direction": str(request.direction).upper(),
            "order_type": request.order_type,
            "strategy_name": request.strategy_name,
            "filled_qty": cumulative_quantity,
            "remaining_qty": remaining_quantity,
            "entry_price": cumulative_price,
            "timestamp": time.time(),
        }
        context = request.relationship_context or {}
        manager = getattr(self, "relationship_manager", None)
        plan = manager._relationship_plans.get(context.get("relationship_id")) if manager else None
        protection_id = (plan.protection_trade_id or plan.initial_order_id) if plan else (native_life.trade_id if native_life else request.client_order_id)
        if native_owned is not None and request.selected_stop_units:
            protection_id = native_owned.get("protection_trade_id") or protection_id
        existing_protection = self.post_fill_lifecycle.get_trade(protection_id) if plan or native_owned is not None else None
        if direction_upper in {"LONG", "BUY"} and existing_protection is not None:
            total = existing_protection.filled_qty + filled_quantity
            average = (existing_protection.filled_qty * existing_protection.avg_fill_price + filled_quantity * fill_price) / total
            if plan is not None:
                plan.pending_stop_resize = plan.pending_stop_resize or self.run_mode in {RunMode.PAPER, RunMode.LIVE}
                manager._save_relationship_state()  # dispatch is not quantity confirmation
            protection_result = self.post_fill_lifecycle.update_selected_exposure(
                trade_id=protection_id, filled_qty=total, avg_fill_price=average,
                **({"unit_stop_submitter": lambda trade, leg: self._submit_selected_unit_stop(request.client_order_id, trade, leg)}
                    if request.selected_stop_units else {}))
            protection_id = protection_result.get("reopened_trade_id", protection_id)
            if not protection_result["success"]:
                if plan is not None:
                    plan.pending_stop_resize = True
                    manager._save_relationship_state()
            self._failsafe_block_new_entries = self._failsafe_block_new_entries or bool(plan and plan.pending_stop_resize) or not protection_result["success"]
            self.position_records[request.client_order_id]["lifecycle"] = protection_result
        elif direction_upper in {"LONG", "BUY"}:
            initial_stop_submitter = None
            if native_owned is not None and self._qualified_initial_stop(request):
                from functools import partial

                initial_stop_submitter = partial(self._submit_qualified_initial_stop, native_owned)
            protection_result = self.post_fill_lifecycle.activate_trade_management_after_fill(
                trade_id=protection_id,
                symbol=request.symbol,
                side=request.direction,
                filled_qty=filled_quantity,
                avg_fill_price=float(entry_price or 0.0),
                strategy_id=request.strategy_name or "UNKNOWN",
                intended_qty=request.quantity,
                session_label=self.run_mode.value,
                stop_loss_price=request.stop_loss_price,
                take_profit_price=request.take_profit_price,
                preserve_selected_protection="ROSS" in str(request.strategy_name or "").upper(),
                target_model=request.target_model,
                entry_broker_order_id=str(ibkr_order_id) if ibkr_order_id is not None else None,
                **({"initial_stop_submitter": initial_stop_submitter} if initial_stop_submitter else {}),
                **({"selected_stop_units": True,
                    "unit_stop_submitter": lambda trade, leg: self._submit_selected_unit_stop(request.client_order_id, trade, leg)}
                    if request.selected_stop_units else {}),
            )
            self.position_records[request.client_order_id]["lifecycle"] = protection_result
            if (plan is not None or native_owned is not None) and not protection_result["success"]:
                self._failsafe_block_new_entries = True
        if direction_upper == "SELL" and native_parent is not None:
            applied = self.post_fill_lifecycle.record_exit_fill(trade_id=protection_id, fill_price=fill_price,
                fill_time=datetime.now(timezone.utc).isoformat(), actual_qty=filled_quantity,
                exit_order_id=str(ibkr_order_id), reason=(("OWNED_UNIT_CLOSE_AFTER_PROFIT_REQUEST"
                    if native_owned.get("close_role") == "REDUCTION" else "OWNED_UNIT_CLOSE_AFTER_FAILURE_REQUEST")
                    if existing_protection.selected_stop_units and native_owned.get("unit_amendment") else
                    (native_parent["pmh_failure_exit"]["profile"].removesuffix("_V1"))
                    if (native_parent.get("pmh_failure_exit") or {}).get("status") == "MKT"
                    else ("OWNED_CLOSE_AFTER_PMH_REQUEST" if native_parent["request"].get("setup_family_id") == "PREMARKET_HIGH_BREAK"
                        else "OWNED_CLOSE_AFTER_FAILURE_REQUEST") if native_parent.get("pmh_failure_exit") else "STOP_LOSS"))
            if not applied.get("success"):
                native_owned["lifecycle_application_rejected"] = applied
                raise RuntimeError("NATIVE_PROTECTION_EXIT_APPLICATION_REJECTED")
            leg = (self.post_fill_lifecycle.selected_unit_leg(existing_protection, broker_order_id=ibkr_order_id)
                if existing_protection.selected_stop_units else existing_protection.stop)
            leg.status = str(result.status)
        if direction_upper == "SELL" and plan is not None and native_parent is None and existing_protection is not None:
            exit_application = self.post_fill_lifecycle.record_exit_fill(trade_id=protection_id, fill_price=fill_price,
                fill_time=datetime.now(timezone.utc).isoformat(), actual_qty=filled_quantity,
                exit_order_id=request.client_order_id,
                reason="STOP_LOSS" if context.get("protective_stop_fill") else "relationship_reduction")
            if not exit_application.get("success"):
                # Retain authoritative per-order facts and the existing recovery
                # latch; no invented short projection, rollback or automatic replay.
                stored_order["lifecycle_application_rejected"] = {
                    "error": exit_application.get("error", "UNKNOWN"),
                    "cumulative_quantity": cumulative_quantity, "average_price": float(entry_price or 0),
                }
                plan.paused = True
                plan.reconciled = False
                manager._save_relationship_state()
                self._mark_capital_recovery_failed("RELATIONSHIP_EXIT_APPLICATION_REJECTED")
            if context.get("protective_stop_fill"):
                # This stop is already executing; do not resize/cancel its own fill.
                existing_protection.stop.status = str(result.status)
                if existing_protection.filled_qty == 0:
                    plan.pending_stop_resize = False
            elif existing_protection.filled_qty > 0:
                plan.pending_stop_resize = plan.pending_stop_resize or self.run_mode in {RunMode.PAPER, RunMode.LIVE}
                manager._save_relationship_state()
                resized = self.post_fill_lifecycle.update_selected_exposure(trade_id=protection_id,
                    filled_qty=existing_protection.filled_qty, avg_fill_price=existing_protection.avg_fill_price)
                if not resized["success"]:
                    plan.pending_stop_resize = True
                    manager._save_relationship_state()
                self._failsafe_block_new_entries = self._failsafe_block_new_entries or plan.pending_stop_resize or not resized["success"]
            elif existing_protection.stop and existing_protection.stop.broker_order_id and self._provider is not None:
                plan.pending_stop_resize = False
                plan.pending_stop_cancel = str(existing_protection.stop.broker_order_id)
                manager._save_relationship_state()
                try:
                    cancelled = self._provider.cancel_order(broker_order_id=plan.pending_stop_cancel)
                    existing_protection.stop.status = str(cancelled.get("status") or "UNKNOWN")
                except Exception:
                    existing_protection.stop.status = "CANCEL_UNCONFIRMED"
                    existing_protection.failure_flags.append("STOP_CANCEL_UNCONFIRMED")
                    self._failsafe_block_new_entries = True
                # Cleanup failure must never discard a confirmed exit fill.


        if plan is not None or native_owned is not None:
            # One registry projection from confirmed aggregate protection. Broker
            # adapters deliberately do not independently register these fills.
            from src.core.active_trade_registry import ActiveTrade
            protected = self.post_fill_lifecycle.get_trade(protection_id)
            if plan is not None and protected is not None and protected.stop is not None:
                plan.protection_trade_id = protection_id
                plan.protection_broker_order_id = str(protected.stop.broker_order_id or "") or None
                manager._save_relationship_state()
            initial_request = plan.orders[plan.initial_order_id].get("request", {}) if plan else (native_parent["request"] if native_parent else asdict(request))
            trader_type = initial_request.get("trader_type") or request.trader_type or "UNKNOWN"
            registered = self.trade_registry.get_trade(request.symbol, trader_type)
            if registered is None:
                candidates = [t for t in self.trade_registry.snapshot() if t.symbol == request.symbol
                              and ("ROSS" in t.strategy_name.upper() or t.strategy_name == "RECOVERY")]
                if len(candidates) == 1:
                    registered = candidates[0]
                    trader_type = registered.trader_type
                elif candidates:
                    self._failsafe_block_new_entries = True
                    if plan is not None:
                        plan.paused = True
                        manager._save_relationship_state()
                    else:
                        self._native_quarantined = True
                    return
            if protected is not None and protected.filled_qty > 0:
                if registered is None:
                    self.trade_registry.register_trade(ActiveTrade(symbol=request.symbol, trader_type=trader_type,
                        entry_tick=request.created_tick or 0, entry_price=protected.avg_fill_price,
                        direction="LONG", quantity=protected.filled_qty, strategy_name=protected.strategy_id,
                        stop_loss_price=protected.stop.trigger_price if protected.stop else request.stop_loss_price))
                else:
                    registered.quantity = protected.filled_qty
                    registered.entry_price = protected.avg_fill_price
                    registered.take_profit_price = None
            elif registered is not None:
                self.trade_registry.unregister_trade(request.symbol, trader_type)

        if direction_upper in {"SHORT", "SELL"}:
            print(
                f"[ORDER][EXIT] order_id={request.client_order_id} symbol={request.symbol} qty={filled_quantity}"
            )
            print(
                f"[EXIT][FILL] symbol={request.symbol} qty={filled_quantity} "
                f"order_id={request.client_order_id}"
            )
            if remaining_quantity <= 0:
                print(
                    f"[EXIT][COMPLETE] symbol={request.symbol} qty={filled_quantity} "
                    f"order_id={request.client_order_id}"
                )
            self._record_order_stage(request.client_order_id, "EXIT")

    def _retain_relationship_stop_fill(self, plan, reader) -> None:
        """Project known protection callbacks into the existing cumulative fill route."""
        broker_id = plan.protection_broker_order_id
        if not broker_id:
            return
        lifecycle = self.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
        if lifecycle is not None and lifecycle.selected_stop_units:
            return  # Existing unit records already own these callbacks exactly once.
        facts = reader(broker_id)
        if not facts:
            return
        order_id = f"{plan.relationship_id}:stop:{broker_id}"
        lifecycle = self.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
        stop = lifecycle.stop if lifecycle is not None else None
        retained = plan.orders.get(order_id, {})
        bound = max(int(retained.get("requested", 0)),
                    int(stop.quantity) if stop and str(stop.broker_order_id) == str(broker_id) else 0)
        try:
            quantities = (facts["filled"], facts["remaining"])
            if any(isinstance(value, bool) or not math.isfinite(float(value))
                   or float(value) != int(value) for value in quantities):
                raise ValueError
            filled, remaining = (int(value) for value in quantities)
            if filled < 0 or remaining < 0 or bound <= 0 or filled + remaining > bound:
                raise ValueError
            if filled == 0:
                return
            if (isinstance(facts.get("avgFillPrice"), bool)
                    or str(facts.get("status") or "").upper() not in self.VALID_CACHED_IBKR_STATUSES):
                raise ValueError
            price = self._float_or_none(facts.get("avgFillPrice"))
            if price is None or not math.isfinite(price) or price <= 0:
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("CACHED_PROTECTION_UPDATE_INVALID") from None
        original = plan.orders[plan.initial_order_id]
        version = original.get("owner_effect_version")
        if version is not None and (type(version) is not int or version != 1):
            raise ValueError("OWNER_EFFECT_VERSION_INVALID")
        if order_id not in plan.orders:
            from dataclasses import asdict
            initial = plan.orders[plan.initial_order_id].get("request", {})
            context = {"relationship_id": plan.relationship_id, "action": "EXIT", "protective_stop_fill": True}
            request = BrokerOrderRequest(client_order_id=order_id, symbol=plan.symbol, direction="SELL",
                quantity=bound, order_type="STP", trader_type=initial.get("trader_type"),
                strategy_name=initial.get("strategy_name"), relationship_context=context)
            plan.orders[order_id] = {"action": "EXIT", "requested": bound,
                "filled": 0, "notional": 0.0, "terminal": False,
                "broker_order_id": str(broker_id), "request": asdict(request)}
            original = plan.orders[plan.initial_order_id]
            if original.get("owner_effect_version") == 1:
                plan.orders[order_id]["owner_effect_version"] = 1
                plan.orders[order_id]["decision_id"] = original.get("decision_id")
        else:
            # A still-working stop may have been resized for confirmed additions.
            order = plan.orders[order_id]
            order["requested"] = max(order["requested"], filled + remaining)
        self.relationship_manager._save_relationship_state()

    def _native_feedback_orders(self):
        # Existing native/relationship order ownership, never another ledger.
        manager = getattr(self, "relationship_manager", None)
        return ([(None, oid, order) for oid, order in getattr(self, "_native_orders", {}).items()]
            + [(plan, oid, order) for plan in getattr(manager, "_relationship_plans", {}).values()
               for oid, order in plan.orders.items()])

    def _native_feedback_blocks_new_entries(self):
        try:
            if any(
                order.get("status") == "DISPATCH_UNCERTAIN"
                and order.get("last_response", {}).get("acknowledged") is False
                for order in self._native_orders.values()
            ):
                return True
            progress = [row for _,_,order in self._native_feedback_orders()
                for row in order.get("canonical_feedback", [])]
            if any(row.get("state") != "COMPLETE" for row in progress):
                return True
            lifecycle = getattr(self, "_trade_lifecycle_engine", None)
            getter = getattr(lifecycle, "native_feedback_snapshot", None)
            if callable(getter):
                snapshot = getter()
                if not bool(snapshot["required"]):
                    return False
                if not bool(snapshot["available"]):
                    return True
                fee_reader = getattr(lifecycle, "native_fee_feedback_snapshot", None)
                if callable(fee_reader):
                    fee_state = fee_reader(now=datetime.now(timezone.utc),
                        max_age_seconds=get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS"))
                    if fee_state.get("required"):
                        if fee_state.get("available") is not True:
                            return True
                        fee_client = self._native_callback_client()
                        if fee_client is None or fee_reader(now=datetime.now(timezone.utc),
                                max_age_seconds=get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS"),
                                expected_source_client=fee_client).get("available") is not True:
                            return True
                if bool(get_config("DAILY_RISK_INCLUDE_UNREALIZED")):
                    reader = getattr(lifecycle, "native_valuation_snapshot", None)
                    checked_at = datetime.now(timezone.utc)
                    valuation = (reader(now=checked_at,
                        max_age_seconds=get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS"))
                        if callable(reader) else None)
                    if not isinstance(valuation, dict) or valuation.get("available") is not True:
                        return True
                    marks = valuation.get("marks")
                    if not isinstance(marks, list):
                        return True
                    if marks:
                        client = self._native_callback_client()
                        scope = self._native_scope
                        if (scope is None or scope[1] is not client or client is None
                                or not client.isConnected() or client._stop_event.is_set()
                                or type(client.client_id) is not int
                                or type(client._position_connection_epoch) is not int
                                or not 0 <= (checked_at - scope[2]).total_seconds()
                                    <= get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS")):
                            return True
                        if any(mark.get("account") != scope[0]
                                or mark.get("client_id") != client.client_id
                                or mark.get("connection_epoch") != client._position_connection_epoch
                                for mark in marks):
                            return True
                        if reader(now=datetime.now(timezone.utc),
                                max_age_seconds=get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS"),
                                expected_source_client=client).get("available") is not True:
                            return True
                    return False
                return False
            return bool(progress)  # A completed marker cannot replace its required owner.
        except Exception:
            return True  # Malformed/unavailable required progress is not accounting zero.

    def native_roundtrip_fee_candidates(self):
        """Read complete standalone round trips; never query or persist here.

        Flat ownership alone cannot terminalize an unfinished entry. Every
        associated native leg and every actual execution must already belong to
        completed financial accounting before an auxiliary fee attempt is eligible.
        """
        from decimal import Decimal
        from datetime import datetime as datetime_type
        candidates = {}
        lifecycle = getattr(self, "_trade_lifecycle_engine", None)
        if not getattr(self, "_native_orders", None):
            return candidates
        try:
            client = self._native_callback_client()
        except AttributeError:
            return candidates
        if lifecycle is None or client is None or getattr(self, "_native_quarantined", False):
            return candidates
        snapshot = lifecycle.native_feedback_snapshot()
        if snapshot.get("available") is not True:
            return candidates
        fee_reader = getattr(client, "cached_native_execution_fees", None)
        if not callable(fee_reader):
            return candidates
        for root_id, root in tuple(getattr(self, "_native_orders", {}).items()):
            request = root.get("request") or {}
            if (root.get("side") not in {"LONG", "BUY"} or root.get("protection_parent_order_id")
                    or request.get("relationship_context") or not root.get("terminal")
                    or root.get("status") != "FILLED"
                    or type(root.get("requested")) is not int or root["requested"] <= 0
                    or type(root.get("filled")) is not int or root["filled"] != root["requested"]
                    or type(request.get("quantity")) is not int or request["quantity"] != root["requested"]):
                continue
            try:
                self._validate_native_binding(root_id, root, {})
                trade = lifecycle.get_trade(root_id)
                life = self.post_fill_lifecycle.get_trade(root.get("protection_trade_id") or root_id)
                if (trade is None or trade.status != "CLOSED" or trade.quantity_open != 0
                        or trade.quantity_closed != root["requested"] or trade.target_price is not None
                        or life is None or life.filled_qty != 0 or life.exited_qty != root["requested"]
                        or life.intended_qty != root["requested"]):
                    continue
                owned = [(oid, order) for oid, order in self._native_orders.items()
                    if oid == root_id or order.get("protection_parent_order_id") == root_id]
                events = [event for event in snapshot["events"] if event["lifecycle_trade_id"] == root_id]
                event_ids = tuple(event["event_id"] for event in events)
                executions = {event["execution_id"]: event for event in events}
                if (not events or len(executions) != len(events)
                        or sum(event["quantity"] for event in events if event["event_type"] == "ENTRY_FILL") != root["requested"]
                        or sum(event["quantity"] for event in events if event["event_type"] != "ENTRY_FILL") != root["requested"]):
                    continue
                views = []
                applied = []
                valid = True
                for order_id, order in owned:
                    self._validate_native_binding(order_id, order, {})
                    if (not order.get("terminal") or order.get("status") != "FILLED"
                            or order.get("quarantine") or order.get("cached_update_in_progress")
                            or type(order.get("filled")) is not int or type(order.get("requested")) is not int
                            or order["requested"] <= 0 or order["filled"] != order["requested"]):
                        valid = False
                        break
                    frames = order.get("canonical_feedback") or []
                    if any(frame.get("state") != "COMPLETE" or frame.get("accounting_complete") is not True
                           for frame in frames):
                        valid = False
                        break
                    applied.extend(exec_id for frame in frames for exec_id in frame["applied_execution_ids"])
                    rows = tuple(fee_reader(int(order["broker_order_id"])))
                    if sum(row["execution"]["shares"] for row in rows) != order["filled"]:
                        valid = False
                        break
                    views.extend(rows)
                if (not valid or len(applied) != len(set(applied)) or set(applied) != set(executions)
                        or len(views) != len(executions)
                        or {row["execution"]["execId"] for row in views} != set(executions)):
                    continue
                currencies = set()
                for row in views:
                    execution = row["execution"]
                    event = executions[execution["execId"]]
                    identity = event["metadata"]["native_identity"]
                    if (row["report_status"] != "BOUND_API_REPORT" or row["net_status"] != "UNAVAILABLE_FOR_NET"
                            or row["conflict"] or row["unavailable_reasons"]
                            or row["amount"] is None or row["amount"] < 0
                            or row["execution_currency"] != row["report_currency"]
                            or execution["account"] != root["account"]
                            or execution["clientId"] != root["native_client_id"]
                            or execution["connection_epoch"] != root["native_connection_epoch"]
                            or execution["conId"] != root.get("security_id")
                            or execution["symbol"] != root["symbol"]
                            or execution["orderId"] != int(identity["native_order_id"])
                            or execution["shares"] != event["quantity"]
                            or execution["price"] != Decimal(str(event["price"]))
                            or execution["timestamp_utc"].isoformat() != event["timestamp"]
                            or execution["side"] != ("BOT" if event["event_type"] == "ENTRY_FILL" else "SLD")):
                        valid = False
                        break
                    if row["amount"] == 0:
                        from src.adapters.brokers.ibkr.ibkr_client import (
                            SDK_COMMISSION_PRESENCE_SOURCE, SDK_COMMISSION_SCHEMA)
                        first = row["first_report"]
                        integer_fields = ("commission_client_object_id", "commission_decoder_object_id",
                            "commission_decoder_thread_id", "commission_decoder_epoch", "commission_decoder_generation")
                        if (first.get("commission_field_present") is not True
                                or first.get("commission_presence_source") != SDK_COMMISSION_PRESENCE_SOURCE
                                or first.get("commission_decoder_schema") != SDK_COMMISSION_SCHEMA
                                or any(type(first.get(name)) is not int or first[name] < (0 if name == "commission_decoder_epoch" else 1)
                                       for name in integer_fields)
                                or first["commission_client_object_id"] != id(client)
                                or first["commission_decoder_object_id"] != id(client.decoder)
                                or first["commission_decoder_thread_id"] != getattr(client._thread, "ident", None)
                                or first["commission_decoder_epoch"] != client._position_connection_epoch
                                or first["commission_decoder_generation"] != 1):
                            valid = False
                            break
                    receipts = [row["first_report"]["received_at"], row["latest_report"]["received_at"]]
                    if any(not isinstance(receipt, datetime_type) or receipt.tzinfo is None
                           or receipt.utcoffset() is None or receipt > datetime.now(timezone.utc)
                           for receipt in receipts):
                        valid = False
                        break
                    currencies.add(row["execution_currency"])
                if not valid or len(currencies) != 1:
                    continue
                candidates[root_id] = {"root_order_id": root_id, "account": root["account"],
                    "decision_id": root["decision_id"], "source_client": client,
                    "basis_event_ids": event_ids, "entry_terminal": root["terminal"],
                    "entry_status": root["status"], "entry_requested_quantity": root["requested"],
                    "entry_filled_quantity": root["filled"], "fee_observations": tuple(views)}
            except (KeyError, TypeError, ValueError, RuntimeError, AttributeError, OverflowError):
                continue  # Before enrollment, unsupported facts retain GROSS.
        return candidates

    def _prepare_native_feedback(self, plan, order_id, order, request, facts, prior, total, previous):
        from decimal import Decimal
        root_id = plan.initial_order_id if plan is not None else order.get("protection_parent_order_id", order_id)
        root = plan.orders[root_id] if plan is not None else self._native_orders[root_id]
        initial = root["request"]
        protection_id = (plan.protection_trade_id or root_id) if plan is not None else root.get("protection_trade_id", root_id)
        life = self.post_fill_lifecycle.get_trade(protection_id)
        entry = str(request.direction).upper() in {"BUY", "LONG"}
        before = int(life.filled_qty) if life is not None else (0 if entry and prior == 0 else None)
        identity = dict(root_order_id=root_id, account=root.get("account"),
            strategy_name=initial.get("strategy_name"), native_order_id=str(order["broker_order_id"]),
            client_id=root.get("native_client_id", root.get("unit_client_id")),
            connection_epoch=root.get("native_connection_epoch", root.get("unit_connection_epoch")),
            symbol=str(initial["symbol"]).upper(), side="LONG")
        if type(root.get("security_id")) is int:
            identity["con_id"] = root["security_id"]
        if plan is not None and str(plan.security_id).startswith("conId:"):
            identity["con_id"] = int(str(plan.security_id).split(":",1)[1])
        feedback_id = f"native-feedback:{order_id}:{prior}:{total}"
        ordinal = 1 + max((r.get("ordinal", 0) for _,_,o in self._native_feedback_orders()
            for r in o.get("canonical_feedback", [])), default=0)
        old_notional = (Decimal(str(previous["entry_price"])) * prior if previous
                        else Decimal(str(order["notional"])))
        target_order_id = (
            getattr(getattr(life, "target", None), "broker_order_id", None)
            if life is not None else None
        )
        exit_leg = (
            "ENTRY" if entry
            else "STOP" if request.order_type == "STP"
            else "TARGET" if target_order_id is not None
            and str(target_order_id) == str(order.get("broker_order_id"))
            else "OTHER"
        )
        row = dict(feedback_id=feedback_id, ordinal=ordinal, state="PENDING", accounting_complete=False,
            prior=prior, total=total, quantity=total-prior,
            prior_notional=str(old_notional),
            notional=str(Decimal(str(facts["avgFillPrice"])) * total-old_notional),
            quantity_before=before, quantity_after=(before+(total-prior)*(1 if entry else -1) if before is not None else None),
            event_type="ENTRY_FILL" if entry else "STOP_EXIT" if request.order_type == "STP" else "PARTIAL_EXIT",
            exit_leg=exit_leg, identity=identity, stop_price=initial.get("stop_loss_price"),
            applied_execution_ids=[], reason="EXECUTION_DETAILS_PENDING")
        order.setdefault("canonical_feedback", []).append(row)
        canonical = getattr(self, "_trade_lifecycle_engine", None)
        require = getattr(canonical, "require_native_feedback", None)
        if callable(require):
            try:
                require(feedback_id, identity)
            except Exception as exc:
                row.update(state="UNCERTAIN", reason=str(exc))
        return row

    @staticmethod
    def _require_execution_permanent_id_match(order, executions):
        retained = order.get("broker_perm_id")
        if retained is not None and any(row.get("permId") not in (None, retained) for row in executions):
            raise ValueError("NATIVE_CANONICAL_EXECUTION_PERMANENT_ID_CONFLICT")

    @staticmethod
    def _require_execution_account_scope_match(root, client, executions):
        if "native_account_scope_generation" not in root:
            return  # Older owners without a captured account scope are unaffected.
        generation = root["native_account_scope_generation"]
        scope = (root["native_client_id"], root["native_connection_epoch"], generation)
        if (any(type(value) is not int or value < 0 for value in scope)
                or client.account_capital_scope(root["account"]) != scope
                or any(type(row.get("account_scope_generation")) is not int
                       or row["account_scope_generation"] != generation for row in executions)):
            raise ValueError("NATIVE_EXECUTION_ACCOUNT_SCOPE_CONFLICT")

    def _drain_native_canonical_feedback(self):
        from decimal import Decimal
        from src.core.engines.trade_lifecycle_engine import LifecycleEvent
        entries = [(r["ordinal"], plan, order, r) for plan,_,order in self._native_feedback_orders()
            for r in order.get("canonical_feedback", [])
            if r.get("state") != "COMPLETE"]
        if not entries:
            return
        canonical = getattr(self, "_trade_lifecycle_engine", None)
        if canonical is None or not callable(getattr(canonical, "require_native_feedback", None)):
            return  # Durable PENDING and the final entry gate remain closed.
        blocked_roots = set()
        for _, plan, order, row in sorted(entries, key=lambda item:item[0]):
            identity = row["identity"]
            root_id = identity["root_order_id"]
            if root_id in blocked_roots:
                continue
            if row.get("state") != "PENDING" or not row.get("accounting_complete"):
                blocked_roots.add(root_id)
                continue  # No later canonical frame may pass unresolved native progress.
            save = self.relationship_manager._save_relationship_state if plan is not None else self._save_native_orders
            try:
                root = plan.orders[root_id] if plan is not None else self._native_orders[root_id]
                con_id = root.get("security_id")
                if plan is not None and str(plan.security_id).startswith("conId:"):
                    con_id = int(str(plan.security_id).split(":",1)[1])
                if type(con_id) is not int or con_id <= 0:
                    blocked_roots.add(root_id)
                    continue  # Independent protection/security reconciliation is required.
                if identity.get("con_id") not in (None, con_id):
                    raise ValueError("NATIVE_CANONICAL_RETAINED_SECURITY_CONFLICT")
                identity["con_id"] = con_id
                client = self._native_callback_client()
                getter = getattr(client, "cached_native_executions", None)
                if not callable(getter):
                    blocked_roots.add(root_id)
                    continue
                executions = list(getter(int(identity["native_order_id"])))
                history = sorted((r for r in executions if 0 < r["cumQty"] <= row["total"]),
                    key=lambda r:r["cumQty"])
                self._require_execution_permanent_id_match(order, history)
                cursor = 0
                notional = Decimal(0)
                gap = False
                for execution in history:
                    shares, cumulative = execution["shares"], execution["cumQty"]
                    expected_side = {"ENTRY_FILL":"BOT"}.get(row["event_type"], "SLD")
                    if (shares != int(shares) or shares <= 0 or cumulative != int(cumulative)
                            or cumulative-shares < cursor or execution["orderId"] != int(identity["native_order_id"])
                            or execution["account"] != identity["account"]
                            or execution["clientId"] != identity["client_id"]
                            or execution["connection_epoch"] != identity["connection_epoch"]
                            or execution["symbol"].upper() != identity["symbol"]
                            or execution["side"] != expected_side
                            or (identity.get("con_id") is not None and execution["conId"] != identity["con_id"])
                            or execution["timestamp_utc"] > datetime.now(timezone.utc)):
                        raise ValueError("NATIVE_CANONICAL_EXECUTION_BINDING_INVALID")
                    if cumulative-shares > cursor:
                        gap = True
                        break  # Missing earlier execDetails is ordinary callback ordering.
                    cursor = int(cumulative)
                    notional += execution["price"] * int(shares)
                    # The API reports average prices as IEEE754 doubles. Compare
                    # in that domain; actual per-execution prices remain the
                    # canonical accounting facts. No arbitrary price tolerance.
                    if float(execution["avgPrice"]) != float(notional / cursor):
                        raise ValueError("NATIVE_CANONICAL_CUMULATIVE_PRICE_CONFLICT")
                if gap or cursor != row["total"]:
                    blocked_roots.add(root_id)
                    continue  # Normal orderStatus-before-execDetails ordering.
                reported_notional = Decimal(row["prior_notional"]) + Decimal(row["notional"])
                if float(notional / cursor) != float(reported_notional / cursor):
                    raise ValueError("NATIVE_CANONICAL_EXECUTION_NOTIONAL_CONFLICT")
                relevant = [r for r in history if row["prior"] < r["cumQty"]]
                if not relevant or relevant[0]["cumQty"]-relevant[0]["shares"] != row["prior"]:
                    raise ValueError("NATIVE_CANONICAL_EXECUTION_DELTA_BOUNDARY_CONFLICT")
                if row["quantity_before"] is None:
                    raise ValueError("NATIVE_CANONICAL_PRIOR_QUANTITY_UNAVAILABLE")
                self._require_execution_account_scope_match(root, client, history)
                row.update(state="IN_PROGRESS", reason=None)
                save()  # Separate durable native boundary, not a cross-owner transaction.
                before = row["quantity_before"]
                for execution in relevant:
                    event_identity = dict(identity, con_id=execution["conId"])
                    metadata = {"feedback_id": row["feedback_id"]}
                    if row["event_type"] != "ENTRY_FILL":
                        metadata["exit_leg"] = row.get("exit_leg", "OTHER")
                    if order.get("broker_perm_id") is not None and execution.get("permId") == order["broker_perm_id"]:
                        metadata["broker_perm_id"] = execution["permId"]
                    event = LifecycleEvent(event_id=f"{row['feedback_id']}:{execution['execId']}",
                        lifecycle_trade_id=root_id, symbol=identity["symbol"], side="LONG",
                        event_type=row["event_type"], quantity=int(execution["shares"]),
                        price=float(execution["price"]), timestamp=execution["timestamp_utc"].isoformat(),
                        order_id=identity["native_order_id"], execution_id=execution["execId"],
                        source="native_cached_fill", metadata=metadata)
                    trade = canonical.apply_event(event, strategy_name=identity["strategy_name"],
                        stop_price=row["stop_price"], strict=True, native_identity=event_identity, expected_quantity=before)
                    after = before + event.quantity * (1 if row["event_type"] == "ENTRY_FILL" else -1)
                    if trade is None or trade.lifecycle_trade_id != root_id or trade.quantity_open != after:
                        raise RuntimeError("NATIVE_CANONICAL_PROJECTION_UNVERIFIED")
                    row["applied_execution_ids"].append(execution["execId"])
                    before = after
                    save()
                if before != row["quantity_after"]:
                    raise RuntimeError("NATIVE_CANONICAL_FINAL_QUANTITY_CONFLICT")
                canonical.complete_native_feedback(row["feedback_id"])
                row.update(state="COMPLETE", reason=None)
                save()
            except Exception as exc:
                # Canonical-only uncertainty vetoes ENTRIES. Correctly bound
                # factual fill/protection accounting continues through its owner.
                row.update(state="UNCERTAIN", reason=f"{type(exc).__name__}:{exc}")
                canonical.mark_native_feedback_uncertain(row["feedback_id"], row["reason"])
                save()  # If THIS fails, existing native storage quarantine applies.
                blocked_roots.add(root_id)

    def _consume_cached_order(self, plan, order_id, order, facts, result_processor):
        manager = getattr(self, "relationship_manager", None)
        save = manager._save_relationship_state if plan is not None else self._save_native_orders
        retained_perm_id = order.get("broker_perm_id")
        protection_root = order.get("protection_parent_order_id")
        if retained_perm_id is not None and protection_root:
            # An order ID is client-scoped. An absent permId cannot make a
            # same-number status from another client or parent ours.
            owners = self._native_orders if plan is None else plan.orders
            parent = owners.get(protection_root, {})
            scope = (facts.get("status_client_id"), facts.get("status_connection_epoch"),
                     facts.get("status_account_generation"))
            parent_id = facts.get("status_parent_id")
            if (any(type(value) is not int or value < 0 for value in scope) or scope[0] == 0
                    or type(parent_id) is not int or parent_id <= 0
                    or str(parent_id) != str(parent.get("broker_order_id"))
                    or scope != (parent.get("native_client_id"), parent.get("native_connection_epoch"),
                                 parent.get("native_account_scope_generation"))):
                raise ValueError("NATIVE_CACHED_STOP_STATUS_OWNER_CONFLICT")
        status_perm_id = facts.get("status_perm_id")
        if retained_perm_id is not None and (
                facts.get("status_perm_id_conflict") is True or
                (status_perm_id is not None and
                 (type(status_perm_id) is not int or status_perm_id != retained_perm_id))):
            raise ValueError("NATIVE_CACHED_ORDER_STATUS_PERMANENT_ID_CONFLICT")
        # Validate cumulative native evidence before any accounting or
        # protection side effects. Do not truncate fractional quantities
        # or turn a missing/invalid average price into a zero-price fill.
        try:
            quantities = (facts["filled"], facts["remaining"])
            if any(isinstance(value, bool) or not math.isfinite(float(value))
                   or float(value) != int(value) for value in quantities):
                raise ValueError
            total, remaining = (int(value) for value in quantities)
            previous = self.position_records.get(order_id, {})
            prior = max(int(order["filled"]), int(previous.get("filled_qty", 0)))
            status = str(facts.get("status") or "").upper()
            terminal_statuses = {"FILLED", "REJECTED", "CANCELLED", "CANCELED", "INACTIVE"}
            if (total < 0 or remaining < 0 or total + remaining > order["requested"]
                    or status not in self.VALID_CACHED_IBKR_STATUSES
                    or ((plan is None or order.get("protection_parent_order_id") or order.get("request", {}).get("selected_stop_units"))
                        and status == "FILLED" and (remaining != 0 or total != order["requested"]))):
                raise ValueError
            if order["terminal"] and status not in terminal_statuses and total <= order["filled"]:
                return None  # Existing terminal truth cannot regress on a late nonterminal snapshot.
            if total < prior or ((plan is None or order.get("request", {}).get("selected_stop_units"))
                    and not order.get("protection_parent_order_id") and order["terminal"] and total > prior):
                raise ValueError
            if ((plan is None or self._relationship_unit_plan_scope(plan)) and prior and total == prior
                    and facts.get("avgFillPrice") is not None
                    and (float(facts["avgFillPrice"]) != float(previous["entry_price"])
                        or (plan is not None and isinstance(facts["avgFillPrice"], bool)))):
                raise ValueError
            if total > prior:
                if isinstance(facts["avgFillPrice"], bool):
                    raise ValueError
                average = float(facts["avgFillPrice"])
                old_notional = (prior * float(previous["entry_price"]) if previous
                                else float(order["notional"]))
                delta_price = (total * average - old_notional) / (total - prior)
                if not math.isfinite(average) or average <= 0 or not math.isfinite(delta_price) or delta_price <= 0:
                    raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("CACHED_EXECUTION_UPDATE_INVALID") from None
        if total == order["filled"] and status == order.get("status"):
            self._drain_native_canonical_feedback()
            if order.get("protection_parent_order_id"):
                _, life = self._native_protection_owner(order)
                self._verify_native_remaining_stop(order, life, total)
            return None
        request = BrokerOrderRequest(**order["request"])
        context = request.relationship_context or {}
        if (request.client_order_id != order_id or request.symbol.upper() != (plan.symbol.upper() if plan else order["symbol"])
                or (plan is not None and context.get("relationship_id") != plan.relationship_id)
                or (plan is None and context)):
            raise ValueError("CACHED_EXECUTION_UPDATE_BINDING_INVALID")
        native_parent, native_life = self._native_protection_owner(order) if plan is None or order.get("protection_parent_order_id") else (None, None)
        if native_parent is not None and total > prior:
            if order.get("broker_perm_id") is not None:
                client = self._native_callback_client()
                executions = client.cached_native_executions(int(order["broker_order_id"]))
                self._require_execution_permanent_id_match(order, executions)
                self._require_execution_account_scope_match(native_parent, client, executions)
            position = manager.snapshot_positions().get(request.symbol) if manager else None
            registered = self.trade_registry.get_trade(request.symbol, native_parent["request"].get("trader_type") or "UNKNOWN")
            if (position is None or position.relationship_id != (plan.relationship_id if plan is not None else None)
                    or position.reference_order_id != order["protection_parent_order_id"]
                    or registered is None or position.quantity != native_life.filled_qty or registered.quantity != native_life.filled_qty
                    or position.strategy_name != native_life.strategy_id or registered.strategy_name != native_life.strategy_id
                    or not 0 < total - prior <= native_life.filled_qty):
                raise ValueError("NATIVE_PROTECTION_OWNED_QUANTITY_CONFLICT")
        if plan is None and native_parent is None and total > prior and prior == 0 and any(t.symbol == request.symbol for t in self.trade_registry.snapshot()):
            raise ValueError("NATIVE_ORDER_EXISTING_POSITION_CONFLICT")
        result = ExecutionResult(symbol=request.symbol, trader_type=request.trader_type or "UNKNOWN",
            attempted=True, status=status, rationale="CACHED_BROKER_CALLBACK",
            client_order_id=order_id, ibkr_order_id=order["broker_order_id"], direction=request.direction,
            filled_quantity=total, remaining_quantity=remaining,
            average_fill_price=facts.get("avgFillPrice"), relationship_context=request.relationship_context)
        if (plan is None or order.get("protection_parent_order_id") or request.selected_stop_units) and facts.get("avgFillPrice") is not None:
            # A cumulative average is not an order tick price. Preserve native
            # precision for delta accounting and exact replay comparison; the
            # generic result constructor quantizes ordinary money fields.
            result.average_fill_price = float(facts["avgFillPrice"])
        if plan is None and result_processor is None:
            raise RuntimeError("NATIVE_ORDER_PROCESSOR_REQUIRED")
        feedback = (self._prepare_native_feedback(plan, order_id, order, request, facts, prior, total, previous)
            if total > prior and result_processor is not None else None)
        if result_processor is not None:
            in_progress = {"filled": total, "remaining": remaining, "status": status,
                "average_price": float(result.average_fill_price) if result.average_fill_price is not None else None}
            order["cached_update_in_progress"] = in_progress
            save()  # Durable boundary before any side effects.
        try:
            self._record_fill_and_position(request, result)
            self._release_strategy_allocation_for_terminal_result(request, result)
            self._release_capital_for_terminal_result(request, result)
            if result_processor is not None:
                from copy import copy
                processed = result
                if plan is None:
                    processed = copy(result)
                    processed.filled_quantity = total - prior
                    processed.average_fill_price = delta_price if total > prior else None
                    processed.execution_id = f"native:{order['broker_order_id']}:{total}:{facts.get('avgFillPrice')}"
                if plan is None:
                    self._native_processing_results.add(id(processed))
                try:
                    result_processor(processed)
                finally:
                    if plan is None:
                        self._native_processing_results.discard(id(processed))
                if native_parent is None and total > prior and (plan is None or request.selected_stop_units):
                    if request.selected_stop_units:
                        # All authoritative unit fills must drain before aggregate
                        # remainder verification. A terminal older unit cannot
                        # pre-empt a later unit's newly arrived callback.
                        order["protection_confirmed"] = False
                        order["last_accounted_entry_fill_at"] = datetime.now(timezone.utc).isoformat()
                    else:
                        life = self.post_fill_lifecycle.get_trade(order.get("protection_trade_id") or order_id)
                        qualified_stop = self._qualified_initial_stop(request)
                        stop_scope = self._native_scope if qualified_stop else None
                        confirmed_stop = None
                        try:
                            inventory = (self._pmh_complete_inventory() if qualified_stop
                                else list(self._provider.get_open_orders()))
                        except Exception:
                            if (qualified_stop and life is not None and life.stop is not None
                                    and life.stop.status != "SUBMISSION_UNKNOWN"):
                                life.stop.status = "UNVERIFIED"
                            raise
                        self.post_fill_lifecycle.reconcile_orders(inventory, repair=False)
                        if qualified_stop and life is not None and life.stop is not None:
                            child = {"broker_order_id": life.stop.broker_order_id, "requested": 1, "filled": 0}
                            observed = [row for row in inventory if
                                str(row.order_id) == str(child["broker_order_id"])]
                            if (self._pmh_working_close(order, child, life, inventory) != "STP"
                                    or observed[0].metadata.get("account") != order["account"]
                                    or observed[0].metadata.get("client_id") != order["native_client_id"]):
                                if life.stop.status != "SUBMISSION_UNKNOWN":
                                    life.stop.status = "UNVERIFIED"
                                raise RuntimeError("NATIVE_ORDER_PROTECTION_UNVERIFIED")
                            confirmed_stop = observed[0]
                        if (life is None or self._confirmed_stop_quantity(symbol=request.symbol, life=life, orders=inventory) is None
                                or not self.post_fill_lifecycle.assess_trade_stop_protection(order_id)["protected"]):
                            raise RuntimeError("NATIVE_ORDER_PROTECTION_UNVERIFIED")
                        order["protection_confirmed"] = True
                        if confirmed_stop is not None:
                            self._record_abcd_initial_stop_identity(order, confirmed_stop, inventory, stop_scope)
                        from src.strategies.ross_momentum.strategy_policy import selected_completed_failure_profile
                        if request.setup_metadata and selected_completed_failure_profile(asdict(request)):
                            order["last_accounted_entry_fill_at"] = datetime.now(timezone.utc).isoformat()
                            matched = [row for row in inventory if str(row.order_id) == str(life.stop.broker_order_id)]
                            if len(matched) == 1:
                                con_id = matched[0].metadata.get("con_id")
                                if type(con_id) is int and con_id > 0:
                                    order["security_id"] = con_id
                if native_parent is not None:
                    if native_life.selected_stop_units and total > prior:
                        # Authoritative accounting completion clock, not arrival,
                        # reservation, acknowledgement or a lifecycle update time.
                        order["last_accounted_exit_fill_at"] = datetime.now(timezone.utc).isoformat()
                    if native_life.filled_qty == 0 and native_parent.get("pmh_failure_exit"):
                        native_parent["pmh_failure_exit"]["status"] = "FILLED"
                    leg = (self.post_fill_lifecycle.selected_unit_leg(native_life, broker_order_id=order["broker_order_id"])
                        if native_life.selected_stop_units else native_life.stop)
                    leg.status = status
                    position = manager.snapshot_positions().get(request.symbol) if manager else None
                    registered = self.trade_registry.get_trade(request.symbol, native_parent["request"].get("trader_type") or "UNKNOWN")
                    if ((position.quantity if position else 0) != native_life.filled_qty
                            or (registered.quantity if registered else 0) != native_life.filled_qty):
                        raise RuntimeError("NATIVE_PROTECTION_PROJECTION_UNVERIFIED")
                    self._verify_native_remaining_stop(order, native_life, total)
                if feedback is not None:
                    feedback["accounting_complete"] = True
                    self._drain_native_canonical_feedback()
                if not order.get("lifecycle_application_rejected"):
                    order.pop("cached_update_in_progress")
                if plan is None:
                    order.update(filled=total, notional=(total*float(facts["avgFillPrice"]) if total > prior else order["notional"]),
                        status=status, terminal=status in terminal_statuses)
                save()
        except BaseException:
            if result_processor is not None:
                order["cached_update_in_progress"] = in_progress
                if plan is not None:
                    plan.paused = True
                else:
                    self._native_quarantined = True
                    self._failsafe_block_new_entries = True
            raise
        return result

    def _validate_native_binding(self, order_id, order, facts, *, accounting_only=False):
        scope = self._native_scope
        client = self._native_callback_client()
        request = order["request"]
        if accounting_only:
            root = self._native_orders.get(order.get("protection_parent_order_id"),order)
            if (not getattr(self,"_native_revision_fill_drain",False) or not self._native_quarantined
                    or self._native_orders.get(order_id) is not order
                    or root.get("unit_connection_epoch") != client._position_connection_epoch
                    or root.get("unit_client_id") != client.client_id):
                raise ValueError("NATIVE_REVISION_FILL_DRAIN_SCOPE_INVALID")
        if ((self._native_quarantined and not accounting_only) or scope is None or scope[0] != order["account"]
                or scope[1] is not client or order["mode"] != self.run_mode.value
                or order["symbol"] != request["symbol"].upper() or order["side"] != request["direction"].upper()
                or request["client_order_id"] != order_id or not order.get("decision_id")
                or not order_id.startswith(order["decision_id"]+"-")):
            raise ValueError("NATIVE_ORDER_BINDING_INVALID")
        if "native_account_scope_generation" in order:
            order_identity = (
                order["native_client_id"], order["native_connection_epoch"], order["native_account_scope_generation"],
            )
            if (order_identity != self._native_position_scope_identity
                    or order_identity != client.account_capital_scope(order["account"])):
                raise ValueError("NATIVE_ORDER_CALLBACK_SCOPE_CHANGED")
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        if (RunMode(get_config("RUN_MODE_EFFECTIVE")) != self.run_mode or self.run_mode != RunMode.PAPER
                or (not accounting_only and not 0 <= (datetime.now(timezone.utc) - scope[2]).total_seconds() <= get_ibkr_snapshot_max_age_seconds())):
            raise ValueError("NATIVE_ORDER_SCOPE_STALE_OR_CHANGED")
        selected_plan = self._selected_order_plan(order_id)
        if selected_plan is not None:
            original = selected_plan.orders[selected_plan.initial_order_id]
            if order_id == selected_plan.initial_order_id:
                from src.strategies.ross_momentum.strategy_policy import (
                    RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
                    selected_relationship_unit_stop_profile,
                )
                relationship = request.get("relationship_context")
                relationship_action = relationship.get("action") if isinstance(relationship, dict) else None
                action_valid = (
                    order.get("action") == relationship_action == "ENTRY"
                ) or (
                    order.get("action") == "REENTRY"
                    and relationship_action == "REENTRY"
                    and type(order.get("requested")) is int
                    and order["requested"] == 1
                    and selected_relationship_unit_stop_profile(request)
                        == RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
                )
            else:
                action_valid = order.get("action") == "EXIT"
            if (type(order.get("owner_effect_version")) is not int or order["owner_effect_version"] != 1
                    or not action_valid
                    or type(order.get("requested")) is not int or order["requested"] <= 0
                    or type(request.get("quantity")) is not int or request["quantity"] != order["requested"]):
                raise RuntimeError("RELATIONSHIP_UNIT_OWNER_CONTRACT_INVALID")
            if (original.get("unit_connection_epoch") != client._position_connection_epoch
                    or original.get("unit_client_id") != client.client_id):
                raise RuntimeError("RELATIONSHIP_UNIT_ORIGINAL_CLIENT_CHANGED")
        committed = self._selected_committed_order(order_id)
        allocated = order.get("allocated_native_order_id")
        if (allocated != committed.get("allocated_native_order_id")
                or order.get("native_dispatch_fingerprint") != committed.get("native_dispatch_fingerprint")
                or (allocated is not None and order.get("broker_order_id") not in (None, allocated))):
            raise ValueError("NATIVE_ORDER_RETAINED_BINDING_CHANGED")
        if any(order.get(key) != committed.get(key) for key in
               ("request", "decision_id", "account", "mode", "symbol", "side", "broker_order_id", "requested", "action", "owner_effect_version",
                "protection_parent_order_id", "protection_trade_id", "security_id", "last_accounted_entry_fill_at", "last_accounted_exit_fill_at", "pmh_failure_exit", "pmh_management_expired", "close_role", "unit_profit_exit", "unit_amendment", "unit_close_coverage_confirmed", "unit_connection_epoch", "unit_client_id", "unit_initial_protection_profile", "stop_price_revision", "native_client_id", "native_connection_epoch", "native_account_scope_generation", "canonical_feedback", "shutdown_cancel_sent", "pending_initial_stop_identity", "broker_perm_id")):
            raise ValueError("NATIVE_ORDER_RETAINED_BINDING_CHANGED")
        facets = {"symbol": order["symbol"], "account": order["account"], "side": order["side"],
            "client_order_id": order_id, "orderId": order["broker_order_id"], "decision_id": order["decision_id"]}
        parent, life = self._native_protection_owner(order)
        if parent is not None:
            self._validate_native_binding(order["protection_parent_order_id"], parent, {},accounting_only=accounting_only)
            facets.update(client_order_id="PROTECT|" + life.trade_id, orderRef="PROTECT|" + life.trade_id,
                parentId=str(parent["broker_order_id"]))
        for key, expected in facets.items():
            actual = facts.get(key)
            if key == "side":
                actual = "BUY" if str(actual).upper() == "LONG" else str(actual).upper()
                expected = "BUY" if str(expected).upper() == "LONG" else str(expected).upper()
            if key in facts and str(actual) != str(expected):
                raise ValueError("NATIVE_ORDER_CALLBACK_IDENTITY_CONFLICT")

    def process_native_result(self, result, *, result_processor) -> bool:
        if id(result) in self._native_processing_results:
            return False
        order_id = str(result.client_order_id or "")
        order = self._native_orders.get(order_id)
        if order is None:
            if (not getattr(result, "relationship_context", None) and self.run_mode == RunMode.PAPER and self._provider is not None and self._provider.is_live()
                    and str(result.direction).upper() in {"LONG", "BUY"}
                    and (result.attempted or result.filled_quantity)):
                raise ValueError("NATIVE_ORDER_UNRETAINED_RESULT")
            return False
        if order.get("cached_update_in_progress") or self._native_quarantined:
            raise RuntimeError("NATIVE_ORDER_RECOVERY_REQUIRED")
        if not order.get("broker_order_id"):
            return True  # Uncertain transport retains ownership, never a fill.
        if "native_account_scope_generation" in order:
            # A true native order response reports submission, even if its
            # first status says Filled. It owns neither cumulative accounting
            # nor the protection lifecycle.
            return True
        facts = {"filled": result.filled_quantity, "remaining": result.remaining_quantity,
            "status": result.status, "avgFillPrice": result.average_fill_price or result.entry_price,
            "symbol": result.symbol, "side": result.direction, "orderId": str(result.ibkr_order_id)}
        self._validate_native_binding(order_id, order, facts)
        self._consume_cached_order(None, order_id, order, facts, result_processor)
        return True

    def _native_protection_owner(self, order):
        parent_id = order.get("protection_parent_order_id")
        if parent_id is None:
            return None, None
        parent = self._selected_order_records().get(parent_id)
        if (parent is None or parent.get("protection_parent_order_id") is not None
                or parent.get("side") not in {"LONG", "BUY"}):
            raise ValueError("NATIVE_PROTECTION_PARENT_INVALID")
        life = self.post_fill_lifecycle.get_trade(order.get("protection_trade_id"))
        stop = (self.post_fill_lifecycle.selected_unit_leg(life, broker_order_id=order.get("broker_order_id"))
            if life is not None and life.selected_stop_units else life.stop if life is not None else None)
        request = order["request"]
        initial = parent["request"]
        if life is not None and life.selected_stop_units:
            if (stop is None or order.get("close_role") != stop.close_role
                    or stop.leg_id != request.get("client_order_id") or not initial.get("selected_stop_units")
                    or order.get("requested") != 1):
                raise ValueError("NATIVE_UNIT_PROTECTION_BINDING_INVALID")
        if (life is None or stop is None or not life.preserve_selected_protection or life.target is not None
                or life.symbol.upper() != parent["symbol"] or life.strategy_id != initial.get("strategy_name")
                or str(life.side).upper() not in {"LONG", "BUY"} or str(stop.side).upper() != "SELL"
                or stop.entry_intent_id != life.trade_id
                or stop.lifecycle_trade_id != life.trade_id or stop.strategy_owner != life.strategy_id
                or str(stop.entry_order_id) != str(parent.get("broker_order_id"))
                or str(stop.broker_order_id) != str(order.get("broker_order_id"))
                or request.get("order_type") != "STP" or order.get("side") != "SELL"
                or (request.get("relationship_context") != ({"relationship_id": initial["relationship_context"]["relationship_id"],
                    "action": "EXIT", "protective_stop_fill": True} if initial.get("relationship_context") else None))
                or request.get("quantity") != order.get("requested")
                or type(order.get("requested")) is not int or not 0 < order["requested"] <= parent["requested"]
                or order["requested"] != stop.quantity
                or order.get("decision_id") != parent.get("decision_id")
                or (order.get("account"), order.get("mode"), order.get("symbol")) != (parent.get("account"), parent.get("mode"), parent.get("symbol"))):
            raise ValueError("NATIVE_PROTECTION_BINDING_INVALID")
        return parent, life

    # Historical pmh_* durable keys retain their schema for restart inspection;
    # the retained explicit profile determines applicability, never the key name.
    def _pmh_complete_inventory(self):
        if self._native_scope is None:
            raise RuntimeError("PMH_CLOSE_ORDER_SCOPE_UNAVAILABLE")
        return list(self._provider.get_open_orders(require_complete=True, expected_client=self._native_scope[1]))

    def _pmh_working_close(self, parent, child, life, inventory, *, cumulative_filled=None):
        from numbers import Number
        matches = [row for row in inventory if str(row.order_id) == str(child["broker_order_id"])]
        if len(matches) != 1:
            return None
        row = matches[0]; meta = row.metadata
        total = meta.get("native_quantity")
        if (row.symbol != parent["symbol"] or row.parent_order_id != str(parent["broker_order_id"])
                or row.status.upper() not in {"SUBMITTED", "PRESUBMITTED"}
                or meta.get("side") != "SELL" or meta.get("order_ref") != "PROTECT|"+life.trade_id
                or type(meta.get("con_id")) is not int or meta["con_id"] != parent.get("security_id")
                or isinstance(total, bool) or not isinstance(total, Number)
                or total != child["requested"]
                or total-(child["filled"] if cumulative_filled is None else cumulative_filled) != life.filled_qty):
            return None
        if row.order_type.upper() == "STP" and meta.get("stop_price") == life.selected_stop_price:
            return "STP"
        if row.order_type.upper() == "MKT" and parent.get("pmh_failure_exit"):
            return "MKT"
        return None

    def request_selected_failure_exit(self, order_id, failure, *, decision, authorization_guard=None):
        """Coordinate one existing owned close leg; never submit a second SELL."""
        from copy import deepcopy
        from src.strategies.ross_momentum.strategy_policy import selected_completed_failure_profile
        from src.strategies.ross_momentum.strategy_policy import (selected_one_share_profit_profile,
            standalone_one_share_profit_basis, standalone_profit_quote_evidence, STANDALONE_ONE_SHARE_PROFIT_PROFILE)
        parent = self._selected_order_records()[order_id]
        if parent["request"].get("selected_stop_units"):
            return self._request_selected_unit_exit(order_id, failure, decision=decision,
                authorization_guard=authorization_guard)
        profit = failure.get("profile") == STANDALONE_ONE_SHARE_PROFIT_PROFILE
        if self.run_mode != RunMode.PAPER or not callable(authorization_guard):
            return False
        expected_profile = (selected_one_share_profit_profile(parent["request"]) if profit
            else selected_completed_failure_profile(parent["request"]))
        if (parent.get("pmh_failure_exit") or parent.get("pmh_management_expired") or not decision.allowed or decision.execution_blocked
                or decision.decision_id != parent["decision_id"] or decision.direction != "SELL"
                or not selected_completed_failure_profile(parent["request"])
                or failure.get("profile") != expected_profile
                or failure.get("occurrence") != parent["request"].get("setup_metadata")):
            return False
        self._validate_native_binding(order_id, parent, {})
        life = self.post_fill_lifecycle.get_trade(order_id)
        if life is None or life.filled_qty != decision.max_position_size or life.filled_qty <= 0:
            return False
        retained_quantity = life.filled_qty
        retained_fill_price, retained_stop_price = life.avg_fill_price, life.selected_stop_price
        if profit:
            basis = standalone_one_share_profit_basis(parent, life.avg_fill_price)
            if (life.filled_qty != 1 or not basis
                    or decision.rationale != "STANDALONE_ONE_SHARE_PROFIT_EXIT"
                    or (failure.get("entry_fill_price"), failure.get("original_stop"), failure.get("milestone")) != basis
                    or not standalone_profit_quote_evidence(failure.get("profit_quote"), symbol=parent["symbol"],
                        milestone=basis[2], observed_at=datetime.now(timezone.utc))):
                return False
        self._retain_native_selected_stops()
        child_id = f"{order_id}:stop:{life.stop.broker_order_id}"
        child = self._native_orders.get(child_id)
        if child is None or child.get("terminal") or child.get("cached_update_in_progress"):
            return False
        self._validate_native_binding(child_id, child, {})
        inventory = self._pmh_complete_inventory()
        if any(row.symbol == parent["symbol"] and str(row.order_id) != str(child["broker_order_id"])
                and row.status.upper() not in {"FILLED", "CANCELLED", "CANCELED", "REJECTED", "INACTIVE"}
                for row in inventory):
            return False  # No overlapping pending quantity may be ignored.
        if (self._pmh_working_close(parent, child, life, inventory) != "STP"
                or not self.post_fill_lifecycle.assess_trade_stop_protection(order_id)["protected"]):
            return False
        retained_stop_filled = child["filled"]
        retained_stop_remaining = child["requested"] - retained_stop_filled
        self._validate_native_binding(order_id, parent, {})
        self._validate_native_binding(child_id, child, {})
        # Persist the exact selected occurrence, authorization and native total
        # BEFORE dispatch. An uncertain result never causes a retry/new identity.
        parent["pmh_failure_exit"] = {**deepcopy(failure), "status": "DISPATCH_UNCERTAIN",
            "native_order_id": child["broker_order_id"], "total_quantity": child["requested"],
            "owned_remainder": decision.max_position_size}
        self._save_native_orders()
        life.selected_exit_pending = deepcopy(parent["pmh_failure_exit"])
        self.post_fill_lifecycle.mark_exit_pending(order_id, failure["profile"].removesuffix("_V1"))
        self._failsafe_block_new_entries = True
        try:
            self._validate_native_binding(order_id, parent, {})
            self._validate_native_binding(child_id, child, {})
            retained_latch = deepcopy(parent["pmh_failure_exit"])
            retained_request = deepcopy(parent["request"])

            def final_guard(now):
                self._validate_native_binding(order_id, parent, {})
                if not (self.run_mode == RunMode.PAPER and life.filled_qty == retained_quantity
                        and life.avg_fill_price == retained_fill_price and life.selected_stop_price == retained_stop_price
                        and life.preserve_selected_protection and life.target is None
                        and parent["request"] == retained_request and not child.get("terminal")
                        and child["filled"] == retained_stop_filled
                        and not parent.get("quarantine") and not parent.get("cached_update_in_progress")
                        and not child.get("cached_update_in_progress")
                        and parent.get("pmh_failure_exit") == retained_latch and authorization_guard(now)):
                    return False
                # A callback can contradict the working inventory before it reaches accounting.
                client = self._native_callback_client()
                stop_id = int(child["broker_order_id"])
                facts = client.cached_order_status(stop_id)
                self._validate_native_binding(child_id, child, facts)
                if "native_account_scope_generation" in parent:
                    epoch = parent["native_connection_epoch"]
                    generation = parent["native_account_scope_generation"]
                    if (facts.get("status_connection_epoch", epoch) != epoch
                            or facts.get("status_account_generation", generation) != generation):
                        return False
                # Execution callbacks and order status can arrive independently.
                executions = client.cached_native_executions(stop_id)
                self._require_execution_permanent_id_match(child, executions)
                self._require_execution_account_scope_match(parent, client, executions)
                expected_execution = (stop_id, parent["account"], client.client_id,
                    client._position_connection_epoch, parent["security_id"], parent["symbol"], "SLD")
                accounted = 0
                for execution in executions:
                    shares, cumulative = execution["shares"], execution["cumQty"]
                    if ((execution["orderId"], execution["account"], execution["clientId"],
                         execution["connection_epoch"], execution["conId"], execution["symbol"], execution["side"])
                            != expected_execution or execution["timestamp_utc"] > now
                            or cumulative != int(cumulative) or cumulative - shares != accounted
                            or cumulative > retained_stop_filled):
                        return False
                    accounted = int(cumulative)
                status = facts.get("status")
                return (
                    not facts.get("broker_error_code")
                    and (not status or str(status).upper() in {"SUBMITTED", "PRESUBMITTED"})
                    and ("filled" not in facts or self._unit_quantity_matches(facts["filled"], retained_stop_filled))
                    and ("remaining" not in facts or self._unit_quantity_matches(facts["remaining"], retained_stop_remaining))
                    and facts.get("clientId", client.client_id) == client.client_id
                    and facts.get("status_client_id", client.client_id) == client.client_id
                    and str(facts.get("status_parent_id", parent["broker_order_id"])) == str(parent["broker_order_id"])
                )

            self._provider.convert_selected_stop_to_market(broker_order_id=child["broker_order_id"],
                parent_order_id=parent["broker_order_id"], symbol=parent["symbol"],
                con_id=parent["security_id"], total_quantity=child["requested"],
                trade_id=life.trade_id, stop_price=life.selected_stop_price, expected_client=self._native_scope[1],
                scope_as_of=self._native_scope[2], authorization_guard=final_guard)
        except Exception as exc:
            parent["pmh_failure_exit"]["dispatch_error"] = type(exc).__name__
        # Return values are never broker confirmation. Independently read the
        # owned native order; MKT means exit pending, not STP certification.
        kind = self._pmh_working_close(parent, child, life, self._pmh_complete_inventory())
        parent["pmh_failure_exit"]["status"] = kind or "UNKNOWN"
        life.selected_exit_pending = deepcopy(parent["pmh_failure_exit"])
        self._save_native_orders()
        if kind is None:
            # Callback might have raced amendment: do not fabricate flat/fill.
            # The retained ID is consumed on the next authoritative fill pass.
            self._failsafe_block_new_entries = True
        return True

    request_pmh_failure_exit = request_selected_failure_exit

    def _request_selected_unit_exit(self, order_id, failure, *, decision, authorization_guard):
        """Reserve existing total-one identities, not additional executable sells.

        No cancellation, replacement, retry or atomic broker transition is inferred.
        Every dispatch has its own durable uncertain marker before the SDK call.
        """
        from copy import deepcopy
        from src.strategies.ross_momentum.strategy_policy import (selected_unit_management_profile,
            selected_completed_failure_profile,
            standalone_profit_quote_evidence, selected_owned_profit_profile, owned_selected_profit_basis,
            RELATIONSHIP_UNIT_PROFIT_PROFILE, STANDALONE_MICRO_COST_FAILURE_PROFILE,
            selected_micro_cost_failure_profile, standalone_micro_cost_failure_basis, standalone_micro_cost_quote_evidence,
            RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE,
            RELATIONSHIP_ONE_SHARE_EXIT_REASONS,
            RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE,
            selected_relationship_one_share_exit_profile,
            selected_relationship_one_share_2r_profile)
        parent = self._selected_order_records()[order_id]
        initial = parent["request"]
        life = self.post_fill_lifecycle.get_trade(order_id)
        relationship_milestone = failure.get("profile") == RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE
        relationship_final_exit = failure.get("profile") == RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE
        coordination_profile = (selected_relationship_one_share_2r_profile(initial)
            if relationship_milestone else selected_relationship_one_share_exit_profile(initial)
            if relationship_final_exit else selected_unit_management_profile(initial))
        profit = relationship_milestone or bool(
            selected_owned_profit_profile(initial) and failure.get("profile") == selected_owned_profit_profile(initial))
        micro_cost = failure.get("profile") == STANDALONE_MICRO_COST_FAILURE_PROFILE
        latch_key = "unit_profit_exit" if profit else "pmh_failure_exit"
        if (self.run_mode != RunMode.PAPER or not coordination_profile
                or not callable(authorization_guard) or self._native_quarantined
                or parent.get("quarantine") or parent.get("cached_update_in_progress")
                or parent.get("pmh_management_expired") or parent.get("pmh_failure_exit")
                or (parent.get("stop_price_revision") and parent["stop_price_revision"].get("status") != "CONFIRMED")
                or (profit and parent.get("unit_profit_exit"))
                or not parent.get("terminal") or parent.get("filled") != parent.get("requested")
                or life is None or life.filled_qty <= 0 or not decision.allowed or decision.execution_blocked
                or (not relationship_milestone and not relationship_final_exit
                    and decision.decision_id != parent["decision_id"])
                or decision.direction != "SELL"
                or failure.get("occurrence") != initial.get("setup_metadata")
                or failure.get("profile") != (RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE if relationship_milestone
                    else RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE if relationship_final_exit
                    else selected_owned_profit_profile(initial) if profit
                    else selected_micro_cost_failure_profile(initial) if micro_cost
                    else selected_completed_failure_profile(initial))):
            return False
        self._validate_native_binding(order_id, parent, {})
        client = self._native_callback_client()
        if (type(parent.get("unit_connection_epoch")) is not int
                or parent["unit_connection_epoch"] != client._position_connection_epoch
                or parent.get("unit_client_id") != client.client_id):
            return False
        quantity = 1 if relationship_milestone or relationship_final_exit else life.filled_qty // 2 if profit else life.filled_qty
        if quantity <= 0 or decision.max_position_size != quantity:
            return False
        basis = owned_selected_profit_basis(parent, life.avg_fill_price)
        if relationship_milestone:
            milestone = life.avg_fill_price + 2 * (life.avg_fill_price - life.selected_stop_price)
            if (life.filled_qty != 1 or decision.rationale != "TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R"
                    or (failure.get("entry_fill_price"), failure.get("original_stop"), failure.get("milestone"))
                        != (life.avg_fill_price, life.selected_stop_price, milestone)):
                return False
        elif relationship_final_exit:
            reason = (decision.rationale.removeprefix("TRADE_MANAGEMENT:")
                if isinstance(decision.rationale, str)
                and decision.rationale.startswith("TRADE_MANAGEMENT:") else None)
            if (life.filled_qty != 1
                    or reason not in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
                    or reason == "TARGET_HIT"
                    or failure.get("final_reason") != reason
                    or failure.get("rationale") != decision.rationale):
                return False
        elif profit and (not basis or decision.rationale != ("RELATIONSHIP_UNIT_PROFIT_EXIT" if failure.get("profile") == RELATIONSHIP_UNIT_PROFIT_PROFILE
                    else "STANDALONE_UNIT_PROFIT_EXIT")
                or (failure.get("entry_fill_price"), failure.get("original_stop"), failure.get("milestone")) != basis
                or not standalone_profit_quote_evidence(failure.get("profit_quote"), symbol=parent["symbol"],
                    milestone=basis[2], observed_at=datetime.now(timezone.utc))):
            return False
        cost_basis = standalone_micro_cost_failure_basis(parent, life.avg_fill_price) if micro_cost else None
        if micro_cost and (not cost_basis or decision.rationale != "MICRO_OWNED_COST_FAILURE_EXIT"
                or (failure.get("entry_fill_price"), failure.get("original_stop"),
                    failure.get("last_accounted_profit_fill_at")) != cost_basis
                or not standalone_micro_cost_quote_evidence(failure.get("profit_quote"), symbol=parent["symbol"],
                    entry_price=cost_basis[0], observed_at=datetime.now(timezone.utc))):
            return False
        inventory = self._pmh_complete_inventory()
        if self._confirm_selected_unit_stops(life, inventory, allow_managed=True) is None:
            return False
        # A prior profit action may still be closing; failure only claims untouched
        # PROTECTION units, never sends a second mutation to a reserved/pending ID.
        available = [leg for leg in life.stop_legs if leg.filled_quantity == 0 and leg.close_role == "PROTECTION"]
        selected = available[:quantity] if profit else available
        if (not selected or (profit and len(selected) != quantity)
                or any(self._selected_order_records()[leg.leg_id].get("unit_amendment") for leg in selected)):
            return False
        role = "REDUCTION" if profit else "FAILURE"
        parent[latch_key] = {**deepcopy(failure), "status": "RESERVED", "role": role,
            "coordination_profile": coordination_profile,
            "owned_quantity": life.filled_qty, "reserved_quantity": len(selected),
            "leg_ids": [leg.leg_id for leg in selected]}
        for leg in selected:
            child = self._selected_order_records()[leg.leg_id]
            child["close_role"] = leg.close_role = role
            child["unit_amendment"] = {"status": "RESERVED", "role": role,
                "coordination_profile": coordination_profile,
                "native_order_id": child["broker_order_id"], "total_quantity": 1,
                "filled_at_reservation": child["filled"]}
        self._failsafe_block_new_entries = True
        retained_request = deepcopy(initial)
        expected_quantity = life.filled_qty
        retained_entry_price, retained_stop = life.avg_fill_price, life.selected_stop_price
        try:
            self._save_selected_orders(order_id)  # All units reserved once, before ANY mutation.
            for leg in selected:
                child = self._selected_order_records()[leg.leg_id]
                self._validate_native_binding(order_id, parent, {})
                self._validate_native_binding(leg.leg_id, child, {})
                # Complete native inventory is checked again in the real adapter.
                # All remaining identities/totals are frozen; no renewed facts.
                unit_orders = tuple((str(item.broker_order_id), self._selected_order_records()[item.leg_id]["requested"],
                    self._selected_order_records()[item.leg_id]["filled"],
                    next(row.order_type.upper() for row in inventory if str(row.order_id) == str(item.broker_order_id))) for item in life.stop_legs
                    if item.quantity > item.filled_quantity)
                child["unit_amendment"]["status"] = "DISPATCH_UNCERTAIN"
                self._save_selected_orders(order_id)
                retained_action = deepcopy(child["unit_amendment"])
                def final_guard(now, child=child, leg=leg, retained_action=retained_action):
                    self._validate_native_binding(order_id, parent, {})
                    self._validate_native_binding(leg.leg_id, child, {})
                    if (((selected_relationship_one_share_2r_profile(initial) if relationship_milestone
                            else selected_relationship_one_share_exit_profile(initial) if relationship_final_exit
                            else selected_unit_management_profile(initial)) != coordination_profile)
                            or parent["request"] != retained_request
                            or life.filled_qty != expected_quantity or life.avg_fill_price != retained_entry_price
                            or life.selected_stop_price != retained_stop or life.target is not None
                            or not life.preserve_selected_protection or not parent.get("terminal")
                            or parent["filled"] != parent["requested"] or parent.get("quarantine")
                            or child.get("terminal") or child["filled"] != 0
                            or child.get("unit_amendment") != retained_action
                            or parent.get("cached_update_in_progress") or child.get("cached_update_in_progress")
                            or (parent.get("stop_price_revision") and parent["stop_price_revision"].get("status") != "CONFIRMED")
                            or not authorization_guard(now)):
                        return False
                    # Unaccounted callback changes invalidate the write. Empty cache
                    # is not terminal evidence; the independent working inventory
                    # and already committed total-one identity remain mandatory.
                    entry_facts = client.cached_order_status(int(parent["broker_order_id"]))
                    self._validate_native_binding(order_id, parent, entry_facts)
                    if entry_facts and (entry_facts.get("broker_error_code")
                            or not self._unit_quantity_matches(entry_facts.get("filled"), parent["filled"])
                            or not self._unit_quantity_matches(entry_facts.get("remaining"), 0)
                            or ("clientId" in entry_facts and entry_facts["clientId"] != parent["unit_client_id"])
                            or str(entry_facts.get("status", "")).upper() != "FILLED"):
                        return False
                    for item in life.stop_legs:
                        owned = self._selected_order_records()[item.leg_id]
                        facts = self._native_callback_client().cached_order_status(int(owned["broker_order_id"]))
                        self._validate_native_binding(item.leg_id, owned, facts)
                        if facts and (facts.get("broker_error_code") or not self._unit_quantity_matches(facts.get("filled"), owned["filled"])
                                or not self._unit_quantity_matches(facts.get("remaining"), owned["requested"]-owned["filled"])
                                or ("clientId" in facts and facts["clientId"] != parent["unit_client_id"])
                                or (not owned.get("terminal") and str(facts.get("status", "")).upper()
                                    not in {"SUBMITTED", "PRESUBMITTED"})):
                            return False
                    return True
                self._provider.convert_selected_stop_to_market(broker_order_id=child["broker_order_id"],
                    parent_order_id=parent["broker_order_id"], symbol=parent["symbol"], con_id=parent["security_id"],
                    total_quantity=1, trade_id=life.trade_id, stop_price=(leg.last_confirmed_effective_stop_price if parent.get("stop_price_revision") else life.selected_stop_price),
                    expected_client=self._native_scope[1], scope_as_of=self._native_scope[2],
                    authorization_guard=final_guard, unit_orders=unit_orders, unit_account=parent["account"],
                    unit_epoch=parent["unit_connection_epoch"],
                    **({"unit_stop_prices": {str(item.broker_order_id): item.last_confirmed_effective_stop_price
                        for item in life.stop_legs if item.quantity>item.filled_quantity}}
                        if parent.get("stop_price_revision") else {}))
                # SDK return is NOT acknowledgement. Independently confirm the
                # same identity/type/total and the untouched original-S0 units.
                inventory = self._pmh_complete_inventory()
                rows = [row for row in inventory if str(row.order_id) == str(child["broker_order_id"])]
                if (len(rows) != 1 or rows[0].order_type.upper() != "MKT"
                        or self._confirm_selected_unit_stops(life, inventory, allow_managed=True) is None):
                    raise RuntimeError("NATIVE_UNIT_AMENDMENT_UNCONFIRMED")
                child["unit_amendment"]["status"] = "MKT_CONFIRMED"
                parent["protection_confirmed"] = False  # Pending MKT is not STP.
                parent["unit_close_coverage_confirmed"] = True
                self._save_selected_orders(order_id)
            parent[latch_key]["status"] = "MKT"
            self._save_selected_orders(order_id)
        except BaseException:
            self._quarantine_native_update(parent)
            raise
        return True

    def request_stop_revision_prerequisite(self, order_id, *, proposal, proposed_price,
            price_rule, contract, route, quote, decision, authorization_guard):
        """Existing one-attempt mechanism; separately default-off synthetic Micro adopter.

        One attempt per root/unit lifetime. Internal revision is NOT a native
        version token. Only matching independently requested complete inventory
        can promote a uniquely proposed price; old/contradictory facts quarantine.
        """
        from copy import deepcopy
        from src.adapters.brokers.ibkr.ibkr_client import _price_decimal
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        from src.strategies.ross_momentum.strategy_policy import selected_unit_management_profile, standalone_profit_quote_evidence
        from src.strategies.ross_momentum.strategy_policy import (STANDALONE_MICRO_COST_TIGHTENING_PROFILE, STANDALONE_BULL_COST_TIGHTENING_PROFILE,
            standalone_cost_tightening_basis, selected_cost_tightening_profile)
        parent = self._selected_order_records().get(order_id)
        if parent is None:
            return False
        initial = parent["request"]
        life = self.post_fill_lifecycle.get_trade(order_id)
        client = self._native_callback_client()
        age = get_ibkr_snapshot_max_age_seconds()
        if (self.run_mode != RunMode.PAPER or not callable(authorization_guard)
                or not selected_unit_management_profile(initial) or self._native_quarantined
                or parent.get("quarantine") or parent.get("cached_update_in_progress")
                or parent.get("stop_price_revision") or parent.get("pmh_failure_exit") or parent.get("pmh_management_expired")
                or (parent.get("unit_profit_exit") and parent["unit_profit_exit"].get("status") != "FILLED")
                or life is None or life.filled_qty <= 0 or life.target is not None
                or not parent.get("terminal") or parent["filled"] != parent["requested"]
                or not parent.get("protection_confirmed") or not life.preserve_selected_protection
                or not decision.allowed or decision.execution_blocked or decision.rationale != ("MICRO_COST_LEVEL_TIGHTENING" if proposal.get("profile") == STANDALONE_MICRO_COST_TIGHTENING_PROFILE else "BULL_COST_LEVEL_TIGHTENING" if proposal.get("profile") == STANDALONE_BULL_COST_TIGHTENING_PROFILE else "STOP_REVISION_PREREQUISITE")
                or decision.decision_id != parent["decision_id"] or decision.direction != "SELL"
                or decision.max_position_size != life.filled_qty
                or proposal.get("profile") not in {"STOP_REVISION_PREREQUISITE",STANDALONE_MICRO_COST_TIGHTENING_PROFILE,STANDALONE_BULL_COST_TIGHTENING_PROFILE}
                or proposal.get("occurrence") != initial.get("setup_metadata")
                or proposal.get("session_plan") != initial.get("management_session_plan")
                or type(parent.get("unit_connection_epoch")) is not int
                or parent["unit_connection_epoch"] != client._position_connection_epoch
                or parent.get("unit_client_id") != client.client_id):
            return False
        adopter = proposal.get("profile") in {STANDALONE_MICRO_COST_TIGHTENING_PROFILE,STANDALONE_BULL_COST_TIGHTENING_PROFILE}
        basis = standalone_cost_tightening_basis(parent,life.avg_fill_price) if adopter else None
        if adopter:
            try:
                if (not basis or selected_cost_tightening_profile(initial) != proposal.get("profile")
                        or _price_decimal(proposed_price) != _price_decimal(basis[0])
                        or (proposal.get("entry_fill_price"),proposal.get("original_stop"),proposal.get("last_accounted_profit_fill_at")) != basis):
                    return False
            except (ValueError,TypeError):
                return False
        now = datetime.now(timezone.utc)
        if not client.validate_price_rule(price_rule, contract, route=route, observed_at=now, max_age_seconds=age):
            return False
        inventory = self._pmh_complete_inventory()
        if self._confirm_selected_unit_stops(life, inventory, allow_managed=True) is None:
            return False
        selected = [leg for leg in life.stop_legs if leg.quantity>leg.filled_quantity]
        if (not selected or any(leg.close_role != "PROTECTION" or not leg.independently_confirmed
                or self._selected_order_records()[leg.leg_id].get("stop_price_revision")
                or self._selected_order_records()[leg.leg_id].get("unit_amendment") for leg in selected)):
            return False
        try:
            normalized = price_rule.normalize_long_stop(proposed_price,
                original_stop=life.selected_stop_price,
                effective_stop=max(leg.last_confirmed_effective_stop_price for leg in selected),
                bid=min(_price_decimal(quote.bid), _price_decimal(proposal["close"])))
            if _price_decimal(float(normalized)) != normalized or not standalone_profit_quote_evidence(quote, symbol=parent["symbol"],
                    milestone=float(normalized), observed_at=now):
                return False
        except (ValueError, AttributeError, TypeError, KeyError, OverflowError):
            return False
        retained = deepcopy((initial, proposal, vars(decision), vars(quote)))
        quantity, entry, original = life.filled_qty, life.avg_fill_price, life.selected_stop_price
        # Recheck after blocking inventory; claim root ownership in ONE operation.
        if (self._selected_order_records().get(order_id) is not parent or parent.get("request") is not initial
                or self._native_quarantined or parent.get("quarantine") or parent.get("cached_update_in_progress")
                or parent.get("pmh_failure_exit") or parent.get("pmh_management_expired")
                or not parent.get("protection_confirmed") or not parent.get("terminal")
                or parent["filled"] != parent["requested"]
                or (parent.get("unit_profit_exit") and parent["unit_profit_exit"].get("status") != "FILLED")):
            return False
        root_reservation = dict(profile=proposal["profile"], status="RESERVED", proposed_price=float(normalized),
            original_stop=original, entry_fill_price=entry, invalidation=initial.get("invalidation_level"),
            occurrence=deepcopy(proposal), leg_ids=[leg.leg_id for leg in selected],
            rule_id=price_rule.rule_id, rule_sequence=price_rule.request_sequence,
            rule_epoch=price_rule.connection_epoch, rule_completed_at=price_rule.completed_at.isoformat())
        if parent.setdefault("stop_price_revision", root_reservation) is not root_reservation:
            return False  # An equal-valued reservation is still another owner.
        sealed_root = deepcopy(root_reservation)
        for leg in selected:
            child = self._selected_order_records()[leg.leg_id]
            child["stop_price_revision"] = dict(status="RESERVED", proposed_price=float(normalized),
                previous_confirmed_price=leg.last_confirmed_effective_stop_price,
                account=parent["account"],client_id=parent["unit_client_id"],connection_epoch=parent["unit_connection_epoch"],
                security_id=parent["security_id"],local_transition_id=leg.leg_id+":price-once",
                native_order_id=leg.broker_order_id, total_quantity=1)
            leg.stop_price_revision = dict(child["stop_price_revision"])
            leg.independently_confirmed = False
        parent["protection_confirmed"] = False
        parent["unit_close_coverage_confirmed"] = False
        retained_scope = self._native_scope
        parent_fields = ("symbol","side","account","security_id","decision_id","requested","filled",
            "terminal","last_accounted_entry_fill_at","unit_connection_epoch","unit_client_id",
            "protection_trade_id","pmh_management_expired","pmh_failure_exit","unit_profit_exit","unit_close_coverage_confirmed")
        parent_binding = deepcopy({key:parent.get(key) for key in parent_fields})
        try:
            self._save_selected_orders(order_id)  # UNIQUE reservation before any native write.
            for leg in selected:
                child = self._selected_order_records()[leg.leg_id]
                revision = child["stop_price_revision"]
                revision["status"] = "DISPATCH_UNCERTAIN"
                leg.stop_price_revision = dict(revision)
                self._save_selected_orders(order_id)
                sealed = deepcopy(revision)
                leg_refs = [(item,self._selected_order_records()[item.leg_id]) for item in life.stop_legs]
                leg_seal = deepcopy([(vars(item),record) for item,record in leg_refs])
                def final_guard(as_of, child=child, sealed=sealed):
                    if (self.post_fill_lifecycle.get_trade(order_id) is not life
                            or self._selected_order_records().get(order_id) is not parent
                            or parent.get("request") is not initial or parent["request"] != retained[0]
                            or {key:parent.get(key) for key in parent_fields} != parent_binding
                            or self._native_scope != retained_scope
                            or len(life.stop_legs) != len(leg_refs)
                            or any(current is not item or self._selected_order_records().get(item.leg_id) is not record
                                for current,(item,record) in zip(life.stop_legs,leg_refs))
                            or [(vars(item),record) for item,record in leg_refs] != leg_seal
                            or (initial, proposal, vars(decision), vars(quote)) != retained
                            or life.filled_qty != quantity or life.avg_fill_price != entry or life.selected_stop_price != original
                            or parent.get("quarantine") or self._native_quarantined or parent.get("cached_update_in_progress")
                            or parent.get("pmh_failure_exit")
                            or (parent.get("unit_profit_exit") and parent["unit_profit_exit"].get("status") != "FILLED")
                            or any(item.close_role != "PROTECTION" for item in selected)
                            or parent.get("stop_price_revision") is not root_reservation
                            or root_reservation != sealed_root
                            or child.get("terminal") or child["filled"] != 0
                            or child.get("stop_price_revision") is not revision or revision != sealed
                            or not selected_unit_management_profile(initial)
                            or (adopter and selected_cost_tightening_profile(initial) != proposal.get("profile"))
                            or not authorization_guard(as_of)
                            or not client.validate_price_rule(price_rule, contract, route=route, observed_at=as_of, max_age_seconds=age)
                            or not standalone_profit_quote_evidence(quote, symbol=parent["symbol"],milestone=float(normalized),observed_at=as_of)):
                        return False
                    for item in life.stop_legs:
                        owned = self._selected_order_records()[item.leg_id]
                        facts = client.cached_order_status(int(owned["broker_order_id"]))
                        self._validate_native_binding(item.leg_id, owned, facts)
                        if facts and (facts.get("broker_error_code")
                                or not self._unit_quantity_matches(facts.get("filled"), owned["filled"])
                                or not self._unit_quantity_matches(facts.get("remaining"), owned["requested"]-owned["filled"])
                                or ("clientId" in facts and facts["clientId"] != parent["unit_client_id"])
                                or (not owned.get("terminal") and str(facts.get("status", "")).upper() not in {"SUBMITTED", "PRESUBMITTED"})):
                            return False
                    entry_facts = client.cached_order_status(int(parent["broker_order_id"]))
                    self._validate_native_binding(order_id,parent,entry_facts)
                    if entry_facts and (entry_facts.get("broker_error_code")
                            or str(entry_facts.get("status", "")).upper() != "FILLED"
                            or not self._unit_quantity_matches(entry_facts.get("filled"),parent["filled"])
                            or not self._unit_quantity_matches(entry_facts.get("remaining"),0)
                            or ("avgFillPrice" in entry_facts and _price_decimal(entry_facts["avgFillPrice"]) != _price_decimal(entry))):
                        return False
                    return True
                units = [(str(item.broker_order_id), 1, 0, "STP") for item in life.stop_legs if item.quantity>item.filled_quantity]
                prices = {str(item.broker_order_id):item.last_confirmed_effective_stop_price
                          for item in life.stop_legs if item.quantity>item.filled_quantity}
                self._provider.revise_selected_stop_price(broker_order_id=child["broker_order_id"],
                    parent_order_id=parent["broker_order_id"], symbol=parent["symbol"],con_id=parent["security_id"],
                    total_quantity=1,trade_id=life.trade_id,stop_price=leg.last_confirmed_effective_stop_price,
                    expected_client=retained_scope[1],scope_as_of=retained_scope[2],authorization_guard=final_guard,
                    unit_orders=units,unit_account=parent["account"],unit_epoch=parent["unit_connection_epoch"],
                    unit_stop_prices=prices,proposed_price=normalized,price_rule=price_rule,quote=quote)
                if self._confirm_selected_unit_stops(life,self._pmh_complete_inventory(),allow_managed=True) is None:
                    raise RuntimeError("STOP_REVISION_PRICE_NOT_INDEPENDENTLY_MATCHED")
                if revision["status"] != "CONFIRMED":
                    raise RuntimeError("STOP_REVISION_OUTCOME_UNKNOWN")
                self._save_selected_orders(order_id)
            parent["stop_price_revision"]["status"] = "CONFIRMED"
            parent["protection_confirmed"] = True
            parent["unit_close_coverage_confirmed"] = True
            self._save_selected_orders(order_id)
        except BaseException:
            self._quarantine_native_update(parent)
            raise
        return True

    def _verify_native_remaining_stop(self, order, life, cumulative_filled):
        if getattr(self,"_native_revision_fill_drain",False):
            # Read-only accounting during irreversible revision quarantine never
            # mints protection/price authority, sends compensation, or retries.
            return
        if life.filled_qty <= 0:
            return
        parent = self._selected_order_records().get(order.get("protection_parent_order_id"), {})
        if life.selected_stop_units and getattr(self, "_native_unit_update_batch", False):
            return
        inventory = self._pmh_complete_inventory() if parent.get("pmh_failure_exit") or life.selected_stop_units else list(self._provider.get_open_orders())
        if life.selected_stop_units:
            if self._confirm_selected_unit_stops(life, inventory, allow_managed=True) is None:
                raise RuntimeError("NATIVE_UNIT_PROTECTION_REMAINDER_UNVERIFIED")
            return
        if parent.get("pmh_failure_exit"):
            kind = self._pmh_working_close(parent, order, life, inventory, cumulative_filled=cumulative_filled)
            if kind is None:
                raise RuntimeError("PMH_CLOSE_REMAINDER_UNVERIFIED")
            if parent["pmh_failure_exit"].get("status") != kind:
                parent["pmh_failure_exit"]["status"] = kind
                life.selected_exit_pending = dict(parent["pmh_failure_exit"])
                self._save_selected_orders(order["protection_parent_order_id"])
            return
        if self._confirmed_stop_quantity(symbol=order["symbol"], life=life,
                orders=inventory, stop_filled=cumulative_filled) is None:
            raise RuntimeError("NATIVE_PROTECTION_REMAINDER_UNVERIFIED")

    def _submit_selected_unit_stop(self, parent_id, life, leg):
        """Extend the existing durable order owner before each native unit write."""
        from src.strategies.ross_momentum.strategy_policy import selected_unit_stop_profile, selected_relationship_unit_stop_profile
        plan = self._selected_order_plan(parent_id)
        orders = plan.orders if plan is not None else self._native_orders
        parent = orders[parent_id]
        self._validate_native_binding(parent_id, parent, {})
        if (not (selected_unit_stop_profile(parent["request"]) or selected_relationship_unit_stop_profile(parent["request"])) or self.run_mode != RunMode.PAPER
                or self._native_quarantined or leg.quantity != 1 or leg.leg_id in self._selected_order_records()):
            raise RuntimeError("NATIVE_UNIT_STOP_SCOPE_INVALID")
        from src.execution.position_truth import collect_broker_position_snapshot, PositionTruthConfig
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        position_evidence = collect_broker_position_snapshot(self._native_callback_client(),
            as_of=datetime.now(timezone.utc), config=PositionTruthConfig(broker_required=True, run_mode=self.run_mode))
        owned = position_evidence.get(parent["symbol"])
        if (position_evidence.status != "COMPLETE" or position_evidence.account != parent["account"]
                or owned is None or owned.quantity != life.filled_qty
                or type(owned.con_id) is not int or owned.con_id <= 0
                or (parent.get("security_id") is not None and parent["security_id"] != owned.con_id)):
            raise RuntimeError("NATIVE_UNIT_STOP_POSITION_UNVERIFIED")
        # Existing complete native inventory must fit the already-owned units
        # BEFORE another independently executable sell is sent.
        inventory = self._pmh_complete_inventory()
        children = {str(o["broker_order_id"]): o for o in self._selected_order_records().values()
            if o.get("protection_parent_order_id") == parent_id}
        for row in inventory:
            if row.symbol != life.symbol or row.status.upper() in {"FILLED", "CANCELLED", "CANCELED", "REJECTED"}:
                continue
            if row.metadata.get("side") not in {"BUY", "SELL"}:
                raise RuntimeError("NATIVE_UNIT_STOP_ORDER_SIDE_UNVERIFIED")
            if row.metadata["side"] == "BUY":
                if plan is not None and (str(row.order_id) != str(parent["broker_order_id"])
                        or parent.get("terminal") or row.order_type.upper() != "MKT"
                        or row.metadata.get("order_ref") != parent_id
                        or row.metadata.get("native_quantity") != parent["requested"]
                        or row.metadata.get("con_id") != owned.con_id
                        or row.metadata.get("account") != parent["account"]
                        or row.metadata.get("client_id") != parent["unit_client_id"]):
                    raise RuntimeError("RELATIONSHIP_UNIT_PENDING_ENTRY_UNVERIFIED")
                continue
            child = children.get(str(row.order_id));meta = row.metadata
            if plan is not None and (meta.get("account") != parent["account"]
                    or meta.get("client_id") != parent["unit_client_id"]):
                raise RuntimeError("RELATIONSHIP_UNIT_EXISTING_STOP_SCOPE_UNVERIFIED")
            if (child is None or row.status.upper() not in {"SUBMITTED", "PRESUBMITTED"}
                    or row.order_type.upper() != "STP" or isinstance(meta.get("native_quantity"), bool)
                    or meta.get("native_quantity") != child["requested"]
                    or type(meta.get("con_id")) is not int or meta["con_id"] != owned.con_id
                    or isinstance(meta.get("stop_price"), bool) or meta.get("stop_price") != life.selected_stop_price
                    or row.parent_order_id != str(parent["broker_order_id"])
                    or meta.get("order_ref") != "PROTECT|"+life.trade_id):
                raise RuntimeError("NATIVE_UNIT_STOP_OVERLAPPING_SELL_UNVERIFIED")
        allocated = []
        def before_submit(broker_id, contract, native):
            if plan is not None:
                if getattr(native, "account", "") not in {"", parent["account"]}:
                    raise RuntimeError("RELATIONSHIP_UNIT_STOP_ACCOUNT_CONFLICT")
                native.account = parent["account"]  # Request authority, independently confirmed below.
            self._validate_native_binding(parent_id, parent, {})
            existing = [o for o in self._selected_order_records().values() if o.get("protection_parent_order_id") == parent_id]
            if (allocated or leg.leg_id in self._selected_order_records() or type(broker_id) is not int or broker_id <= 0
                    or any(str(o.get("broker_order_id")) == str(broker_id) for o in self._selected_order_records().values())
                    or getattr(contract, "symbol", None) != parent["symbol"]
                    or getattr(contract, "conId", None) != owned.con_id
                    or getattr(native, "action", None) != "SELL" or getattr(native, "orderType", None) != "STP"
                    or isinstance(getattr(native, "totalQuantity", None), bool)
                    or getattr(native, "totalQuantity", None) != 1
                    or isinstance(getattr(native, "auxPrice", None), bool)
                    or getattr(native, "auxPrice", None) != life.selected_stop_price
                    or str(getattr(native, "parentId", None)) != str(parent["broker_order_id"])
                    or getattr(native, "orderRef", None) != "PROTECT|"+life.trade_id
                    or any(type(o.get("filled")) is not int or not 0 <= o["filled"] <= o["requested"] for o in existing)
                    or sum(o["requested"]-o["filled"] for o in existing)+1 > life.filled_qty):
                raise RuntimeError("NATIVE_UNIT_STOP_ALLOCATION_INVALID")
            client = self._native_callback_client()
            if "unit_connection_epoch" not in parent:
                parent["unit_connection_epoch"] = client._position_connection_epoch
                parent["unit_client_id"] = client.client_id
            leg.broker_order_id = str(broker_id)
            initial = parent["request"]
            request = BrokerOrderRequest(client_order_id=leg.leg_id, symbol=parent["symbol"], direction="SELL",
                quantity=1, order_type="STP", trader_type=initial.get("trader_type"),
                strategy_name=initial.get("strategy_name"), setup_family_id=initial.get("setup_family_id"),
                trigger_id=initial.get("trigger_id"), target_model=initial.get("target_model"),
                relationship_context=({"relationship_id": plan.relationship_id, "action": "EXIT", "protective_stop_fill": True}
                    if plan is not None else None))
            orders[leg.leg_id] = {"request": asdict(request), "decision_id": parent["decision_id"],
                "account": parent["account"], "mode": parent["mode"], "symbol": parent["symbol"], "side": "SELL",
                "requested": 1, "filled": 0, "notional": 0., "terminal": False, "status": "DISPATCH_UNCERTAIN",
                "broker_order_id": str(broker_id), "protection_parent_order_id": parent_id,
                "protection_trade_id": life.trade_id, "close_role": "PROTECTION"}
            if plan is not None:
                orders[leg.leg_id].update(action="EXIT", owner_effect_version=1)
            parent["protection_trade_id"] = life.trade_id
            parent["security_id"] = owned.con_id
            parent["protection_confirmed"] = False
            self._save_selected_orders(parent_id)
            self._validate_native_binding(leg.leg_id, self._selected_order_records()[leg.leg_id], {})
            if (not self._native_callback_client().isConnected()
                    or not 0 <= (datetime.now(timezone.utc)-position_evidence.completed_at).total_seconds() <= get_ibkr_snapshot_max_age_seconds()):
                raise RuntimeError("NATIVE_UNIT_STOP_CLIENT_OR_POSITION_EXPIRED")
            allocated.append(str(broker_id))
        response = self._provider.place_stop_order(symbol=life.symbol, side="SELL", quantity=1,
            stop_price=life.selected_stop_price, trade_id=life.trade_id,
            parent_order_id=parent["broker_order_id"], before_submit=before_submit, con_id=owned.con_id)
        if len(allocated) != 1 or str(response.get("broker_order_id")) != allocated[0]:
            raise RuntimeError("NATIVE_UNIT_STOP_ALLOCATION_UNCONFIRMED")
        # A return is not independent confirmation; no retries or generic repair.

    @staticmethod
    def _unit_quantity_matches(value, expected):
        # Same integral/finite rule as cumulative fill ingestion; no truncation.
        try:
            return (not isinstance(value, bool) and math.isfinite(float(value))
                and float(value) == int(value) == expected)
        except (TypeError, ValueError, OverflowError):
            return False

    def _confirm_selected_unit_stops(self, life, inventory, *, allow_managed=False):
        """Confirm retained protective facts; never submit/cancel/resize an order."""
        for leg in life.stop_legs:
            leg.independently_confirmed = False
        for leg in life.stop_legs:
            child = self._selected_order_records().get(leg.leg_id)
            if (child is None or type(leg.quantity) is not int or leg.quantity != 1
                    or type(leg.filled_quantity) is not int or not 0 <= leg.filled_quantity <= 1
                    or type(child.get("filled")) is not int or child["filled"] != leg.filled_quantity
                    or (child.get("terminal") and leg.filled_quantity < leg.quantity)):
                return None
        remaining = [leg for leg in life.stop_legs if leg.quantity > leg.filled_quantity]
        if (not remaining or sum(leg.quantity-leg.filled_quantity for leg in remaining) != life.filled_qty
                or len({leg.broker_order_id for leg in life.stop_legs}) != len(life.stop_legs)):
            return None
        remaining_ids = {str(leg.broker_order_id) for leg in remaining}
        if any(row.symbol == life.symbol and row.metadata.get("side") not in {"BUY", "SELL"}
                and row.status.upper() not in {"FILLED", "CANCELLED", "CANCELED", "REJECTED"} for row in inventory):
            return None
        if any(row.symbol == life.symbol and row.metadata.get("side") == "SELL"
                and row.status.upper() not in {"FILLED", "CANCELLED", "CANCELED", "REJECTED"}
                and str(row.order_id) not in remaining_ids for row in inventory):
            return None  # No independent overlapping sell may be ignored.
        for leg in remaining:
            child = self._selected_order_records().get(leg.leg_id)
            if child is None:
                return None
            parent, _ = self._native_protection_owner(child)
            managed = bool(parent.get("unit_profit_exit") or parent.get("pmh_failure_exit") or parent.get("stop_price_revision"))
            client = self._native_callback_client()
            if managed:
                if (type(parent.get("unit_connection_epoch")) is not int
                        or parent["unit_connection_epoch"] != client._position_connection_epoch
                        or parent.get("unit_client_id") != client.client_id):
                    return None
                facts = client.cached_order_status(int(child["broker_order_id"]))
                if facts:
                    self._validate_native_binding(leg.leg_id, child, facts)
                    if (facts.get("broker_error_code") or str(facts.get("status", "")).upper()
                            not in {"SUBMITTED", "PRESUBMITTED"}
                            or not self._unit_quantity_matches(facts.get("filled"), child["filled"])
                            or not self._unit_quantity_matches(facts.get("remaining"), child["requested"]-child["filled"])
                            or ("clientId" in facts and facts["clientId"] != parent["unit_client_id"])):
                        return None  # Pending/changed/unaccounted callbacks are not an ack.
            rows = [row for row in inventory if str(row.order_id) == str(leg.broker_order_id)]
            if len(rows) != 1:
                return None
            row = rows[0];meta = row.metadata
            if (managed or parent["request"].get("relationship_context")) and (
                    meta.get("account") != parent["account"] or meta.get("client_id") != parent["unit_client_id"]
                    or client._position_connection_epoch != parent.get("unit_connection_epoch")) :
                return None
            if (row.symbol != life.symbol or row.status.upper() not in {"SUBMITTED", "PRESUBMITTED"}
                    or meta.get("side") != "SELL"
                    or type(meta.get("native_quantity")) is bool or meta.get("native_quantity") != 1
                    or not (row.order_type.upper() == "STP"
                        and (child.get("unit_amendment") or {}).get("status") != "MKT_CONFIRMED"
                        and not isinstance(meta.get("stop_price"), bool) and meta.get("stop_price") == ((child["stop_price_revision"]["proposed_price"]
                            if child.get("stop_price_revision", {}).get("status") in {"DISPATCH_UNCERTAIN", "CONFIRMED"}
                            else child.get("stop_price_revision", {}).get("previous_confirmed_price",life.selected_stop_price)))
                        or (allow_managed and row.order_type.upper() == "MKT" and (child.get("unit_amendment") or {}).get("status") in {"DISPATCH_UNCERTAIN", "MKT_CONFIRMED"}
                            and leg.close_role in {"REDUCTION", "FAILURE"}))
                    or row.parent_order_id != str(parent["broker_order_id"])
                    or meta.get("order_ref") != "PROTECT|"+life.trade_id
                    or type(meta.get("con_id")) is not int or meta["con_id"] <= 0
                    or (parent.get("security_id") is not None and meta["con_id"] != parent["security_id"])):
                return None
        security_ids = {row.metadata["con_id"] for row in inventory if str(row.order_id) in {str(leg.broker_order_id) for leg in remaining}}
        if len(security_ids) != 1:
            return None
        for leg in remaining:
            leg.status = "SUBMITTED"
            row = next(row for row in inventory if str(row.order_id) == str(leg.broker_order_id))
            leg.independently_confirmed = row.order_type.upper() == "STP"
            if leg.independently_confirmed:
                leg.last_confirmed_effective_stop_price = row.metadata["stop_price"]
                revision = self._selected_order_records()[leg.leg_id].get("stop_price_revision")
                if revision:
                    if revision["status"] == "DISPATCH_UNCERTAIN" and row.metadata["stop_price"] == revision["proposed_price"]:
                        revision["status"] = "CONFIRMED"
                        revision["confirmed_observed_at"] = datetime.now(timezone.utc).isoformat()
                        revision["confirmation_kind"] = "MATCHED_COMPLETE_INVENTORY_PRICE_NOT_NATIVE_VERSION"
                    leg.stop_price_revision = dict(revision)
                    leg.independently_confirmed = revision["status"] == "CONFIRMED"
            self._selected_order_records()[leg.leg_id]["status"] = "SUBMITTED"
        if life.state == PositionLifecycleState.PROTECTION_PENDING:
            self.post_fill_lifecycle._transition(life, PositionLifecycleState.PROTECTED, "unit_stops_independently_confirmed")
        return life.filled_qty

    def _retain_native_selected_stops(self) -> None:
        for parent_id, parent in list(self._selected_order_records().items()):
            if parent.get("side") not in {"LONG", "BUY"} or not parent.get("protection_confirmed"):
                continue
            life = self.post_fill_lifecycle.get_trade(parent.get("protection_trade_id") or parent_id)
            if life is None or not life.preserve_selected_protection or life.target is not None or life.stop is None:
                continue  # Existing non-selected/targeted policies are outside this callback seam.
            try:
                self._validate_native_binding(parent_id, parent, {})
                if life.selected_stop_units:
                    for leg in life.stop_legs:
                        child = self._selected_order_records().get(leg.leg_id)
                        if child is None:
                            raise RuntimeError("NATIVE_UNIT_STOP_NOT_RETAINED_BEFORE_DISPATCH")
                        self._native_protection_owner(child)
                    continue
                stop = life.stop
                if not stop.broker_order_id or type(stop.quantity) is not int or stop.quantity <= 0:
                    raise ValueError("NATIVE_PROTECTION_BINDING_INVALID")
                broker_id = str(stop.broker_order_id)
                order_id = f"{parent_id}:stop:{broker_id}"
                if order_id in self._selected_order_records():
                    child = self._selected_order_records()[order_id]
                    self._native_protection_owner(child)
                    continue
                if any(str(other.get("broker_order_id")) == broker_id for other in self._selected_order_records().values()):
                    raise ValueError("CACHED_EXECUTION_DUPLICATE_NATIVE_ID")
                initial = parent["request"]
                request = BrokerOrderRequest(client_order_id=order_id, symbol=parent["symbol"], direction="SELL",
                    quantity=stop.quantity, order_type="STP", trader_type=initial.get("trader_type"),
                    strategy_name=initial.get("strategy_name"), setup_family_id=initial.get("setup_family_id"),
                    trigger_id=initial.get("trigger_id"), target_model=initial.get("target_model"))
                retained = {"request": asdict(request), "decision_id": parent["decision_id"], "account": parent["account"],
                    "mode": parent["mode"], "symbol": parent["symbol"], "side": "SELL", "requested": stop.quantity,
                    "filled": 0, "notional": 0., "terminal": False, "status": "SUBMITTED", "broker_order_id": broker_id,
                    "protection_parent_order_id": parent_id, "protection_trade_id": life.trade_id}
                self._native_protection_owner(retained)
                pending_identity = parent.pop("pending_initial_stop_identity", None)
                if pending_identity is not None and (
                        pending_identity["order_id"] == broker_id
                        and pending_identity["parent_order_id"] == str(parent["broker_order_id"])
                        and pending_identity["account"] == parent["account"]
                        and pending_identity["client_id"] == parent["native_client_id"]
                        and pending_identity["con_id"] == parent["security_id"]
                        and pending_identity["order_ref"] == "PROTECT|" + life.trade_id
                        and pending_identity["quantity"] == stop.quantity
                        and pending_identity["stop_price"] == stop.trigger_price):
                    retained["broker_perm_id"] = pending_identity["perm_id"]
                self._native_orders[order_id] = retained
                self._save_native_orders()  # Retain the existing broker order; never dispatch a new stop/exit.
            except BaseException:
                self._quarantine_native_update(parent)
                raise

    def _quarantine_native_update(self, order, facts=None) -> None:
        if isinstance(facts, dict):
            def retained(value):
                if isinstance(value, float) and not math.isfinite(value):
                    return {"invalid_number": str(value)}
                if value is None or isinstance(value, (bool, int, float)):
                    return value
                if isinstance(value, str):
                    return value if len(value) <= 256 else {"prefix": value[:256], "truncated": True}
                return {"invalid_type": type(value).__name__[:64]}
            order["unresolved_update"] = {key: retained(facts[key]) for key in
                ("status", "filled", "remaining", "avgFillPrice", "symbol", "side", "account", "client_order_id", "orderId", "decision_id", "parentId", "orderRef") if key in facts}
        order["quarantine"] = "CALLBACK_PROCESSING_UNRESOLVED"
        self._mark_capital_recovery_failed("NATIVE_ORDER_PROCESSING_UNRESOLVED")
        self._native_quarantined = True
        self._failsafe_block_new_entries = True
        self._save_selected_orders(order["request"]["client_order_id"])

    def _validate_cached_order_enumeration(self, items, plans):
        identities = [str(o["broker_order_id"]) for _,_,o in items if o.get("broker_order_id")]
        standalone_ids = {o.get("broker_order_id") for o in self._native_orders.values() if o.get("broker_order_id")}
        protection_ids = [str(p.protection_broker_order_id) for p in plans if p.protection_broker_order_id]
        if (len(identities) != len(set(identities)) or len({oid for _,oid,_ in items}) != len(items)
                or len(protection_ids) != len(set(protection_ids))
                or any(identity in standalone_ids for identity in protection_ids)):
            raise ValueError("CACHED_EXECUTION_DUPLICATE_NATIVE_ID")

    def _collect_quarantined_revision_fills(self, *, result_processor):
        """Read-only continuation of SAME live-process retained protection fills.

        No order reconstruction/recovery, new entry/protection, version promotion
        or discretionary write. Unknown accounting commits still veto replay.
        """
        from src.strategies.ross_momentum.strategy_policy import STANDALONE_MICRO_COST_TIGHTENING_PROFILE, STANDALONE_BULL_COST_TIGHTENING_PROFILE
        roots = [(oid,root) for oid,root in self._native_orders.items()
            if root.get("side") in {"LONG","BUY"} and root.get("quarantine")
            and root.get("stop_price_revision",{}).get("profile") in {
                "STOP_REVISION_PREREQUISITE",STANDALONE_MICRO_COST_TIGHTENING_PROFILE,STANDALONE_BULL_COST_TIGHTENING_PROFILE}]
        if (not roots or not self._native_loaded or self._native_state is None
                or self._native_orders != self._native_state.get("orders")
                or getattr(self,"_native_revision_fill_drain",False)
                or getattr(self,"_native_unit_update_batch",False) or not callable(result_processor)
                or any(row.get("cached_update_in_progress") or row.get("owner_effect_pending")
                    or row.get("lifecycle_application_rejected") for row in self._native_orders.values())):
            raise RuntimeError("NATIVE_ORDER_RECOVERY_REQUIRED")
        reader = getattr(self._provider,"cached_order_update",None)
        if not callable(reader):
            raise RuntimeError("NATIVE_REVISION_FILL_READER_UNAVAILABLE")
        self._native_revision_fill_drain = self._native_unit_update_batch = True
        results = []
        try:
            retained_lives = {oid:self.post_fill_lifecycle.get_trade(oid) for oid,_ in roots}
            def validate_frame():
                if self._native_orders != self._native_state.get("orders"):
                    raise RuntimeError("NATIVE_REVISION_FILL_COMMITTED_BINDING_CHANGED")
                plans = list(getattr(getattr(self,"relationship_manager",None),"_relationship_plans",{}).values())
                entries = [(p,oid,row) for p in plans for oid,row in p.orders.items()]
                entries += [(None,oid,row) for oid,row in self._native_orders.items()]
                self._validate_cached_order_enumeration(entries,plans)
                # Recheck ALL owners after each reader, before any accounting save.
                for oid,root in roots:
                    self._validate_native_binding(oid,root,{},accounting_only=True)
                    life = self.post_fill_lifecycle.get_trade(oid)
                    revision = root["stop_price_revision"]
                    if (life is not retained_lives[oid] or life is None or life.avg_fill_price != revision["entry_fill_price"]
                            or life.selected_stop_price != revision["original_stop"]
                            or life.selected_stop_price != root["request"].get("stop_loss_price")
                            or revision["invalidation"] != root["request"].get("invalidation_level")
                            or life.target is not None or not life.preserve_selected_protection):
                        raise RuntimeError("NATIVE_REVISION_FILL_BASIS_CHANGED")
                    for child_id,child in self._native_orders.items():
                        if child.get("protection_parent_order_id")==oid:
                            self._validate_native_binding(child_id,child,{},accounting_only=True)
            validate_frame()
            for oid,root in roots:
                self._validate_native_binding(oid,root,{},accounting_only=True)
                life = self.post_fill_lifecycle.get_trade(oid)
                if (life is None or not life.selected_stop_units or not root.get("terminal")
                        or root["filled"] != root["requested"]):
                    raise RuntimeError("NATIVE_REVISION_FILL_OWNER_UNAVAILABLE")
                root["protection_confirmed"] = root["unit_close_coverage_confirmed"] = False
                for leg in life.stop_legs:
                    leg.independently_confirmed = False
                self._save_native_orders()
                for leg in life.stop_legs:
                    child = self._native_orders.get(leg.leg_id)
                    if child is None or child.get("protection_parent_order_id") != oid:
                        raise RuntimeError("NATIVE_REVISION_FILL_CHILD_UNAVAILABLE")
                    facts = dict(reader(child["broker_order_id"]) or {})
                    validate_frame()  # A blocking reader cannot bless any sibling.
                    self._validate_native_binding(leg.leg_id,child,facts,accounting_only=True)
                    if facts:
                        result = self._consume_cached_order(None,leg.leg_id,child,facts,result_processor)
                        if result is not None:
                            results.append(result)
            return results
        finally:
            # Neither uncertainty nor capital/failsafe latches are cleared.
            self._native_revision_fill_drain = self._native_unit_update_batch = False

    def collect_relationship_updates(self, *, result_processor=None, shutdown_entry=None):
        # One live owner/frame across normal and quarantined factual accounting.
        # Atomic setdefault also supports existing __new__ inspection fixtures;
        # never clear quarantine or wait on another callback frame.
        from threading import Lock
        lock = getattr(self,"_native_callback_lock",None)
        if lock is None:
            lock = self.__dict__.setdefault("_native_callback_lock",Lock())
        if not lock.acquire(blocking=False):
            raise RuntimeError("NATIVE_UNIT_CALLBACK_REENTRANCY")
        try:
            if shutdown_entry is not None:
                order_id, facts = shutdown_entry
                return self._collect_relationship_updates(
                    result_processor=result_processor, cached_updates={order_id: facts})
            return self._collect_selected_order_updates(result_processor=result_processor)
        finally:
            lock.release()

    def _collect_selected_order_updates(self, *, result_processor=None):
        units = [(oid, parent) for oid, parent in self._selected_order_records().items()
            if parent.get("side") in {"BUY", "LONG"} and (parent.get("request", {}).get("selected_stop_units")
                or parent.get("unit_initial_protection_profile"))]
        if not units:
            return self._collect_relationship_updates(result_processor=result_processor)
        if self._native_quarantined:
            return self._collect_quarantined_revision_fills(result_processor=result_processor)
        if getattr(self, "_native_unit_update_batch", False):
            raise RuntimeError("NATIVE_UNIT_CALLBACK_REENTRANCY")
        self._native_unit_update_batch = True
        try:
            # Validate the previous committed binding before any batch marker
            # save; a marker must never bless an in-memory request mutation.
            unit_parent_ids = {oid for oid, _ in units}
            for oid, order in list(self._selected_order_records().items()):
                if oid in unit_parent_ids or order.get("protection_parent_order_id") in unit_parent_ids:
                    self._validate_native_binding(oid, order, {})
            # New relationship unit enrollment cannot infer cross-order fill
            # chronology from independently accumulated status callbacks. Freeze
            # this cycle's external cache facts before ANY accounting or write.
            relationship_facts = {}
            reader = getattr(self._provider, "cached_order_update", None)
            for parent_id, parent in units:
                plan = self._selected_order_plan(parent_id)
                if plan is None:
                    continue
                if not callable(reader):
                    raise RuntimeError("RELATIONSHIP_UNIT_CALLBACK_READER_UNAVAILABLE")
                for oid, record in plan.orders.items():
                    relationship_facts[oid] = dict(reader(record["broker_order_id"]) or {})
                entry_facts = relationship_facts[parent_id]
                if entry_facts and entry_facts.get("filled") != parent["filled"]:
                    for oid, child in plan.orders.items():
                        child_facts = relationship_facts[oid]
                        if (child.get("protection_parent_order_id") == parent_id and child_facts
                                and child_facts.get("filled") != child["filled"]):
                            self._quarantine_native_update(child, child_facts)
                            self._quarantine_native_update(parent, entry_facts)
                            raise RuntimeError("RELATIONSHIP_UNIT_CROSS_ORDER_CHRONOLOGY_UNAVAILABLE")
            for _, parent in units:
                parent["unit_reconciliation_pending"] = True
            self._save_all_selected_orders()
            results = self._collect_relationship_updates(result_processor=result_processor, cached_updates=relationship_facts)
            inventory = self._pmh_complete_inventory()
            for parent_id, parent in units:
                life = self.post_fill_lifecycle.get_trade(parent.get("protection_trade_id") or parent_id)
                if life is not None and life.filled_qty > 0:
                    if self._confirm_selected_unit_stops(life, inventory, allow_managed=True) is None:
                        raise RuntimeError("NATIVE_UNIT_PROTECTION_REMAINDER_UNVERIFIED")
                    protected = self.post_fill_lifecycle.assess_trade_stop_protection(life.trade_id)["protected"]
                    if not protected and not any(self._selected_order_records()[leg.leg_id].get("unit_amendment")
                            for leg in life.stop_legs if leg.quantity > leg.filled_quantity):
                        raise RuntimeError("NATIVE_UNIT_PROTECTION_REMAINDER_UNVERIFIED")
                    parent["protection_confirmed"] = protected
                    if parent.get("unit_profit_exit") or parent.get("pmh_failure_exit"):
                        parent["unit_close_coverage_confirmed"] = True
                    ids = {str(leg.broker_order_id) for leg in life.stop_legs if leg.quantity > leg.filled_quantity}
                    parent["security_id"] = next(row.metadata["con_id"] for row in inventory if str(row.order_id) in ids)
                action = parent.get("unit_profit_exit")
                if action and all(self._selected_order_records()[leg_id].get("terminal")
                        and self._selected_order_records()[leg_id]["filled"] == 1 for leg_id in action["leg_ids"]):
                    action["status"] = "FILLED"  # Advance, never clear/reuse the reservation.
                    children = [self._selected_order_records()[leg_id] for leg_id in action["leg_ids"]]
                    # These facts come only from committed accounting, never the
                    # order-status label alone. Replays preserve the same stamps.
                    if children and all(child.get("last_accounted_exit_fill_at") for child in children):
                        action["accounted_fill_quantity"] = sum(child["filled"] for child in children)
                        from decimal import Decimal
                        action["accounted_fill_notional"] = str(sum(
                            (Decimal(str(child["notional"])) for child in children), Decimal(0)))
                        action["last_accounted_fill_at"] = max(child["last_accounted_exit_fill_at"] for child in children)
                if life is not None and life.filled_qty == 0 and (action or parent.get("pmh_failure_exit")):
                    parent["unit_close_coverage_confirmed"] = False
                parent.pop("unit_reconciliation_pending", None)
            self._save_all_selected_orders()
            return results
        except BaseException:
            for _, parent in units:
                self._quarantine_native_update(parent)
            raise
        finally:
            self._native_unit_update_batch = False

    def _collect_relationship_updates(self, *, result_processor: Callable[[ExecutionResult], None] | None = None, cached_updates=None) -> list[ExecutionResult]:
        """Single enumeration of retained relationship and standalone callbacks."""
        manager = getattr(self, "relationship_manager", None)
        plans = list(manager._relationship_plans.values()) if manager else []
        entries = [(p, oid, o) for p in plans for oid, o in p.orders.items()]
        entries += [(None, oid, o) for oid, o in self._native_orders.items()]
        if any(o.get("cached_update_in_progress") or o.get("lifecycle_application_rejected") or o.get("owner_effect_pending") for _,_,o in entries):
            raise RuntimeError("CACHED_EXECUTION_UPDATE_RECOVERY_REQUIRED")
        if self._native_orders or (self.run_mode == RunMode.PAPER and self._provider is not None and callable(getattr(self._provider, "is_live", None)) and self._provider.is_live()):
            self._load_native_orders()
        self._validate_cached_order_enumeration(entries,plans)
        for plan in plans:
            manager.cancel_excess_milestone_orders(plan)
            if plan.pending_stop_resize:
                life = self.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
                if life is not None and life.filled_qty > 0 and not life.selected_stop_units:
                    self.post_fill_lifecycle.update_selected_exposure(trade_id=life.trade_id,
                        filled_qty=life.filled_qty, avg_fill_price=life.avg_fill_price)
                self._failsafe_block_new_entries = True
            if plan.pending_stop_cancel and self._provider is not None:
                try:
                    self._provider.cancel_order(broker_order_id=plan.pending_stop_cancel)
                except Exception:
                    self._failsafe_block_new_entries = True
        reader = getattr(self._provider, "cached_order_update", None)
        if not callable(reader):
            return []
        for plan in plans:
            self._retain_relationship_stop_fill(plan, reader)
        self._retain_native_selected_stops()
        entries = [(p,oid,o) for p in plans for oid,o in list(p.orders.items())]
        entries += [(None,oid,o) for oid,o in list(self._native_orders.items())]
        self._validate_cached_order_enumeration(entries,plans)
        results = []
        for plan,order_id,order in entries:
            checkpoint()
            if plan is not None and order.get("release_reservation") and order.get("request"):
                request = BrokerOrderRequest(**order["request"])
                self._release_strategy_allocation_for_order(request, reason="SUBMISSION_RECONCILED_ABSENT")
                self._release_capital_for_order(request, reason="SUBMISSION_RECONCILED_ABSENT")
                order["release_reservation"] = False
                manager._save_relationship_state()
            if not order.get("broker_order_id") or not order.get("request"):
                continue
            facts = None
            try:
                if plan is None or order.get("protection_parent_order_id") or order.get("request", {}).get("selected_stop_units"):
                    self._validate_native_binding(order_id, order, {})
                facts = cached_updates[order_id] if cached_updates is not None and order_id in cached_updates else reader(order["broker_order_id"])
                if not facts:
                    if (plan is None and order.get("protection_parent_order_id") and (order["filled"]
                            or self._native_orders[order["protection_parent_order_id"]].get("pmh_failure_exit"))):
                        _, life = self._native_protection_owner(order)
                        self._verify_native_remaining_stop(order, life, order["filled"])
                    continue
                if (getattr(self, "_paper_release", None) is not None and plan is None
                        and not order.get("protection_parent_order_id") and not order["terminal"]
                        and (cached_updates is None or order_id not in cached_updates)
                        and str(facts.get("status") or "").upper() in {
                            "CANCELLED", "CANCELED", "APICANCELLED", "REJECTED", "INACTIVE"
                        } and facts.get("filled") == 0):
                    # Keep the reservation and the entry owner alive. A zero
                    # cancellation status alone cannot settle a late fill.
                    continue
                if plan is None or order.get("protection_parent_order_id") or order.get("request", {}).get("selected_stop_units"):
                    self._validate_native_binding(order_id, order, facts)
                checkpoint()
                result = self._consume_cached_order(plan, order_id, order, facts, result_processor)
            except BaseException:
                if plan is None or order.get("protection_parent_order_id") or order.get("request", {}).get("selected_stop_units"):
                    self._quarantine_native_update(order, facts)
                raise
            if result is not None:
                results.append(result)
        self._drain_native_canonical_feedback()
        return results

    def _get_open_trades_for_symbol(self, symbol: str) -> list[str]:
        return self.post_fill_lifecycle._get_open_trades_for_symbol(symbol)

    def _run_live_probe_exit_if_needed(self, request: BrokerOrderRequest, result: ExecutionResult) -> None:
        if self.run_mode != RunMode.LIVE:
            return
        if not bool(get_config("LIVE_EXECUTION_PROBE_MODE")):
            return
        if str(request.strategy_name or "").upper() != "LIVE_EXECUTION_PROBE":
            return
        if str(request.direction).upper() != "LONG":
            return
        filled_quantity = int(getattr(result, "filled_quantity", 0) or 0)
        if filled_quantity <= 0:
            return

        hold_seconds = int(get_config("PROBE_HOLD_SECONDS") or 60)
        print(f"[PROBE][FILLED] symbol={request.symbol} qty={filled_quantity}")
        print(f"[PROBE][HOLD] symbol={request.symbol} seconds={hold_seconds}")
        time.sleep(max(0, hold_seconds))
        exit_order = BrokerOrderRequest(
            client_order_id=f"{request.client_order_id}-EXIT",
            symbol=request.symbol,
            direction="SELL",
            quantity=filled_quantity,
            order_type="MKT",
            trader_type=request.trader_type,
            strategy_name=request.strategy_name,
            attempt_number=1,
            created_tick=request.created_tick,
            stop_loss_price=None,
            take_profit_price=None,
            pattern_name=request.pattern_name,
            invalidation_level=request.invalidation_level,
            next_retry_tick=None,
        )
        print(f"[PROBE][EXIT_INTENT] symbol={request.symbol} side=SELL close_position=True")
        print(f"[PROBE][SELL] symbol={request.symbol} qty={filled_quantity}")
        self._record_order_stage(request.client_order_id, "EXIT")
        exit_result = self._provider.place_order(exit_order)
        self._confirm_broker_ack(exit_order, exit_result)
        self._record_fill_and_position(exit_order, exit_result)
        print(
            f"[PROBE][CLOSED] symbol={request.symbol} status={getattr(exit_result, 'status', 'UNKNOWN')}"
        )

    def _record_order_stage(self, client_order_id: str, stage: str) -> None:
        stages = self._order_trace_stages.setdefault(client_order_id, set())
        stages.add(stage)

    def _validate_trace_integrity(self, client_order_id: str) -> None:
        required = {"SUBMIT", "ACK", "FILL"}
        if client_order_id in self._require_exit_stage:
            required.add("EXIT")
        stages = self._order_trace_stages.get(client_order_id, set())
        missing = sorted(required - stages)
        if missing:
            self.execution_integrity_flag = True
            print(
                f"[EXECUTION][INTEGRITY] order_id={client_order_id} "
                f"missing_stages={','.join(missing)} execution_integrity_flag=True"
            )

    def _log_ibkr_status(self, request: BrokerOrderRequest, result: ExecutionResult) -> None:
        normalized = str(getattr(result, "status", "UNKNOWN") or "UNKNOWN")
        ibkr_order_id = getattr(result, "ibkr_order_id", None)
        order_id_display = ibkr_order_id if ibkr_order_id is not None else "MISSING"
        print(f"[EXECUTION][IBKR] order_id={order_id_display} status={normalized}")
        print(
            f"[IBKR][ORDER_STATUS] order_id={order_id_display} "
            f"symbol={request.symbol} status={normalized}"
        )
        if normalized == "Filled" and getattr(result, "filled_quantity", 0) > 0:
            print(f"[EXECUTION][IBKR] order_id={order_id_display} status=FILLED")
        if normalized in {"BLOCKED", "FAILED", "REJECTED", "TIMED_OUT"}:
            print(
                f"[IBKR][ORDER_ERROR] order_id={order_id_display} "
                f"symbol={request.symbol} status={normalized}"
            )
            print(f"[EXECUTION][IBKR] order_id={order_id_display} status=REJECTED")
            reason = getattr(result, "rejection_reason", None) or getattr(result, "rationale", None) or "UNKNOWN"
            code = getattr(result, "broker_error_code", None) or "UNKNOWN"
            print(f"[EXECUTION][REJECT] symbol={request.symbol} reason={reason} code={code}")
            self._execution_log(
                "REJECT",
                symbol=request.symbol,
                strategy_id=request.strategy_name,
                run_mode=self.run_mode.value,
                side=request.direction,
                qty=request.quantity,
                broker_order_id=order_id_display,
                status=normalized,
                reason=reason,
            )
        if normalized in {"CANCELLED", "CANCELED"}:
            print(f"[EXECUTION][IBKR] order_id={order_id_display} status=CANCELLED")

    def _release_strategy_allocation_for_decision(self, risk_decision: RiskDecision, *, reason: str) -> None:
        decision_id = getattr(risk_decision, "strategy_allocation_decision_id", None)
        if not decision_id:
            return
        self.strategy_allocation_authority.release_reservation(
            decision_id=decision_id,
            reason=reason,
        )

    def _release_strategy_allocation_for_order(self, request: BrokerOrderRequest, *, reason: str) -> None:
        decision_id = self._strategy_allocation_decisions_by_order_id.get(request.client_order_id)
        if not decision_id:
            return
        self.strategy_allocation_authority.release_reservation(
            decision_id=decision_id,
            order_id=request.client_order_id,
            reason=reason,
        )

    def _release_strategy_allocation_for_terminal_result(
        self,
        request: BrokerOrderRequest,
        result: ExecutionResult,
        *,
        retry_enqueued: bool = False,
    ) -> None:
        native = self._native_orders.get(request.client_order_id)
        if native is not None and (not native.get("broker_order_id") or str(result.status).upper() not in {"FILLED", "REJECTED", "CANCELLED", "CANCELED", "INACTIVE"}):
            return
        if bool(getattr(result, "retry_scheduled", False)) and retry_enqueued:
            return
        if bool(getattr(result, "retry_scheduled", False)) and not retry_enqueued:
            self._release_strategy_allocation_for_order(request, reason="RETRY_NOT_SCHEDULED")
            return
        if int(getattr(result, "filled_quantity", 0) or 0) > 0 and not request.relationship_context and native is None:
            return
        status = str(getattr(result, "status", "") or "").upper()
        if (status in {"BLOCKED", "FAILED", "REJECTED", "CANCELLED", "CANCELED", "EXPIRED", "NOT_FILLED", "TIMED_OUT"}
                or ((request.relationship_context or native is not None) and (status == "INACTIVE"
                    or (status == "SIMULATED" and not bool(getattr(result, "retry_scheduled", False)))))):
            self._release_strategy_allocation_for_order(request, reason=f"ORDER_{status}")

    def _release_capital_for_order(self, request: BrokerOrderRequest, *, reason: str) -> None:
        decision_id = self._capital_decisions_by_order_id.get(request.client_order_id)
        if not decision_id:
            return
        self.capital_authority.release_reservation(
            decision_id=decision_id,
            order_id=request.client_order_id,
            reason=reason,
        )

    def _release_capital_for_terminal_result(
        self,
        request: BrokerOrderRequest,
        result: ExecutionResult,
        *,
        retry_enqueued: bool = False,
    ) -> None:
        native = self._native_orders.get(request.client_order_id)
        if native is not None and (not native.get("broker_order_id") or str(result.status).upper() not in {"FILLED", "REJECTED", "CANCELLED", "CANCELED", "INACTIVE"}):
            return
        if bool(getattr(result, "retry_scheduled", False)) and retry_enqueued:
            return
        if bool(getattr(result, "retry_scheduled", False)) and not retry_enqueued:
            self._release_capital_for_order(request, reason="RETRY_NOT_SCHEDULED")
            return
        if int(getattr(result, "filled_quantity", 0) or 0) > 0 and not request.relationship_context and native is None:
            return
        status = str(getattr(result, "status", "") or "").upper()
        if (status in {"BLOCKED", "FAILED", "REJECTED", "CANCELLED", "CANCELED", "EXPIRED", "NOT_FILLED", "TIMED_OUT"}
                or ((request.relationship_context or native is not None) and (status == "INACTIVE"
                    or (status == "SIMULATED" and not bool(getattr(result, "retry_scheduled", False)))))):
            self._release_capital_for_order(request, reason=f"ORDER_{status}")

    def _convert_capital_for_fill(
        self,
        request: BrokerOrderRequest,
        *,
        filled_quantity: int,
        fill_price: float,
        effect_evidence: dict | None = None,
    ) -> None:
        decision_id = self._capital_decisions_by_order_id.get(request.client_order_id)
        self.capital_authority.convert_reservation_to_exposure(
            decision_id=decision_id,
            order_id=request.client_order_id,
            symbol=request.symbol,
            strategy_id=request.strategy_name,
            fill_quantity=filled_quantity,
            fill_price=fill_price,
            trade_id=request.client_order_id,
            reason="ENTRY_FILL",
            **({"effect_evidence": effect_evidence} if effect_evidence is not None else {}),
        )

    def _convert_strategy_allocation_for_fill(
        self,
        request: BrokerOrderRequest,
        *,
        filled_quantity: int,
        fill_price: float,
        effect_evidence: dict | None = None,
    ) -> None:
        decision_id = self._strategy_allocation_decisions_by_order_id.get(request.client_order_id)
        self.strategy_allocation_authority.convert_reservation_to_exposure(
            decision_id=decision_id,
            order_id=request.client_order_id,
            strategy_id=request.strategy_name,
            symbol=request.symbol,
            fill_quantity=filled_quantity,
            fill_price=fill_price,
            trade_id=request.client_order_id,
            reason="ENTRY_FILL",
            **({"effect_evidence": effect_evidence} if effect_evidence is not None else {}),
        )

    def _clamp_order_quantity(self, quantity: int, *, symbol: str) -> int:
        if self.max_shares_per_order is None:
            return quantity
        clamped = min(max(1, int(quantity)), int(self.max_shares_per_order))
        if clamped != quantity:
            print(
                "[RISK][MICRO_CLAMP] "
                f"symbol={symbol} requested_qty={quantity} clamped_qty={clamped} "
                f"max_shares_per_order={self.max_shares_per_order}"
            )
        return clamped

    def _effective_quantity_from_risk_decision(self, risk_decision: Optional[RiskDecision]) -> int:
        if risk_decision is None:
            return 0
        raw_quantity = int(getattr(risk_decision, "max_position_size", 0) or 0)
        if str(getattr(risk_decision, "strategy_name", "")).upper() == "LIVE_EXECUTION_PROBE":
            raw_quantity = 1
        normalized_quantity = max(1, raw_quantity)
        return self._clamp_order_quantity(normalized_quantity, symbol=risk_decision.symbol)

    def _blocked_execution_from_risk_decision(
        self, risk_decision: Optional[RiskDecision], rationale: str = "EXECUTION_DISABLED"
    ) -> ExecutionResult:
        if risk_decision is None:
            symbol = "UNKNOWN"
            trader_type = "MANUAL"
            direction = "UNKNOWN"
            quantity = 0
            strategy_name = "UNKNOWN"
        else:
            symbol = risk_decision.symbol
            trader_type = risk_decision.trader_type
            direction = risk_decision.direction
            quantity = self._effective_quantity_from_risk_decision(risk_decision)
            strategy_name = risk_decision.strategy_name

        self.event_collector.emit(
            event_type="ORDER_BLOCKED_READONLY",
            source="ExecutionEngine",
            payload={
                "symbol": symbol,
                "trader_type": trader_type,
                "strategy_name": strategy_name,
                "direction": direction,
                "requested_quantity": quantity,
                "run_mode": self.run_mode.value,
                "execution_enabled": self.execution_enabled,
                "readonly_enabled": get_ibkr_readonly_enabled(),
                "reason": rationale,
            },
        )
        self._execution_log(
            "STATE_UPDATE",
            symbol=symbol,
            intent_id=getattr(risk_decision, "intent_id", None) if risk_decision else None,
            strategy_id=strategy_name,
            run_mode=self.run_mode.value,
            side=direction,
            qty=quantity,
            status="BLOCKED",
            reason=rationale,
        )
        return ExecutionResult(
            symbol=symbol,
            trader_type=trader_type,
            attempted=False,
            status="BLOCKED",
            rationale=rationale,
            direction=direction,
            quantity=quantity,
            stop_loss_price=getattr(risk_decision, "stop_loss_price", None),
            take_profit_price=getattr(risk_decision, "take_profit_price", None),
            requested_quantity=quantity,
            filled_quantity=0,
            remaining_quantity=quantity,
            fill_status="NONE",
            note=rationale,
            rejection_reason=rationale,
        )

    def _blocked_execution_from_request(
        self, request: BrokerOrderRequest, *, rationale: str = "EXECUTION_DISABLED"
    ) -> ExecutionResult:
        self.event_collector.emit(
            event_type="ORDER_BLOCKED_READONLY",
            source="ExecutionEngine",
            payload={
                "symbol": request.symbol,
                "trader_type": request.trader_type or "UNKNOWN",
                "strategy_name": request.strategy_name or "UNKNOWN",
                "direction": request.direction,
                "requested_quantity": request.quantity,
                "run_mode": self.run_mode.value,
                "execution_enabled": self.execution_enabled,
                "readonly_enabled": get_ibkr_readonly_enabled(),
                "reason": rationale,
            },
        )
        self._execution_log(
            "STATE_UPDATE",
            symbol=request.symbol,
            strategy_id=request.strategy_name,
            run_mode=self.run_mode.value,
            side=request.direction,
            qty=request.quantity,
            status="BLOCKED",
            reason=rationale,
        )
        return ExecutionResult(
            symbol=request.symbol,
            trader_type=request.trader_type or "UNKNOWN",
            attempted=False,
            status="BLOCKED",
            rationale=rationale,
            direction=request.direction,
            quantity=request.quantity,
            stop_loss_price=request.stop_loss_price,
            take_profit_price=request.take_profit_price,
            requested_quantity=request.quantity,
            filled_quantity=0,
            remaining_quantity=request.quantity,
            fill_status="NONE",
            note=rationale,
            rejection_reason=rationale,
            attempt_number=request.attempt_number,
            client_order_id=request.client_order_id,
            retry_scheduled=False,
            next_retry_tick=None,
        )

    def _schedule_retry(self, request: BrokerOrderRequest, result: ExecutionResult) -> bool:
        if request.relationship_context or request.client_order_id in self._native_orders:
            return False  # reconciliation owns any remaining logical action
        if not self.execution_enabled:
            return False
        if not getattr(result, "retry_scheduled", False) or result.next_retry_tick is None:
            return False

        next_attempt = request.attempt_number + 1
        max_attempts = self._max_attempts(request.trader_type or "")
        if next_attempt > max_attempts:
            print(
                f"[RETRY] id={request.client_order_id} reached max attempts; not scheduling further retries."
            )
            return False

        self._assert_execution_enabled_for_order_construction("retry schedule")
        scheduled_request = BrokerOrderRequest(
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            direction=request.direction,
            quantity=request.quantity,
            order_type=request.order_type,
            trader_type=request.trader_type,
            strategy_name=request.strategy_name,
            attempt_number=next_attempt,
            created_tick=result.next_retry_tick,
            stop_loss_price=request.stop_loss_price,
            take_profit_price=request.take_profit_price,
            pattern_name=request.pattern_name,
            invalidation_level=request.invalidation_level,
            next_retry_tick=result.next_retry_tick,
            setup_family_id=request.setup_family_id,
            trigger_id=request.trigger_id,
            target_model=request.target_model,
            relationship_context=request.relationship_context,
        )
        self.pending_book.add(scheduled_request)
        print(
            f"[PENDING] Added retry for id={request.client_order_id} "
            f"attempt={next_attempt} tick={result.next_retry_tick}"
        )
        return True

    def _assert_execution_enabled_for_order_construction(self, context: str) -> None:
        if not self.execution_enabled:
            raise RuntimeError(
                "Execution disabled: order construction blocked "
                f"(context={context})."
            )

    def emit_cycle_execution_summary(self) -> None:
        orders_submitted = self.event_collector.cycle_count("ORDER_SUBMISSION_ATTEMPTED")
        orders_acknowledged = self.event_collector.cycle_count("ORDER_SUBMITTED_ACK")
        orders_filled = self.event_collector.cycle_count("ORDER_FILL_RECORDED")
        orders_rejected = (
            self.event_collector.cycle_count("ORDER_SUBMISSION_FAILED")
            + self.event_collector.cycle_count("ORDER_SUBMISSION_BLOCKED")
        )
        print(
            "[EXECUTION_SUMMARY]\n"
            f"orders_submitted={orders_submitted}\n"
            f"orders_acknowledged={orders_acknowledged}\n"
            f"orders_filled={orders_filled}\n"
            f"orders_rejected={orders_rejected}\n"
            f"orders_simulated={self.event_collector.cycle_count('ORDER_SIMULATED')}"
        )

    def complete_trade(self, symbol: str, trader_type: str) -> None:
        """
        Teaching helper to remove an active trade when a lifecycle ends.

        No broker integration; purely updates the in-memory registry.
        """

        self.trade_registry.unregister_trade(symbol, trader_type)
        print(
            "[EXECUTION:REGISTRY] Completed trade "
            f"symbol={symbol} trader_type={trader_type}; "
            f"remaining active={self.trade_registry.count_active_by_trader(trader_type)}"
        )

    def close_all_active_trades(self):
        """
        Teaching-first lifecycle reset.

        Closes and deregisters all active trades so capacity is freed in the
        ActiveTradeRegistry for future cycles.
        """

        closed_trades = self.trade_registry.close_all_trades()
        if not closed_trades:
            print("[EXECUTION:REGISTRY] No active trades to close — registry already empty.")
            return []

        print("[EXECUTION:REGISTRY] Closing all active trades and resetting registry")
        for trade in closed_trades:
            print(
                "[EXECUTION:REGISTRY] Closed trade "
                f"symbol={getattr(trade, 'symbol', 'UNKNOWN')} "
                f"trader_type={getattr(trade, 'trader_type', 'UNKNOWN')}"
            )

        print(
            "[EXECUTION:REGISTRY] All trades closed; registry capacity reset for next cycle"
        )
        return closed_trades

    def paper_release_shutdown_step(self, *, read_positions, result_processor):
        """Drain the controlled entry with its existing financial/protection owners.

        Only scoped observational agreement can permit disconnect. Missing or
        contradictory evidence leaves this process in management-only hold.
        """
        release = getattr(self, "_paper_release", None)
        if release is None:
            return True, "PAPER_RELEASE_SHUTDOWN_NOT_ENROLLED"
        self._failsafe_block_new_entries = True
        self._paper_shutdown_finalize = None
        if not self._native_orders and not self._native_quarantined and not release.attempted:
            return True, "PAPER_RELEASE_SHUTDOWN_NO_ENTRY"
        roots = [(key, row) for key, row in self._native_orders.items()
                 if not row.get("protection_parent_order_id")]
        if len(roots) != 1 or self._native_quarantined:
            return False, "PAPER_RELEASE_SHUTDOWN_OWNERSHIP_UNRESOLVED"

        root_id, entry = roots[0]
        request = BrokerOrderRequest(**entry["request"])
        native_id = entry.get("broker_order_id")
        if request.setup_family_id != "ABCD" or not self._qualified_initial_stop(request) or not native_id:
            return False, "PAPER_RELEASE_SHUTDOWN_ENTRY_ID_UNAVAILABLE"
        native_id = int(native_id)
        client = self._native_callback_client()
        external_inventory = release.external_inventory

        def read_managed_positions():
            revision = release.position_revision
            observed = read_positions()
            if external_inventory is None:
                return observed, True, revision
            managed, matches = external_inventory.partition(observed)
            return managed, matches, revision

        positions, external_matches, revision = read_managed_positions()
        if positions.status != "COMPLETE" or positions.account != entry["account"]:
            return False, "PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE"
        self._validate_native_binding(root_id, entry, {})
        if client.account_capital_scope(entry["account"], request_ids=(native_id,)) != positions.scope_identity:
            return False, "PAPER_RELEASE_SHUTDOWN_ENTRY_ID_UNAVAILABLE"
        owned = positions.get(entry["symbol"])
        if positions and (len(positions) != 1 or owned is None or owned.con_id != entry["security_id"]
                          or owned.quantity != 1):
            return False, "PAPER_RELEASE_SHUTDOWN_POSITION_CONFLICT"

        facts = client.cached_order_status(native_id)
        self._validate_native_binding(root_id, entry, facts)
        if facts and (facts.get("status_client_id") != entry["native_client_id"]
                      or facts.get("status_parent_id") != 0
                      or facts.get("status_connection_epoch") != entry["native_connection_epoch"]
                      or facts.get("status_account_generation") != entry["native_account_scope_generation"]):
            return False, "PAPER_RELEASE_SHUTDOWN_CALLBACK_SCOPE_CONFLICT"
        executions = client.cached_native_executions(native_id)
        status = str(facts.get("status") or "").upper()
        if executions or entry["filled"]:
            if len(executions) != 1:
                return False, "PAPER_RELEASE_SHUTDOWN_EXECUTION_CONFLICT"
            execution = executions[0]
            if (execution["account"] != entry["account"] or execution["conId"] != entry["security_id"]
                    or execution["symbol"] != entry["symbol"] or execution["side"] != "BOT"
                    or execution["clientId"] != entry["native_client_id"]
                    or execution["connection_epoch"] != entry["native_connection_epoch"]
                    or execution["shares"] != 1 or execution["cumQty"] != 1
                    or execution["price"] != execution["avgPrice"]
                    or execution["timestamp_utc"] > datetime.now(timezone.utc)
                    or isinstance(facts.get("filled"), bool) or facts.get("filled") not in (None, 0, 1)
                    or (facts.get("filled") == 1 and
                        float(facts["avgFillPrice"]) != float(execution["avgPrice"]))):
                return False, "PAPER_RELEASE_SHUTDOWN_EXECUTION_CONFLICT"
            if not entry["filled"] and owned is None:
                return False, "PAPER_RELEASE_SHUTDOWN_FILL_POSITION_UNCONFIRMED"
            # One attributable share from the actual native execution stream
            # exhausts the request. An older zero-status frame cannot erase it.
            fill = {"status": "FILLED", "filled": 1, "remaining": 0,
                    "avgFillPrice": execution["avgPrice"]}
            self.collect_relationship_updates(result_processor=result_processor,
                shutdown_entry=(root_id, fill))
            life = self.post_fill_lifecycle.get_trade(root_id)
            canonical = self._trade_lifecycle_engine.get_trade(root_id)
            inventory = self._pmh_complete_inventory()
            self._validate_native_binding(root_id, entry, {})

            def recheck_entry_callbacks():
                current = client.cached_order_status(native_id)
                if (current != facts or isinstance(current.get("filled"), bool)
                        or client.cached_native_executions(native_id) != executions):
                    raise RuntimeError("PAPER_RELEASE_SHUTDOWN_LATE_ENTRY_ACTIVITY")

            if (life is not None and life.filled_qty == 0 and canonical is not None
                    and canonical.quantity_open == 0 and canonical.quantity_closed == 1
                    and not positions and not inventory and not self.trade_registry.snapshot()):
                inventory_guard = release.shutdown_inventory_guard(client, positions, external_matches, revision)

                def finalize_closed():
                    self._validate_native_binding(root_id, entry, {})
                    recheck_entry_callbacks()
                    if self._provider.cached_open_orders(client):
                        raise RuntimeError("PAPER_RELEASE_SHUTDOWN_PROTECTION_CHANGED")
                    inventory_guard()

                self._paper_shutdown_finalize = (client, finalize_closed)
                return True, "PAPER_RELEASE_SHUTDOWN_FILL_CLOSED"
            if life is not None and life.stop is not None and owned is not None and len(inventory) == 1:
                child = {"broker_order_id": life.stop.broker_order_id, "requested": 1, "filled": 0}
                row = inventory[0]
                if (entry.get("protection_confirmed") and canonical is not None and canonical.quantity_open == 1
                        and self._pmh_working_close(entry, child, life, inventory) == "STP"
                        and row.metadata.get("account") == entry["account"]
                        and row.metadata.get("client_id") == entry["native_client_id"]):
                    stop_id = int(child["broker_order_id"])
                    observed_status = client.cached_order_status(stop_id)
                    observed_quantities = (observed_status.get("filled"), observed_status.get("remaining"))
                    if (client.cached_native_executions(stop_id) or (observed_status
                            and (str(observed_status.get("status") or "").upper() not in {"SUBMITTED", "PRESUBMITTED"}
                                 or any(isinstance(quantity, bool) for quantity in observed_quantities)
                                 or observed_quantities != (0, 1)
                                 or observed_status.get("status_client_id") != entry["native_client_id"]
                                 or observed_status.get("status_parent_id") != native_id
                                 or observed_status.get("status_connection_epoch") != entry["native_connection_epoch"]
                                 or observed_status.get("status_account_generation") != entry["native_account_scope_generation"]))):
                        return False, "PAPER_RELEASE_SHUTDOWN_PROTECTION_UNCONFIRMED"

                    inventory_guard = release.shutdown_inventory_guard(
                        client, positions, external_matches, revision, owned_stop=row)

                    def finalize_protected():
                        with client._lock:
                            self._validate_native_binding(root_id, entry, {})
                            recheck_entry_callbacks()
                            if (client.cached_order_status(stop_id) != observed_status
                                    or client.cached_native_executions(stop_id)
                                    or self._provider.cached_open_orders(client) != inventory):
                                raise RuntimeError("PAPER_RELEASE_SHUTDOWN_PROTECTION_CHANGED")
                            inventory_guard()

                    self._paper_shutdown_finalize = (client, finalize_protected)
                    return True, "PAPER_RELEASE_SHUTDOWN_FILL_PROTECTED"
            return False, "PAPER_RELEASE_SHUTDOWN_PROTECTION_UNCONFIRMED"

        if owned is not None or facts.get("filled") != 0 or isinstance(facts.get("filled"), bool):
            return False, "PAPER_RELEASE_SHUTDOWN_FILL_EVIDENCE_PENDING"
        inventory = self._pmh_complete_inventory()
        if status in {"CANCELLED", "CANCELED", "APICANCELLED"}:
            history = client.execution_snapshot(account=entry["account"], order_id=native_id,
                con_id=entry["security_id"], symbol=entry["symbol"], side="BUY")
            positions, external_matches, revision = read_managed_positions()
            if (history.status != "COMPLETE" or history.rows or inventory or positions
                    or history.account != entry["account"] or history.con_id != entry["security_id"]
                    or history.order_id != native_id or history.symbol != entry["symbol"] or history.side != "BUY"
                    or type(history.request_id) is not int or history.request_id < 0
                    or history.client_id != entry["native_client_id"]
                    or history.connection_epoch != entry["native_connection_epoch"]
                    or positions.status != "COMPLETE" or positions.account != entry["account"]
                    or self._pmh_complete_inventory()):
                return False, "PAPER_RELEASE_SHUTDOWN_CANCELLATION_UNCONFIRMED"
            inventory_guard = release.shutdown_inventory_guard(client, positions, external_matches, revision)

            def finalize_cancelled():
                with client._lock:
                    self._validate_native_binding(root_id, entry, facts)
                    if (client.account_capital_scope(entry["account"], request_ids=(native_id, history.request_id)) != positions.scope_identity
                            or not self._paper_order_scope_fresh((entry["account"], client, history.completed_at),
                                datetime.now(timezone.utc))
                            or client.cached_order_status(native_id) != facts or client.cached_native_executions(native_id)
                            or self._provider.cached_open_orders(client)):
                        raise RuntimeError("PAPER_RELEASE_SHUTDOWN_LATE_ENTRY_ACTIVITY")
                    inventory_guard()
                    self.collect_relationship_updates(result_processor=result_processor,
                        shutdown_entry=(root_id, {**facts, "status": "CANCELLED"}))

            self._paper_shutdown_finalize = (client, finalize_cancelled)
            return True, "PAPER_RELEASE_SHUTDOWN_CANCELLED_UNFILLED"

        if not entry.get("shutdown_cancel_sent") and status not in {"SUBMITTED", "PRESUBMITTED"}:
            return False, "PAPER_RELEASE_SHUTDOWN_CANCELLATION_STATUS_CONFLICT"
        if not entry.get("shutdown_cancel_sent") and len(inventory) == 1:
            order = inventory[0]
            meta = order.metadata
            if (str(order.order_id) == str(native_id) and order.symbol == entry["symbol"]
                    and order.status.upper() in {"SUBMITTED", "PRESUBMITTED"}
                    and order.parent_order_id is None and order.order_type == request.order_type
                    and meta.get("side") == "BUY" and meta.get("account") == entry["account"]
                    and meta.get("client_id") == entry["native_client_id"] and meta.get("con_id") == entry["security_id"]
                    and meta.get("native_quantity") == 1 and meta.get("order_ref") == root_id
                    and (request.order_type != "LMT" or meta.get("limit_price") == request.limit_price)):
                from src.ibkr.read_only_guard import assert_read_only_allows

                with client._lock:
                    self._validate_native_binding(root_id, entry, facts)
                    if (client.account_capital_scope(entry["account"], request_ids=(native_id,)) != positions.scope_identity
                            or client.cached_order_status(native_id) != facts or client.cached_native_executions(native_id)
                            or self._provider.cached_open_orders(client) != inventory):
                        return False, "PAPER_RELEASE_SHUTDOWN_LATE_ENTRY_ACTIVITY"
                    if client.readonly_enabled:
                        return False, "PAPER_RELEASE_SHUTDOWN_CANCEL_WRITE_DISABLED"
                    assert_read_only_allows("CANCEL_ORDER")
                    entry["shutdown_cancel_sent"] = True
                    self._save_native_orders()
                    client.cancelOrder(native_id)
        return False, "PAPER_RELEASE_SHUTDOWN_ENTRY_STILL_PENDING"

    def shutdown(self) -> None:
        """
        Idempotent shutdown placeholder.

        Future implementation will release broker resources, cancel orders,
        and flush telemetry. For now this acts as a structural hook to enable
        safe orchestrator shutdown sequencing.
        """

        controlled = getattr(self, "_paper_release", None) is not None
        admission = None
        if controlled:
            if getattr(self, "_paper_shutdown_complete", False):
                return
            if self._native_orders or self._native_quarantined:
                admission = getattr(self, "_paper_shutdown_finalize", None)
                self._paper_shutdown_finalize = None
                if admission is None:
                    raise RuntimeError("PAPER_RELEASE_SHUTDOWN_HANDOFF_ACTIVE")
        broker = getattr(self._provider, "broker", None)
        if broker is not None and hasattr(broker, "disconnect"):
            broker.disconnect(reason="execution_engine_shutdown", **(
                {"disconnect_admission": admission} if admission is not None else {}))
        if controlled:
            self._paper_shutdown_complete = True
        print("[EXECUTION] Shutdown requested — broker cleanup complete.")


def _p02_owner_mutation_method(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        authority = self if isinstance(self, ExecutionEngine) else getattr(self,"_p02_local_authority",None)
        state = getattr(authority,"_p02_local",None)
        if state is None:
            return method(self,*args,**kwargs)
        caller = sys._getframe(1).f_code
        parent = state["frame_context"].get() if caller in state["source_codes"] else None
        with authority._p02_owner_mutation(self,method.__name__,parent_frame=parent):
            result = method(self,*args,**kwargs)
        if method.__name__ == "collect_relationship_updates":
            authority._p02_after_actual_collection()
        return deepcopy(result) if self is not authority and parent is None else result
    return wrapped


for _p02_method in ("bind_native_order_scope","_save_native_orders","_load_native_orders",
        "_retain_native_request","process_native_result","_quarantine_native_update",
        "collect_relationship_updates","_drain_native_canonical_feedback"):
    setattr(ExecutionEngine,_p02_method,
        _p02_owner_mutation_method(getattr(ExecutionEngine,_p02_method)))
