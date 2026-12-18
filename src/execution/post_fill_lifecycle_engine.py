from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import math
import sys
from typing import Any

from src.core.active_trade_registry import (
    _P02UnsupportedValue,
    _p02_copy_or_taint,
    _p02_copy_value,
    _p02_exact_methods,
    _p02_original_frame,
    _p02_taint_owner,
)
from src.core.take_profit_authority import TakeProfitAuthority, TakeProfitDecision, TakeProfitTargetType
from src.core.stop_loss_authority import (
    StopAuditEventType,
    StopAuditTrail,
    StopAuthority,
    StopAuthorityError,
    StopProtectionEvidence,
    StopRecoveryClassification,
    assess_stop_protection,
    classify_stop_recovery,
    validate_stop_price,
    validate_stop_update,
)
from src.core.trailing_stop_authority import (
    TrailingStopAuthority,
    TrailingStopDecision,
    TrailingStopDecisionStatus,
)


class PositionLifecycleState(str, Enum):
    ENTRY_SUBMITTED = "ENTRY_SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED_UNPROTECTED = "FILLED_UNPROTECTED"
    PROTECTION_PENDING = "PROTECTION_PENDING"
    PROTECTED = "PROTECTED"
    TARGET_ACTIVE = "TARGET_ACTIVE"
    TRAILING_ELIGIBLE = "TRAILING_ELIGIBLE"
    TRAILING_ACTIVE = "TRAILING_ACTIVE"
    EXIT_PENDING = "EXIT_PENDING"
    EXITED = "EXITED"
    RECOVERY_PENDING = "RECOVERY_PENDING"
    RECOVERED = "RECOVERED"
    ORPHANED_POSITION = "ORPHANED_POSITION"
    FAILSAFE_TRIGGERED = "FAILSAFE_TRIGGERED"
    LIFECYCLE_FAILURE = "LIFECYCLE_FAILURE"


@dataclass
class ProtectionOrderMeta:
    order_type: str
    side: str
    trigger_price: float
    broker_order_id: str | None = None
    status: str = "REGISTERED"
    lifecycle_trade_id: str | None = None
    strategy_owner: str | None = None
    entry_order_id: str | None = None
    entry_intent_id: str | None = None
    pending_intent_id: str | None = None
    emergency_stop_exception: str | None = None
    quantity: int = 0
    target_id: str | None = None
    target_type: str | None = None
    target_stage: str | None = None
    source_strategy: str | None = None
    rationale: str | None = None
    leg_id: str | None = None
    close_role: str = "PROTECTION"
    filled_quantity: int = 0
    independently_confirmed: bool = False
    last_confirmed_effective_stop_price: float | None = None
    stop_price_revision: dict | None = None


@dataclass
class ManagedTradeLifecycle:
    trade_id: str
    symbol: str
    strategy_id: str
    side: str
    run_mode: str
    session_label: str
    intended_qty: int
    filled_qty: int
    avg_fill_price: float
    exited_qty: int = 0
    exit_fill_price: float | None = None
    exit_fill_time: str | None = None
    exit_order_id: str | None = None
    realized_pnl: float = 0.0
    realized_pnl_by_exit_reason: dict[str, float] = field(default_factory=dict)
    state: PositionLifecycleState = PositionLifecycleState.ENTRY_SUBMITTED
    stop: ProtectionOrderMeta | None = None
    target: ProtectionOrderMeta | None = None
    trailing_active: bool = False
    partial_exit_count: int = 0
    trailing_mode: str = "break_even_then_offset"
    break_even_activation: float = 0.0
    trailing_activation: float = 0.0
    high_water_mark: float | None = None
    last_update_ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    last_recovery_status: str | None = None
    failure_flags: list[str] = field(default_factory=list)
    take_profit_events: list[dict[str, Any]] = field(default_factory=list)
    selected_stop_price: float | None = None
    selected_target_price: float | None = None
    target_model: str | None = None
    preserve_selected_protection: bool = False
    selected_exit_pending: dict | None = None
    selected_stop_units: bool = False
    stop_legs: list[ProtectionOrderMeta] = field(default_factory=list)
    # IBKR may replay execDetails callbacks. Keep the immutable execution facts
    # with the trade so an exact replay is idempotent and a reused identity with
    # different facts fails closed before position or P&L mutation.
    applied_exit_executions: dict[str, dict[str, Any]] = field(default_factory=dict)
    # A durable execution with an ambiguous historical leg cannot be replayed
    # safely. Retain its identity as a mutation veto without inventing facts.
    retained_exit_execution_ids: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["state"] = self.state.value
        payload["retained_exit_execution_ids"] = sorted(self.retained_exit_execution_ids)
        return payload


@dataclass
class LifecyclePolicy:
    default_stop_pct: float = 0.01
    default_target_pct: float = 0.02
    break_even_pct: float = 0.01
    trailing_activation_pct: float = 0.015
    trailing_offset_pct: float = 0.0075
    install_retry_limit: int = 2
    fail_safe_action_live: str = "BLOCK_NEW_ENTRIES"
    fail_safe_action_paper: str = "DEGRADED_ALERT"


_ALLOWED_TRANSITIONS: dict[PositionLifecycleState, set[PositionLifecycleState]] = {
    PositionLifecycleState.ENTRY_SUBMITTED: {
        PositionLifecycleState.PARTIALLY_FILLED,
        PositionLifecycleState.FILLED_UNPROTECTED,
        PositionLifecycleState.LIFECYCLE_FAILURE,
    },
    PositionLifecycleState.PARTIALLY_FILLED: {
        PositionLifecycleState.PROTECTION_PENDING,
        PositionLifecycleState.FILLED_UNPROTECTED,
        PositionLifecycleState.LIFECYCLE_FAILURE,
    },
    PositionLifecycleState.FILLED_UNPROTECTED: {
        PositionLifecycleState.PROTECTION_PENDING,
        PositionLifecycleState.LIFECYCLE_FAILURE,
    },
    PositionLifecycleState.PROTECTION_PENDING: {
        PositionLifecycleState.PROTECTED,
        PositionLifecycleState.LIFECYCLE_FAILURE,
    },
    PositionLifecycleState.PROTECTED: {
        PositionLifecycleState.TARGET_ACTIVE,
        PositionLifecycleState.TRAILING_ELIGIBLE,
        PositionLifecycleState.EXIT_PENDING,
        PositionLifecycleState.FAILSAFE_TRIGGERED,
    },
    PositionLifecycleState.TARGET_ACTIVE: {PositionLifecycleState.TRAILING_ELIGIBLE, PositionLifecycleState.EXIT_PENDING, PositionLifecycleState.FAILSAFE_TRIGGERED},
    PositionLifecycleState.TRAILING_ELIGIBLE: {PositionLifecycleState.TRAILING_ACTIVE, PositionLifecycleState.EXIT_PENDING, PositionLifecycleState.FAILSAFE_TRIGGERED},
    PositionLifecycleState.TRAILING_ACTIVE: {PositionLifecycleState.EXIT_PENDING, PositionLifecycleState.FAILSAFE_TRIGGERED},
    PositionLifecycleState.EXIT_PENDING: {PositionLifecycleState.EXITED, PositionLifecycleState.FAILSAFE_TRIGGERED},
    PositionLifecycleState.RECOVERY_PENDING: {PositionLifecycleState.RECOVERED, PositionLifecycleState.LIFECYCLE_FAILURE},
    PositionLifecycleState.RECOVERED: {PositionLifecycleState.PROTECTED, PositionLifecycleState.TARGET_ACTIVE, PositionLifecycleState.TRAILING_ELIGIBLE, PositionLifecycleState.FAILSAFE_TRIGGERED},
    PositionLifecycleState.FAILSAFE_TRIGGERED: {PositionLifecycleState.LIFECYCLE_FAILURE},
}


class PostFillLifecycleEngine:
    def __init__(
        self,
        run_mode: str,
        policy: LifecyclePolicy | None = None,
        execution_provider: Any | None = None,
        stop_audit_trail: StopAuditTrail | None = None,
        storage_engine: Any | None = None,
        take_profit_authority: TakeProfitAuthority | None = None,
        trailing_stop_authority: TrailingStopAuthority | None = None,
        startup_recovery_complete: bool = True,
    ) -> None:
        reused = hasattr(self, "_p02_local_pristine")
        if getattr(self, "_p02_local_authority", None) is not None:
            _p02_taint_owner(self, "P02_LOCAL_POST_FILL_REINITIALIZED")
            raise RuntimeError("P02_LOCAL_POST_FILL_OWNER_UNAVAILABLE")
        self.run_mode = str(run_mode or "SIM").upper()
        self.policy = policy or LifecyclePolicy()
        self.execution_provider = execution_provider
        self.stop_audit_trail = stop_audit_trail or StopAuditTrail(storage_engine=storage_engine)
        self.take_profit_authority = take_profit_authority or TakeProfitAuthority()
        self.trailing_stop_authority = trailing_stop_authority or TrailingStopAuthority()
        self.startup_recovery_complete = bool(startup_recovery_complete)
        self._trades: dict[str, ManagedTradeLifecycle] = {}
        self._active_trade_ids: set[str] = set()
        self._active_position_qty_by_symbol: dict[str, int] = {}
        self._pending_exit_requests: dict[str, dict[str, Any]] = {}
        self._p02_local_authority = None
        self._p02_local_revision = 0
        self._p02_local_pristine = not reused
        self._p02_local_supported = True
        self._p02_local_constructor_supported = (policy is None and stop_audit_trail is None
            and take_profit_authority is None and trailing_stop_authority is None)

    def bind_p02_local_authority(self, authority) -> None:
        from src.execution.execution_engine import ExecutionEngine
        if (type(self) is not PostFillLifecycleEngine or type(authority) is not ExecutionEngine
                or getattr(authority, "post_fill_lifecycle", None) is not self
                or getattr(authority, "_p02_local", None) is None
                or getattr(self, "_p02_local_authority", None) is not None
                or getattr(self, "_p02_local_pristine", None) is not True
                or getattr(self, "_p02_local_supported", None) is not True
                or getattr(self, "_p02_local_constructor_supported", None) is not True
                or self.run_mode != "PAPER"
                or type(getattr(self, "_trades", None)) is not dict or self._trades
                or type(getattr(self, "_active_trade_ids", None)) is not set or self._active_trade_ids
                or type(getattr(self, "_active_position_qty_by_symbol", None)) is not dict
                or self._active_position_qty_by_symbol
                or type(getattr(self, "_pending_exit_requests", None)) is not dict
                or self._pending_exit_requests
                or not _p02_exact_methods(self, _P02_POST_FILL_METHODS)):
            raise RuntimeError("P02_LOCAL_POST_FILL_OWNER_UNAVAILABLE")
        self._p02_local_authority = authority
        self._p02_local_pristine = False

    def _p02_local_source_frame(self):
        if (self._p02_local_authority is None
                or _p02_original_frame(self, sys._getframe(1).f_code) is None):
            raise RuntimeError("P02_LOCAL_POST_FILL_FRAME_UNAVAILABLE")
        _p02_validate_post_fill_values(self)
        return dict(owner=self, revision=self._p02_local_revision,
            supported=self._p02_local_supported and _p02_exact_methods(self, _P02_POST_FILL_METHODS),
            trades=self._trades, active_trade_ids=self._active_trade_ids,
            active_position_qty_by_symbol=self._active_position_qty_by_symbol,
            pending_exit_requests=self._pending_exit_requests)

    def set_startup_recovery_complete(self, complete: bool) -> None:
        self.startup_recovery_complete = bool(complete)

    def _authority_for_trade(self, trade: ManagedTradeLifecycle) -> StopAuthority:
        return StopAuthority(
            symbol=trade.symbol,
            lifecycle_trade_id=trade.trade_id,
            position_id=trade.trade_id,
            strategy_owner=trade.strategy_id,
            entry_order_id=trade.trade_id,
            entry_intent_id=trade.trade_id,
        )

    def _record_stop_event(
        self,
        trade: ManagedTradeLifecycle,
        event_type: StopAuditEventType,
        *,
        stop_price: float | None = None,
        previous_stop_price: float | None = None,
        active_stop_order_id: str | None = None,
        pending_stop_order_intent: str | None = None,
        status: str | None = None,
        reason: str | None = None,
        recovery_classification: StopRecoveryClassification | str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.stop_audit_trail.record(
            event_type,
            self._authority_for_trade(trade),
            stop_price=stop_price,
            previous_stop_price=previous_stop_price,
            active_stop_order_id=active_stop_order_id,
            pending_stop_order_intent=pending_stop_order_intent,
            quantity=int(trade.filled_qty or 0),
            status=status,
            reason=reason,
            recovery_classification=recovery_classification,
            payload=payload,
        )

    def _has_active_stop_for_trailing(self, trade: ManagedTradeLifecycle) -> bool:
        if trade.stop is None:
            return False
        status_u = str(trade.stop.status or "").upper()
        if status_u in {"CANCELLED", "CANCELED", "REJECTED"}:
            return False
        if self.run_mode in {"PAPER", "LIVE"} and self.execution_provider is not None:
            return bool(trade.stop.broker_order_id)
        return True

    def _log_trailing_decision(self, decision: TrailingStopDecision) -> None:
        print(
            "[TRAILING_STOP][DECISION] "
            f"symbol={decision.symbol} status={decision.status.value} reason={decision.reason} "
            f"current={decision.current_stop_price} proposed={decision.proposed_stop_price} "
            f"qty={decision.quantity}"
        )

    def _record_trailing_decision(
        self,
        trade: ManagedTradeLifecycle,
        decision: TrailingStopDecision,
        *,
        event_type: StopAuditEventType,
        previous_stop_price: float | None = None,
        status: str | None = None,
        error: str | None = None,
    ) -> None:
        payload = decision.to_audit_payload()
        if error:
            payload["error"] = str(error)
        print(
            "[TRAILING_STOP][AUDIT] "
            f"trade_id={trade.trade_id} symbol={trade.symbol} status={decision.status.value} reason={decision.reason}"
        )
        self._record_stop_event(
            trade,
            event_type,
            stop_price=decision.proposed_stop_price,
            previous_stop_price=previous_stop_price,
            active_stop_order_id=trade.stop.broker_order_id if trade.stop else None,
            status=status or (decision.status.value if decision.status else None),
            reason=decision.blocked_reason or decision.reason,
            payload=payload,
        )

    def selected_unit_leg(self, trade, *, broker_order_id=None, leg_id=None):
        matches = [leg for leg in trade.stop_legs if
            (broker_order_id is None or str(leg.broker_order_id) == str(broker_order_id))
            and (leg_id is None or leg.leg_id == leg_id)]
        return matches[0] if len(matches) == 1 else None

    def _install_selected_unit_stops(self, trade, *, delta, submitter, parent_order_id):
        """Install disjoint unit ownership, never resize/cancel another unit.

        Submitter binds/persists the actual allocated native ID BEFORE write.
        Any uncertain outcome escapes to existing callback quarantine; no retry.
        """
        if not callable(submitter) or type(delta) is not int or delta <= 0:
            raise RuntimeError("SELECTED_UNIT_STOP_SUBMITTER_UNAVAILABLE")
        self._compute_stop_target(trade)  # original selected structural price
        for _ in range(delta):
            leg = ProtectionOrderMeta(order_type="STOP", side="SELL", quantity=1,
                trigger_price=trade.selected_stop_price, status="DISPATCH_UNCERTAIN",
                lifecycle_trade_id=trade.trade_id, strategy_owner=trade.strategy_id,
                entry_order_id=parent_order_id, entry_intent_id=trade.trade_id,
                leg_id=f"{trade.trade_id}:unit-stop:{len(trade.stop_legs)+1}")
            leg.pending_intent_id = leg.leg_id
            trade.stop_legs.append(leg)
            if trade.stop is None:
                trade.stop = leg  # One REAL leg, never an aggregate fake ID/quantity.
            submitter(trade, leg)
        return {"success": True, "trade": _p02_trade_payload(self, trade), "rationale": "unit_stops_submitted_not_yet_confirmed"}

    def assess_trade_stop_protection(self, trade_id: str) -> dict[str, Any]:
        trade = self._trades.get(str(trade_id))
        if trade is None:
            return {"status": "UNSAFE", "protected": False, "reason_code": "TRADE_NOT_FOUND"}
        if trade.selected_stop_units:
            remaining = [leg for leg in trade.stop_legs if leg.quantity > leg.filled_quantity]
            protected = bool(trade.filled_qty > 0 and remaining
                and sum(leg.quantity-leg.filled_quantity for leg in remaining) == trade.filled_qty
                and all(leg.quantity == 1 and leg.close_role == "PROTECTION"
                    and leg.independently_confirmed and leg.broker_order_id
                    and leg.status.upper() in {"SUBMITTED", "PRESUBMITTED"}
                    and leg.trigger_price == trade.selected_stop_price
                    and (not leg.stop_price_revision or (
                        leg.stop_price_revision.get("status") == "CONFIRMED"
                        and leg.last_confirmed_effective_stop_price == leg.stop_price_revision.get("proposed_price")
                        and leg.last_confirmed_effective_stop_price >= trade.selected_stop_price)) for leg in remaining))
            stop_quantity = sum(leg.quantity-leg.filled_quantity for leg in remaining
                if leg.independently_confirmed and leg.close_role == "PROTECTION")
            pending = any(leg.close_role in {"REDUCTION", "FAILURE"} for leg in remaining)
            return {"status": "PROTECTED" if protected else "EXIT_PENDING" if pending else "UNSAFE", "protected": protected,
                "confirmed_stop_quantity": stop_quantity,
                "reason_code": "SELECTED_UNIT_STOPS_CONFIRMED" if protected else "SELECTED_UNIT_STOP_REMAINDER_UNVERIFIED"}
        if trade.selected_exit_pending and trade.selected_exit_pending.get("status") != "STP":
            return {"status": "EXIT_PENDING", "protected": False,
                "reason_code": "SELECTED_ORDER_EXIT_PENDING_NOT_STP_CERTIFIED"}
        if trade.filled_qty > 0 and trade.stop and trade.stop.status == "SUBMISSION_UNKNOWN":
            return {"status": "UNSAFE", "protected": False,
                "reason_code": "SELECTED_STOP_SUBMISSION_UNKNOWN"}
        if trade.filled_qty > 0 and trade.stop and trade.stop.status == "UNVERIFIED":
            return {"status": "UNSAFE", "protected": False,
                "reason_code": "SELECTED_STOP_WORKING_ORDER_UNVERIFIED"}
        evidence = StopProtectionEvidence(
            symbol=trade.symbol,
            state="OPEN" if self._is_open_trade_state(trade.state) and int(trade.filled_qty or 0) > 0 else "CLOSED",
            active_stop_order_id=trade.stop.broker_order_id if trade.stop else None,
            pending_stop_order_intent=trade.stop.pending_intent_id if trade.stop else None,
            emergency_stop_exception=trade.stop.emergency_stop_exception if trade.stop else None,
        )
        return assess_stop_protection(evidence)

    @staticmethod
    def _is_open_trade_state(state: PositionLifecycleState) -> bool:
        return state not in {PositionLifecycleState.EXITED, PositionLifecycleState.LIFECYCLE_FAILURE}

    def _update_in_memory_state(self) -> None:
        open_trade_ids: set[str] = set()
        open_qty_by_symbol: dict[str, int] = {}
        for trade_id, trade in self._trades.items():
            if not self._is_open_trade_state(trade.state):
                continue
            remaining_qty = int(trade.filled_qty or 0)
            if remaining_qty <= 0:
                continue
            open_trade_ids.add(trade_id)
            open_qty_by_symbol[trade.symbol] = open_qty_by_symbol.get(trade.symbol, 0) + remaining_qty
        self._active_trade_ids = open_trade_ids
        self._active_position_qty_by_symbol = open_qty_by_symbol

    def _get_open_trades_for_symbol(self, symbol: str) -> list[str]:
        symbol_u = str(symbol or "").upper()
        if not symbol_u:
            return []
        open_trade_ids: list[str] = []
        for trade_id, trade in self._trades.items():
            if trade.symbol != symbol_u:
                continue
            if not self._is_open_trade_state(trade.state):
                continue
            if int(trade.filled_qty or 0) <= 0:
                continue
            open_trade_ids.append(trade_id)
        return open_trade_ids

    @staticmethod
    def _ts() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _is_filled_status(status: str | None) -> bool:
        return str(status or "").upper() in {"FILLED"}

    @staticmethod
    def _is_cancelled_status(status: str | None) -> bool:
        return str(status or "").upper() in {"CANCELLED", "CANCELED"}

    @staticmethod
    def _order_fields(order: Any) -> dict[str, Any]:
        if isinstance(order, dict):
            order_obj = order
            order_state = order
            contract = order
        else:
            order_obj = getattr(order, "order", None)
            order_state = getattr(order, "orderState", None)
            contract = getattr(order, "contract", None)
        order_id = str(
            getattr(order, "orderId", None)
            or getattr(order, "order_id", None)
            or (order_obj.get("orderId") if isinstance(order_obj, dict) else "")
            or (order_obj.get("order_id") if isinstance(order_obj, dict) else "")
            or ""
        )
        symbol = str(
            getattr(contract, "symbol", None)
            or getattr(order, "symbol", None)
            or (contract.get("symbol") if isinstance(contract, dict) else "")
            or ""
        ).upper()
        order_type = str(
            getattr(order_obj, "orderType", None)
            or getattr(order, "order_type", None)
            or (order_obj.get("order_type") if isinstance(order_obj, dict) else "")
            or (order.get("orderType") if isinstance(order, dict) else "")
            or (order.get("order_type") if isinstance(order, dict) else "")
            or ""
        ).upper()
        status = str(
            getattr(order_state, "status", None)
            or getattr(order, "status", None)
            or (order_state.get("status") if isinstance(order_state, dict) else "")
            or (order.get("status") if isinstance(order, dict) else "")
            or ""
        ).upper()
        order_ref = str(getattr(order_obj, "orderRef", None) or (order_obj.get("order_ref") if isinstance(order_obj, dict) else "") or "")
        parent_order_id = str(
            getattr(order_obj, "parentId", None)
            or getattr(order, "parent_order_id", None)
            or (order_obj.get("parentId") if isinstance(order_obj, dict) else "")
            or (order.get("parent_order_id") if isinstance(order, dict) else "")
            or ""
        )
        metadata = {}
        if isinstance(order, dict):
            metadata = order.get("metadata") or {}
        else:
            metadata = getattr(order, "metadata", {}) or {}
        if not order_ref:
            order_ref = str(metadata.get("order_ref") or "")
        action = str(
            getattr(order_obj, "action", None)
            or getattr(order, "side", None)
            or (order_obj.get("action") if isinstance(order_obj, dict) else "")
            or (order.get("side") if isinstance(order, dict) else "")
            or metadata.get("side")
            or ""
        ).upper()
        quantity = (
            getattr(order_obj, "totalQuantity", None)
            or getattr(order, "quantity", None)
            or (order_obj.get("totalQuantity") if isinstance(order_obj, dict) else None)
            or (order.get("quantity") if isinstance(order, dict) else None)
            or metadata.get("quantity")
        )
        stop_price = (
            getattr(order_obj, "auxPrice", None)
            or getattr(order, "stop_price", None)
            or (order_obj.get("auxPrice") if isinstance(order_obj, dict) else None)
            or (order.get("stop_price") if isinstance(order, dict) else None)
            or metadata.get("stop_price")
        )
        limit_price = (
            getattr(order_obj, "lmtPrice", None)
            or getattr(order, "limit_price", None)
            or (order_obj.get("lmtPrice") if isinstance(order_obj, dict) else None)
            or (order.get("limit_price") if isinstance(order, dict) else None)
            or metadata.get("limit_price")
        )
        trade_id = str(
            getattr(order, "trade_id", None)
            or (order.get("trade_id") if isinstance(order, dict) else "")
            or metadata.get("trade_id")
            or ""
        )
        return {
            "order_id": order_id,
            "symbol": symbol,
            "order_type": order_type,
            "status": status,
            "order_ref": order_ref,
            "parent_order_id": parent_order_id,
            "side": action,
            "quantity": quantity,
            "stop_price": stop_price,
            "limit_price": limit_price,
            "trade_id": trade_id,
        }

    @staticmethod
    def _float_or_none(value: Any) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _int_or_none(value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _position_symbol(position: Any) -> str:
        symbol = str(getattr(position, "symbol", "") or "").upper()
        if symbol:
            return symbol
        contract = getattr(position, "contract", None)
        return str(getattr(contract, "symbol", "") or "").upper()

    @staticmethod
    def _position_quantity(position: Any) -> int:
        value = getattr(position, "quantity", None)
        if value is None:
            value = getattr(position, "position", None)
        return abs(int(value or 0))

    @staticmethod
    def _position_side(position: Any) -> str:
        direction = str(getattr(position, "direction", "") or "").upper()
        if direction:
            return "SHORT" if direction in {"SELL", "SHORT"} else "LONG"
        value = getattr(position, "quantity", None)
        if value is None:
            value = getattr(position, "position", 0)
        return "SHORT" if float(value or 0) < 0 else "LONG"

    @staticmethod
    def _position_entry_price(position: Any) -> float:
        value = getattr(position, "entry_price", None)
        if value is None:
            value = getattr(position, "avg_entry_price", None)
        if value is None:
            value = getattr(position, "avgCost", None)
        return float(value or 0.0)

    @staticmethod
    def _order_type_matches(order_type: str, candidates: set[str]) -> bool:
        normalized = str(order_type or "").upper().replace(" ", "")
        return normalized in {candidate.replace(" ", "") for candidate in candidates}

    @staticmethod
    def _order_ref_matches_trade(row: dict[str, Any], trade_id: str) -> bool:
        trade_id_s = str(trade_id or "")
        return trade_id_s and (
            str(row.get("trade_id") or "") == trade_id_s
            or str(row.get("parent_order_id") or "") == trade_id_s
            or trade_id_s in str(row.get("order_ref") or "")
        )

    def _match_broker_order(
        self,
        *,
        normalized_orders: list[dict[str, Any]],
        symbol: str,
        trade_id: str,
        order_types: set[str],
    ) -> dict[str, Any] | None:
        symbol_u = str(symbol or "").upper()
        candidates = [
            row
            for row in normalized_orders
            if row.get("order_id")
            and str(row.get("symbol") or "").upper() == symbol_u
            and not self._is_filled_status(row.get("status"))
            and not self._is_cancelled_status(row.get("status"))
            and self._order_type_matches(str(row.get("order_type") or ""), order_types)
        ]
        exact = [row for row in candidates if self._order_ref_matches_trade(row, trade_id)]
        if exact:
            return exact[0]
        if len(candidates) == 1:
            return candidates[0]
        return None

    def _transition(self, trade: ManagedTradeLifecycle, target: PositionLifecycleState, reason: str) -> bool:
        if trade.state == target:
            return True
        allowed = _ALLOWED_TRANSITIONS.get(trade.state, set())
        if target not in allowed:
            print(
                "[LIFECYCLE][ILLEGAL_TRANSITION] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} from={trade.state.value} to={target.value} reason={reason}"
            )
            return False
        print(
            "[LIFECYCLE][TRANSITION] "
            f"trade_id={trade.trade_id} symbol={trade.symbol} from={trade.state.value} to={target.value} reason={reason}"
        )
        trade.state = target
        trade.last_update_ts = self._ts()
        print(f"[LIFECYCLE][STATE] trade_id={trade.trade_id} state={trade.state.value}")
        return True

    def _record_take_profit_event(
        self,
        trade: ManagedTradeLifecycle,
        event_type: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        event_type_u = str(event_type or "").upper()
        payload = dict(payload or {})
        event_payload = {
            "event_type": event_type_u,
            "trade_id": trade.trade_id,
            "symbol": trade.symbol,
            "timestamp": self._ts(),
            **payload,
        }
        trade.take_profit_events.append(event_payload)
        tag_map = {
            "TAKE_PROFIT_CREATED": "CREATE",
            "TAKE_PROFIT_SUBMITTED": "SUBMIT",
            "TAKE_PROFIT_PARTIALLY_FILLED": "PARTIAL",
            "TAKE_PROFIT_FILLED": "FILL",
            "TAKE_PROFIT_CANCELLED": "CANCEL",
            "TAKE_PROFIT_SUPERSEDED": "SUPERSEDE",
            "TAKE_PROFIT_REJECTED": "REJECT",
        }
        tag = tag_map.get(event_type_u, "AUDIT")
        print(
            f"[TAKE_PROFIT][{tag}] "
            f"trade_id={trade.trade_id} symbol={trade.symbol} event={event_type_u} "
            f"target_id={payload.get('target_id') or payload.get('target', {}).get('target_id') or 'NONE'}"
        )
        print(f"[TAKE_PROFIT][AUDIT] trade_id={trade.trade_id} event={event_type_u} payload={payload}")

    def _clear_unsubmitted_take_profit_target(
        self,
        *,
        trade: ManagedTradeLifecycle,
        target_decision: TakeProfitDecision | None,
        reason: str,
        attempt: int,
    ) -> None:
        target_id = trade.target.target_id if trade.target is not None else None
        if target_id is None and target_decision is not None:
            target_id = target_decision.target_id
        if not target_id:
            self._record_take_profit_event(
                trade,
                "TAKE_PROFIT_REJECTED",
                {"reason": reason, "attempt": attempt},
            )
            return

        broker_order_id = trade.target.broker_order_id if trade.target is not None else None
        if broker_order_id:
            self._record_take_profit_event(
                trade,
                "TAKE_PROFIT_REJECTED",
                {
                    "target_id": target_id,
                    "broker_order_id": broker_order_id,
                    "reason": reason,
                    "attempt": attempt,
                },
            )
            return

        try:
            rejected = self.take_profit_authority.mark_rejected(
                target_id=target_id,
                reason=f"protection_install_failed_attempt_{attempt}: {reason}",
            )
            payload = rejected.to_audit_payload()
            payload["attempt"] = attempt
            self._record_take_profit_event(trade, rejected.lifecycle_event, payload)
        except Exception as cleanup_exc:
            self._record_take_profit_event(
                trade,
                "TAKE_PROFIT_REJECTED",
                {
                    "target_id": target_id,
                    "reason": reason,
                    "attempt": attempt,
                    "cleanup_error": str(cleanup_exc),
                },
            )
        if trade.target is not None and not trade.target.broker_order_id:
            trade.target.status = "REJECTED"
            trade.target = None

    @staticmethod
    def _exit_attribution(reason: str) -> str:
        normalized = str(reason or "").upper()
        if "TARGET" in normalized or "TAKE_PROFIT" in normalized:
            return "TAKE_PROFIT"
        if "TRAIL" in normalized:
            return "TRAILING_STOP"
        if "STOP" in normalized:
            return "STOP_LOSS"
        if "MANUAL" in normalized or "FORCED" in normalized or "TIME" in normalized:
            return "MANUAL_FORCED"
        if "BROKER" in normalized or "EXTERNAL" in normalized:
            return "BROKER_EXTERNAL"
        return "UNKNOWN"

    def update_selected_exposure(self, *, trade_id: str, filled_qty: int, avg_fill_price: float, unit_stop_submitter=None) -> dict:
        """Resize the existing selected stop for confirmed aggregate fill exposure."""
        trade = self._trades[trade_id]
        if not trade.preserve_selected_protection or trade.stop is None or filled_qty <= 0:
            return {"success": False, "reason": "selected_protection_unavailable"}
        if trade.state == PositionLifecycleState.EXITED:
            # A late genuine fill opens new exposure, not the historical closed
            # lifecycle. Install a new stop through the same activation owner.
            from uuid import uuid4
            reopened_id = f"{trade_id}:late:{uuid4().hex[:12]}"
            result = self.activate_trade_management_after_fill(trade_id=reopened_id,
                symbol=trade.symbol, side=trade.side, filled_qty=filled_qty, avg_fill_price=avg_fill_price,
                strategy_id=trade.strategy_id, session_label=trade.session_label,
                stop_loss_price=trade.selected_stop_price, take_profit_price=None,
                preserve_selected_protection=True, target_model=trade.target_model,
                selected_stop_units=trade.selected_stop_units, unit_stop_submitter=unit_stop_submitter,
                entry_broker_order_id=trade.stop.entry_order_id if trade.selected_stop_units else None)
            return {**result, "reopened_trade_id": reopened_id}
        if trade.selected_stop_units:
            delta = int(filled_qty) - trade.filled_qty
            trade.filled_qty = int(filled_qty)
            trade.avg_fill_price = float(avg_fill_price)
            return self._install_selected_unit_stops(trade, delta=delta, submitter=unit_stop_submitter,
                parent_order_id=trade.stop.entry_order_id)
        trade.filled_qty = int(filled_qty)  # fill truth survives a protection failure
        trade.avg_fill_price = float(avg_fill_price)
        try:
            if self.execution_provider is not None and self.run_mode in {"PAPER", "LIVE"}:
                response = self.execution_provider.modify_stop_order(
                    broker_order_id=trade.stop.broker_order_id, symbol=trade.symbol, side=trade.stop.side,
                    quantity=trade.filled_qty, new_stop_price=trade.stop.trigger_price, trade_id=trade.trade_id)
                if isinstance(response, dict) and str(response.get("status", "")).upper() in {"REJECTED", "FAILED", "CANCELLED"}:
                    raise RuntimeError("selected_stop_resize_rejected")
            trade.stop.quantity = trade.filled_qty
            trade.last_update_ts = self._ts()
            return {"success": True, "quantity": trade.filled_qty, "stop_price": trade.stop.trigger_price}
        except Exception as exc:
            trade.failure_flags.append("SELECTED_STOP_RESIZE_FAILED")
            return {"success": False, "reason": str(exc), "quantity": trade.filled_qty}

    def _compute_stop_target(self, trade: ManagedTradeLifecycle) -> tuple[float, TakeProfitDecision | None]:
        side_u = str(trade.side).upper()
        if side_u not in {"LONG", "BUY"}:
            raise ValueError("post-fill v1 supports long-side lifecycle hardening")
        if trade.preserve_selected_protection:
            stop = trade.selected_stop_price
            if stop is None or not math.isfinite(stop):
                raise ValueError("selected_structural_stop_unavailable")
            validate_stop_price(side=trade.side, stop_price=stop, entry_price=trade.avg_fill_price)
            if trade.selected_target_price is None:
                # A descriptive target is not permission to install a numeric one.
                return stop, None
            if not math.isfinite(trade.selected_target_price) or trade.selected_target_price <= trade.avg_fill_price:
                trade.failure_flags.append("SELECTED_TARGET_INVALID")
                return stop, None
            target = self.take_profit_authority.create_target(
                trade_id=trade.trade_id, symbol=trade.symbol, side=trade.side,
                target_price=trade.selected_target_price,
                live_position_quantity=trade.filled_qty, source_strategy=trade.strategy_id,
                target_type=TakeProfitTargetType.FIXED_PRICE, target_stage="FULL",
                rationale="risk-approved selected target")
            if not target.accepted:
                trade.failure_flags.append("SELECTED_TARGET_REJECTED")
                return stop, None
            return stop, target
        stop = trade.avg_fill_price * (1.0 - self.policy.default_stop_pct)
        target_decision = self.take_profit_authority.create_fixed_percent_target(
            trade_id=trade.trade_id,
            symbol=trade.symbol,
            side=trade.side,
            entry_price=trade.avg_fill_price,
            target_pct=self.policy.default_target_pct,
            live_position_quantity=trade.filled_qty,
            source_strategy=trade.strategy_id,
            target_stage="PARTIAL_1" if int(trade.filled_qty or 0) > 1 else "FULL",
            fraction=0.5 if int(trade.filled_qty or 0) > 1 else None,
        )
        if not target_decision.accepted or target_decision.target_price is None:
            raise ValueError(target_decision.rationale)
        target = float(target_decision.target_price)
        if stop >= trade.avg_fill_price:
            raise ValueError("invalid stop geometry: protective stop must be below long fill")
        if target <= trade.avg_fill_price:
            raise ValueError("invalid target geometry: target must be above long fill")
        print(
            "[LIFECYCLE][PROTECTION_POLICY] "
            f"side={side_u} fill={trade.avg_fill_price:.4f} stop_pct={self.policy.default_stop_pct:.4f} target_pct={self.policy.default_target_pct:.4f}"
        )
        print(f"[LIFECYCLE][STOP_COMPUTED] stop={stop:.4f}")
        print(f"[LIFECYCLE][TARGET_COMPUTED] target={target:.4f}")
        return stop, target_decision

    def activate_trade_management_after_fill(
        self,
        *,
        trade_id: str,
        symbol: str,
        side: str,
        filled_qty: int,
        avg_fill_price: float,
        strategy_id: str,
        session_label: str = "runtime",
        intended_qty: int | None = None,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        preserve_selected_protection: bool = False,
        target_model: str | None = None,
        entry_broker_order_id: str | None = None,
        selected_stop_units: bool = False,
        unit_stop_submitter=None,
        initial_stop_submitter=None,
    ) -> dict[str, Any]:
        parent_order_id = str(entry_broker_order_id) if entry_broker_order_id is not None else str(trade_id)
        side_u = str(side).upper()
        if side_u in {"SHORT", "SELL"}:
            break_even_activation = float(avg_fill_price) * (1.0 - self.policy.break_even_pct)
            trailing_activation = float(avg_fill_price) * (1.0 - self.policy.trailing_activation_pct)
        else:
            break_even_activation = float(avg_fill_price) * (1.0 + self.policy.break_even_pct)
            trailing_activation = float(avg_fill_price) * (1.0 + self.policy.trailing_activation_pct)
        trade = ManagedTradeLifecycle(
            trade_id=str(trade_id),
            symbol=str(symbol).upper(),
            strategy_id=str(strategy_id or "UNKNOWN"),
            side=side_u,
            run_mode=self.run_mode,
            session_label=session_label,
            intended_qty=int(intended_qty or filled_qty),
            target_model=target_model,
            selected_stop_price=stop_loss_price,
            selected_target_price=take_profit_price,
            preserve_selected_protection=preserve_selected_protection,
            selected_stop_units=selected_stop_units,
            filled_qty=int(filled_qty),
            avg_fill_price=float(avg_fill_price),
            state=PositionLifecycleState.FILLED_UNPROTECTED,
            break_even_activation=break_even_activation,
            trailing_activation=trailing_activation,
            high_water_mark=float(avg_fill_price),
        )
        self._trades[trade.trade_id] = trade
        self._update_in_memory_state()
        print(f"[LIFECYCLE][STATE] trade_id={trade.trade_id} state={trade.state.value}")
        self._record_stop_event(
            trade,
            StopAuditEventType.STOP_REQUIRED,
            reason="entry_fill_requires_protective_stop",
            status="REQUIRED",
        )

        if self.run_mode == "READ_ONLY":
            trade.failure_flags.append("READ_ONLY_NO_MUTATION")
            self._record_stop_event(
                trade,
                StopAuditEventType.STOP_REJECTED,
                reason="READ_ONLY_NO_ORDER_MUTATION",
                status="REJECTED",
            )
            print(
                "[LIFECYCLE][CRITICAL][UNPROTECTED_POSITION] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} reason=READ_ONLY_NO_ORDER_MUTATION"
            )
            self._transition(trade, PositionLifecycleState.LIFECYCLE_FAILURE, "read_only_no_install")
            return {"success": False, "trade": _p02_trade_payload(self, trade), "failure_reason": "READ_ONLY_MODE"}

        if selected_stop_units:
            if self.run_mode != "PAPER" or not preserve_selected_protection or take_profit_price is not None:
                raise RuntimeError("SELECTED_UNIT_STOP_SCOPE_INVALID")
            self._transition(trade, PositionLifecycleState.PROTECTION_PENDING, "selected_unit_stop_install")
            return self._install_selected_unit_stops(trade, delta=trade.filled_qty,
                submitter=unit_stop_submitter, parent_order_id=parent_order_id)

        installed = False
        failure_reason: str | None = None
        for attempt in range(1, self.policy.install_retry_limit + 1):
            self._transition(trade, PositionLifecycleState.PROTECTION_PENDING, f"install_attempt_{attempt}")
            target_decision: TakeProfitDecision | None = None
            stop_dispatch_attempted = False
            try:
                stop, target_decision = self._compute_stop_target(trade)
                if target_decision is not None:
                    self._record_take_profit_event(
                        trade,
                        target_decision.lifecycle_event,
                        target_decision.to_audit_payload(),
                    )
                validate_stop_price(side=side, stop_price=stop, entry_price=float(avg_fill_price))
                pending_stop_intent = f"stop-submit:{trade.trade_id}:{attempt}"
                trade.stop = ProtectionOrderMeta(
                    order_type="STOP",
                    side="SELL",
                    trigger_price=stop,
                    status="PENDING_SUBMIT",
                    lifecycle_trade_id=trade.trade_id,
                    strategy_owner=trade.strategy_id,
                    entry_order_id=parent_order_id,
                    entry_intent_id=trade.trade_id,
                    pending_intent_id=pending_stop_intent,
                    quantity=trade.filled_qty,
                )
                if target_decision is not None:
                    trade.target = ProtectionOrderMeta(
                        order_type="LIMIT",
                        side="SELL",
                        trigger_price=float(target_decision.target_price or 0.0),
                        status="PENDING_SUBMIT",
                        quantity=target_decision.target_quantity,
                        target_id=target_decision.target_id,
                        target_type=target_decision.target_type,
                        target_stage=target_decision.target_stage,
                        source_strategy=target_decision.source_strategy,
                        rationale=target_decision.rationale,
                    )
                self._record_stop_event(
                    trade,
                    StopAuditEventType.STOP_SUBMITTED,
                    stop_price=stop,
                    pending_stop_order_intent=pending_stop_intent,
                    status="PENDING_SUBMIT",
                    reason="protective_stop_submit_attempt",
                )
                print(
                    "[LIFECYCLE][ORDER_INSTALL][STOP] "
                    f"trade_id={trade.trade_id} symbol={trade.symbol} stop={stop:.4f}"
                )
                print(
                    "[LIFECYCLE][ORDER_INSTALL][TARGET] "
                    f"trade_id={trade.trade_id} symbol={trade.symbol} target={trade.target.trigger_price if trade.target else None}"
                )
                print(
                    "[LIFECYCLE][ORDER_LINKAGE] "
                    f"trade_id={trade.trade_id} symbol={trade.symbol} entry_order_id={trade.trade_id}"
                )
                if self.execution_provider is not None and self.run_mode in {"PAPER", "LIVE"}:
                    stop_dispatch_attempted = True
                    submit_stop = initial_stop_submitter or self.execution_provider.place_stop_order
                    stop_result = submit_stop(
                        symbol=trade.symbol,
                        side=trade.stop.side,
                        quantity=trade.filled_qty,
                        stop_price=trade.stop.trigger_price,
                        trade_id=trade.trade_id,
                        parent_order_id=parent_order_id,
                    )
                    trade.stop.broker_order_id = str(stop_result.get("broker_order_id"))
                    trade.stop.status = str(stop_result.get("status") or "Submitted")
                    if trade.target is not None:
                        target_result = self.execution_provider.place_target_order(
                            symbol=trade.symbol,
                            side=trade.target.side,
                            quantity=trade.target.quantity or trade.filled_qty,
                            limit_price=trade.target.trigger_price,
                            trade_id=trade.trade_id,
                            parent_order_id=parent_order_id,
                        )
                        trade.target.broker_order_id = str(target_result.get("broker_order_id"))
                        trade.target.status = str(target_result.get("status") or "Submitted")
                        if trade.target.target_id:
                            submitted = self.take_profit_authority.mark_submitted(
                                target_id=trade.target.target_id,
                                broker_order_id=trade.target.broker_order_id,
                            )
                            self._record_take_profit_event(
                                trade,
                                submitted.lifecycle_event,
                                submitted.to_audit_payload(),
                            )
                else:
                    trade.stop.status = "REGISTERED"
                    if trade.target is not None:
                        trade.target.status = "REGISTERED"
                self._record_stop_event(
                    trade,
                    StopAuditEventType.STOP_ACKNOWLEDGED,
                    stop_price=trade.stop.trigger_price,
                    active_stop_order_id=trade.stop.broker_order_id,
                    pending_stop_order_intent=trade.stop.pending_intent_id,
                    status=trade.stop.status,
                    reason="protective_stop_acknowledged",
                )
                self._transition(trade, PositionLifecycleState.PROTECTED, "stop_installed")
                if trade.target is not None:
                    self._transition(trade, PositionLifecycleState.TARGET_ACTIVE, "target_registered")
                self._transition(trade, PositionLifecycleState.TRAILING_ELIGIBLE, "baseline_trailing_ready")
                installed = True
                failure_reason = None
                break
            except Exception as exc:  # defensive lifecycle boundary
                failure_reason = str(exc)
                self._clear_unsubmitted_take_profit_target(
                    trade=trade,
                    target_decision=target_decision,
                    reason=failure_reason,
                    attempt=attempt,
                )
                self._record_stop_event(
                    trade,
                    StopAuditEventType.STOP_REJECTED,
                    stop_price=trade.stop.trigger_price if trade.stop else None,
                    pending_stop_order_intent=trade.stop.pending_intent_id if trade.stop else None,
                    status="REJECTED",
                    reason=failure_reason,
                )
                print(f"[LIFECYCLE][POLICY_INVALID] trade_id={trade.trade_id} reason={failure_reason}")
                if (stop_dispatch_attempted and self.run_mode == "PAPER"
                        and trade.preserve_selected_protection and trade.intended_qty == 1
                        and trade.selected_target_price is None):
                    # An exception after crossing the provider boundary does
                    # not prove that the order failed to reach the broker.
                    trade.stop.status = "SUBMISSION_UNKNOWN"
                    break
                print(f"[LIFECYCLE][FAILSAFE][RETRY] trade_id={trade.trade_id} attempt={attempt}")

        if not installed:
            print(
                "[LIFECYCLE][CRITICAL][UNPROTECTED_POSITION] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} reason={failure_reason or 'unknown'}"
            )
            trade.failure_flags.append("UNPROTECTED_POSITION")
            self._transition(trade, PositionLifecycleState.LIFECYCLE_FAILURE, "protection_install_failed")
            action = self.policy.fail_safe_action_live if self.run_mode == "LIVE" else self.policy.fail_safe_action_paper
            print(f"[LIFECYCLE][FAILSAFE][{action}] trade_id={trade.trade_id} symbol={trade.symbol}")

        print(
            "[LIFECYCLE][ORDER_INSTALL][RESULT] "
            f"trade_id={trade.trade_id} success={installed} state={trade.state.value}"
        )
        print(f"[LIFECYCLE][SUMMARY] trade_id={trade.trade_id} symbol={trade.symbol} state={trade.state.value}")
        return {
            "success": installed,
            "installed_stop_metadata": _p02_protection_payload(self, trade.stop) if trade.stop else None,
            "installed_target_metadata": _p02_protection_payload(self, trade.target) if trade.target else None,
            "protection_state": trade.state.value,
            "rationale": "initial_protection_installed" if installed else "protection_install_failed",
            "failure_reason": failure_reason,
            "trade": _p02_trade_payload(self, trade),
        }

    def evaluate_trailing(self, trade_id: str, current_price: float) -> dict[str, Any]:
        trade = self._trades.get(str(trade_id))
        if trade is None or trade.stop is None:
            return {"updated": False, "reason": "trade_missing_or_unprotected"}
        if trade.selected_stop_units:
            return {"updated": False, "reason": "SELECTED_UNIT_COORDINATION_REQUIRED"}
        if trade.state not in {PositionLifecycleState.TRAILING_ELIGIBLE, PositionLifecycleState.TRAILING_ACTIVE}:
            return {"updated": False, "reason": f"state_not_trailing:{trade.state.value}"}

        if trade.partial_exit_count <= 0 and trade.state == PositionLifecycleState.TRAILING_ELIGIBLE:
            return {"updated": False, "reason": "profit_protection_not_reached", "stop_price": trade.stop.trigger_price}

        print(f"[TRAILING_STOP][DECISION] trade_id={trade.trade_id} symbol={trade.symbol} state={trade.state.value}")
        current = float(current_price)
        side_u = "SHORT" if str(trade.side or "").upper() in {"SHORT", "SELL"} else "LONG"
        previous_reference = float(trade.high_water_mark or trade.avg_fill_price)
        reference_price = min(previous_reference, current) if side_u == "SHORT" else max(previous_reference, current)

        activation_reached = current <= trade.trailing_activation if side_u == "SHORT" else current >= trade.trailing_activation
        if not activation_reached:
            print(f"[TRAILING_STOP][BLOCKED] trade_id={trade.trade_id} reason=activation_not_reached")
            return {"updated": False, "reason": "activation_not_reached", "stop_price": trade.stop.trigger_price}

        previous_stop = float(trade.stop.trigger_price)
        if side_u == "SHORT":
            candidate = min(
                float(trade.avg_fill_price),
                float(reference_price) * (1.0 + self.policy.trailing_offset_pct),
            )
        else:
            candidate = max(
                float(trade.avg_fill_price),
                float(reference_price) * (1.0 - self.policy.trailing_offset_pct),
            )

        decision = self.trailing_stop_authority.evaluate_update(
            symbol=trade.symbol,
            side=trade.side,
            current_stop_price=previous_stop,
            proposed_stop_price=candidate,
            quantity=int(trade.filled_qty or 0),
            live_position_quantity=int(trade.filled_qty or 0),
            has_active_stop=self._has_active_stop_for_trailing(trade),
            recovery_complete=self.startup_recovery_complete,
            run_mode=self.run_mode,
            trigger_price=current,
            reference_price=reference_price,
            source="evaluate_trailing",
        )
        self._log_trailing_decision(decision)
        if decision.status == TrailingStopDecisionStatus.NO_ACTION:
            print(f"[TRAILING_STOP][BLOCKED] trade_id={trade.trade_id} reason={decision.reason}")
            return {"updated": False, "reason": decision.reason, "stop_price": trade.stop.trigger_price}
        if not decision.approved:
            stage = "BLOCKED" if decision.status == TrailingStopDecisionStatus.BLOCKED else "REJECT"
            print(f"[TRAILING_STOP][{stage}] trade_id={trade.trade_id} reason={decision.reason}")
            self._record_trailing_decision(
                trade,
                decision,
                event_type=StopAuditEventType.STOP_REJECTED,
                previous_stop_price=previous_stop,
                status=decision.status.value,
            )
            return {
                "updated": False,
                "reason": decision.blocked_reason or decision.reason,
                "stop_price": trade.stop.trigger_price,
                "status": decision.status.value,
            }

        if (
            self.execution_provider is not None
            and self.run_mode in {"PAPER", "LIVE"}
            and trade.stop.broker_order_id
        ):
            try:
                print(f"[TRAILING_STOP][MODIFY] trade_id={trade.trade_id} broker_order_id={trade.stop.broker_order_id}")
                self.execution_provider.modify_stop_order(
                    broker_order_id=trade.stop.broker_order_id,
                    symbol=trade.symbol,
                    side=trade.stop.side,
                    quantity=decision.quantity,
                    new_stop_price=float(decision.proposed_stop_price),
                    trade_id=trade.trade_id,
                )
            except Exception as exc:  # defensive broker boundary
                print(f"[TRAILING_STOP][FAILED] trade_id={trade.trade_id} reason=TRAILING_STOP_MODIFY_FAILED error={exc}")
                self._record_trailing_decision(
                    trade,
                    decision,
                    event_type=StopAuditEventType.STOP_REJECTED,
                    previous_stop_price=previous_stop,
                    status=TrailingStopDecisionStatus.FAILED.value,
                    error=str(exc),
                )
                return {
                    "updated": False,
                    "reason": "TRAILING_STOP_MODIFY_FAILED",
                    "stop_price": trade.stop.trigger_price,
                    "status": TrailingStopDecisionStatus.FAILED.value,
                }

        if trade.state != PositionLifecycleState.TRAILING_ACTIVE:
            self._transition(trade, PositionLifecycleState.TRAILING_ACTIVE, "price_reached_trailing_activation")
            print(f"[TRAILING_STOP][MODIFY] trade_id={trade.trade_id} action=activate trigger={trade.trailing_activation:.4f}")
        trade.high_water_mark = reference_price
        trade.trailing_active = True
        trade.stop.trigger_price = float(decision.proposed_stop_price)
        trade.stop.quantity = decision.quantity
        trade.last_update_ts = self._ts()
        print(f"[TRAILING_STOP][MODIFY] trade_id={trade.trade_id} new_stop={trade.stop.trigger_price:.4f} reference={trade.high_water_mark:.4f}")
        self._record_stop_event(
            trade,
            StopAuditEventType.STOP_TIGHTENED,
            stop_price=trade.stop.trigger_price,
            previous_stop_price=previous_stop,
            active_stop_order_id=trade.stop.broker_order_id,
            status=trade.stop.status,
            reason="trailing_update",
            payload=decision.to_audit_payload(),
        )
        return {"updated": True, "stop_price": trade.stop.trigger_price, "state": trade.state.value}

    def replace_stop(
        self,
        *,
        trade_id: str,
        requested_by_strategy: str,
        new_stop_price: float,
        risk_authorized_override: bool = False,
        override_reason: str | None = None,
    ) -> dict[str, Any]:
        trade = self._trades.get(str(trade_id))
        if trade is None or trade.stop is None:
            return {"allowed": False, "reason_code": "TRADE_MISSING_OR_UNPROTECTED"}
        if trade.selected_stop_units:
            return {"allowed": False, "reason_code": "SELECTED_UNIT_COORDINATION_REQUIRED"}
        previous_stop = float(trade.stop.trigger_price)
        try:
            decision = validate_stop_update(
                authority=self._authority_for_trade(trade),
                requested_by_strategy=requested_by_strategy,
                side=trade.side,
                current_stop_price=previous_stop,
                candidate_stop_price=float(new_stop_price),
                entry_price=trade.avg_fill_price,
                risk_authorized_override=risk_authorized_override,
                override_reason=override_reason,
            )
        except StopAuthorityError as exc:
            return {"allowed": False, "reason_code": exc.reason_code, "reason": str(exc)}

        if (
            self.execution_provider is not None
            and self.run_mode in {"PAPER", "LIVE"}
            and trade.stop.broker_order_id
        ):
            result = self.execution_provider.modify_stop_order(
                broker_order_id=trade.stop.broker_order_id,
                symbol=trade.symbol,
                side=trade.stop.side,
                quantity=trade.filled_qty,
                new_stop_price=float(new_stop_price),
                trade_id=trade.trade_id,
            )
            if not isinstance(result, dict) or str(result.get("status", "")).upper() in {"REJECTED", "FAILED", "CANCELLED", "CANCELED", "UNKNOWN", ""}:
                return {"allowed": False, "reason_code": "STOP_MODIFICATION_UNCONFIRMED"}
        trade.stop.trigger_price = float(new_stop_price)
        trade.stop.status = "REPLACED"
        trade.last_update_ts = self._ts()
        event_type = (
            StopAuditEventType.STOP_TIGHTENED
            if decision["tightening"]
            else StopAuditEventType.STOP_REPLACED
        )
        self._record_stop_event(
            trade,
            event_type,
            stop_price=trade.stop.trigger_price,
            previous_stop_price=previous_stop,
            active_stop_order_id=trade.stop.broker_order_id,
            status=trade.stop.status,
            reason=decision["reason_code"],
            payload={"risk_authorized_override": bool(risk_authorized_override), "override_reason": override_reason},
        )
        return {"allowed": True, **decision, "stop_price": trade.stop.trigger_price}

    def cancel_stop(
        self,
        *,
        trade_id: str,
        requested_by_strategy: str,
        risk_authorized_override: bool = False,
        reason: str | None = None,
    ) -> dict[str, Any]:
        trade = self._trades.get(str(trade_id))
        if trade is None or trade.stop is None:
            return {"allowed": False, "reason_code": "TRADE_MISSING_OR_UNPROTECTED"}
        if trade.selected_stop_units:
            return {"allowed": False, "reason_code": "SELECTED_UNIT_COORDINATION_REQUIRED"}
        if str(requested_by_strategy or "") != trade.strategy_id:
            return {
                "allowed": False,
                "reason_code": "STOP_OWNERSHIP_CONFLICT",
                "owner_strategy": trade.strategy_id,
            }
        if not risk_authorized_override:
            return {"allowed": False, "reason_code": "STOP_CANCEL_REQUIRES_RISK_AUTHORITY"}
        if not str(reason or "").strip():
            return {"allowed": False, "reason_code": "RISK_OVERRIDE_REASON_REQUIRED"}
        broker_order_id = trade.stop.broker_order_id
        if self.execution_provider is not None and broker_order_id and self.run_mode in {"PAPER", "LIVE"}:
            self.execution_provider.cancel_order(broker_order_id=str(broker_order_id))
        trade.stop.status = "CANCELLED"
        trade.stop.broker_order_id = None
        trade.stop.pending_intent_id = None
        trade.stop.emergency_stop_exception = str(reason or "").strip()
        self._record_stop_event(
            trade,
            StopAuditEventType.STOP_CANCELLED,
            stop_price=trade.stop.trigger_price,
            active_stop_order_id=broker_order_id,
            status=trade.stop.status,
            reason=reason,
        )
        return {"allowed": True, "reason_code": "RISK_AUTHORIZED_STOP_CANCEL", "broker_order_id": broker_order_id}

    @staticmethod
    def _extract_fill_price(payload: dict[str, Any]) -> float | None:
        for key in ("price", "avg_fill_price", "avgPrice", "fill_price"):
            raw = payload.get(key)
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0.0:
                return value
        return None

    @staticmethod
    def _normalize_exit_execution_time(value: Any) -> str:
        # Use the callback owner's strict parser so retained ISO journal facts
        # and raw TWS execution strings identify the same broker instant.
        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient

        stamp = IbkrClient.normalize_native_execution_time(value)
        return stamp.astimezone(timezone.utc).isoformat()

    @classmethod
    def _extract_fill_time(cls, payload: dict[str, Any]) -> str | None:
        supplied = [payload[key] for key in ("fill_time", "time", "timestamp")
                    if key in payload and payload[key] is not None]
        if not supplied:
            return None
        try:
            normalized = {cls._normalize_exit_execution_time(value) for value in supplied}
        except (TypeError, ValueError, OverflowError):
            return None
        if len(normalized) != 1:
            return None
        return normalized.pop()

    def _tighten_stop_after_take_profit(self, trade: ManagedTradeLifecycle, remaining_qty: int) -> None:
        if trade.stop is None:
            return
        side_u = str(trade.side or "").upper()
        previous_stop = float(trade.stop.trigger_price)
        if side_u in {"LONG", "BUY"}:
            candidate = max(float(trade.stop.trigger_price), float(trade.avg_fill_price))
        elif side_u in {"SHORT", "SELL"}:
            candidate = min(float(trade.stop.trigger_price), float(trade.avg_fill_price))
        else:
            candidate = float(trade.stop.trigger_price)
        decision = self.trailing_stop_authority.evaluate_update(
            symbol=trade.symbol,
            side=trade.side,
            current_stop_price=previous_stop,
            proposed_stop_price=candidate,
            quantity=int(remaining_qty),
            live_position_quantity=int(remaining_qty),
            has_active_stop=self._has_active_stop_for_trailing(trade),
            recovery_complete=self.startup_recovery_complete,
            run_mode=self.run_mode,
            trigger_price=trade.exit_fill_price,
            reference_price=trade.avg_fill_price,
            allow_same_price=True,
            source="take_profit_partial",
        )
        self._log_trailing_decision(decision)
        if not decision.approved:
            stage = "BLOCKED" if decision.status == TrailingStopDecisionStatus.BLOCKED else "REJECT"
            print(f"[TRAILING_STOP][{stage}] trade_id={trade.trade_id} reason={decision.reason}")
            self._record_trailing_decision(
                trade,
                decision,
                event_type=StopAuditEventType.STOP_REJECTED,
                previous_stop_price=previous_stop,
                status=decision.status.value,
            )
            return
        if self.execution_provider is not None and self.run_mode in {"PAPER", "LIVE"} and trade.stop.broker_order_id:
            try:
                print(f"[TRAILING_STOP][MODIFY] trade_id={trade.trade_id} broker_order_id={trade.stop.broker_order_id}")
                self.execution_provider.modify_stop_order(
                    broker_order_id=trade.stop.broker_order_id,
                    symbol=trade.symbol,
                    side=trade.stop.side,
                    quantity=int(remaining_qty),
                    new_stop_price=float(decision.proposed_stop_price),
                    trade_id=trade.trade_id,
                )
            except Exception as exc:  # defensive broker boundary
                print(f"[TRAILING_STOP][FAILED] trade_id={trade.trade_id} reason=TRAILING_STOP_MODIFY_FAILED error={exc}")
                self._record_trailing_decision(
                    trade,
                    decision,
                    event_type=StopAuditEventType.STOP_REJECTED,
                    previous_stop_price=previous_stop,
                    status=TrailingStopDecisionStatus.FAILED.value,
                    error=str(exc),
                )
                return

        trade.stop.trigger_price = float(decision.proposed_stop_price)
        trade.stop.quantity = int(remaining_qty)
        trade.last_update_ts = self._ts()
        print(
            "[TAKE_PROFIT][PARTIAL] "
            f"trade_id={trade.trade_id} symbol={trade.symbol} stop_qty={remaining_qty} stop={trade.stop.trigger_price:.4f}"
        )
        self._record_stop_event(
            trade,
            StopAuditEventType.STOP_TIGHTENED,
            stop_price=trade.stop.trigger_price,
            previous_stop_price=previous_stop,
            active_stop_order_id=trade.stop.broker_order_id,
            status=trade.stop.status,
            reason="take_profit_partial_break_even",
            payload=decision.to_audit_payload(),
        )

    def record_exit_fill(
        self,
        *,
        trade_id: str,
        fill_price: float,
        fill_time: str,
        actual_qty: int,
        exit_order_id: str | None = None,
        reason: str,
    ) -> dict[str, Any]:
        trade = self._trades.get(str(trade_id))
        if trade is None:
            return {"success": False, "error": "trade_not_found"}
        if not math.isfinite(float(fill_price)) or float(fill_price) <= 0.0:
            print(f"[LIFECYCLE][EXIT_FILL_REJECTED] trade_id={trade_id} reason=invalid_fill_price value={fill_price}")
            return {"success": False, "error": "invalid_fill_price"}
        fill_time_text = str(fill_time or "").strip()
        if not fill_time_text:
            print(f"[LIFECYCLE][EXIT_FILL_REJECTED] trade_id={trade_id} reason=missing_fill_time")
            return {"success": False, "error": "missing_fill_time"}
        qty = int(actual_qty or 0)
        if qty <= 0:
            return {"success": False, "error": "invalid_qty"}
        if qty > int(trade.filled_qty):
            print(
                "[LIFECYCLE][EXIT_FILL_REJECTED] "
                f"trade_id={trade_id} reason=qty_exceeds_open requested={qty} open={trade.filled_qty}"
            )
            return {"success": False, "error": "qty_exceeds_open"}

        side_u = str(trade.side or "").upper()
        if side_u in {"LONG", "BUY"}:
            realized_increment = (float(fill_price) - float(trade.avg_fill_price)) * float(qty)
        else:
            realized_increment = (float(trade.avg_fill_price) - float(fill_price)) * float(qty)

        attribution = self._exit_attribution(reason)
        target_fill_result = None
        if attribution == "TAKE_PROFIT" and trade.target is not None and trade.target.target_id:
            target_fill_result = self.take_profit_authority.record_fill(
                target_id=trade.target.target_id,
                fill_quantity=qty,
                live_position_quantity_before=int(trade.filled_qty),
                broker_order_id=str(exit_order_id) if exit_order_id is not None else trade.target.broker_order_id,
                realized_pnl=float(realized_increment),
            )
            if not target_fill_result.accepted:
                self._record_take_profit_event(
                    trade,
                    target_fill_result.lifecycle_event,
                    target_fill_result.to_audit_payload(),
                )
                return {"success": False, "error": target_fill_result.reason_code}

        if trade.selected_stop_units:
            leg = self.selected_unit_leg(trade, broker_order_id=exit_order_id)
            if leg is None or leg.filled_quantity + qty > leg.quantity:
                return {"success": False, "error": "unit_close_leg_quantity_conflict"}
            leg.filled_quantity += qty
            leg.independently_confirmed = False
        remaining_qty = int(trade.filled_qty) - qty
        trade.filled_qty = remaining_qty
        trade.exited_qty += qty
        trade.exit_fill_price = float(fill_price)
        trade.exit_fill_time = fill_time_text
        trade.exit_order_id = str(exit_order_id) if exit_order_id is not None else trade.exit_order_id
        trade.realized_pnl += float(realized_increment)
        trade.realized_pnl_by_exit_reason[attribution] = (
            float(trade.realized_pnl_by_exit_reason.get(attribution, 0.0)) + float(realized_increment)
        )
        trade.last_update_ts = self._ts()
        self._pending_exit_requests.pop(trade.trade_id, None)
        print(
            "[TRADE][EXIT_FILLED] "
            f"trade_id={trade.trade_id} qty={qty} pnl={float(trade.realized_pnl):.4f}"
        )

        if remaining_qty > 0:
            trade.partial_exit_count += 1
            if target_fill_result is not None:
                trade.target.status = target_fill_result.status
                self._record_take_profit_event(
                    trade,
                    target_fill_result.lifecycle_event,
                    target_fill_result.to_audit_payload(),
                )
            if attribution == "TAKE_PROFIT":
                self._tighten_stop_after_take_profit(trade, remaining_qty)
            self._update_in_memory_state()
            print(
                "[LIFECYCLE][EXIT_PARTIAL] "
                f"symbol={trade.symbol} trade_id={trade.trade_id} partial_qty={qty} remaining_qty={remaining_qty} "
                f"partial_exit_count={trade.partial_exit_count} "
                f"fill_price={float(fill_price):.4f} realized_increment={float(realized_increment):.4f}"
            )
            return {
                "success": True,
                "trade_id": trade.trade_id,
                "partial": True,
                "remaining_qty": remaining_qty,
                "realized_increment": float(realized_increment),
                "realized_pnl": float(trade.realized_pnl),
                "state": trade.state.value,
            }

        if target_fill_result is not None:
            trade.target.status = target_fill_result.status
            self._record_take_profit_event(
                trade,
                target_fill_result.lifecycle_event,
                target_fill_result.to_audit_payload(),
            )
        self.mark_exit_pending(trade.trade_id, reason)
        self.mark_exited(trade.trade_id, reason)
        trade.selected_exit_pending = None
        assert remaining_qty == 0, "EXITED invariant violation: remaining_qty must be zero"
        self._update_in_memory_state()
        return {
            "success": True,
            "trade_id": trade.trade_id,
            "partial": False,
            "remaining_qty": 0,
            "realized_increment": float(realized_increment),
            "realized_pnl": float(trade.realized_pnl),
            "state": trade.state.value,
        }

    def evaluate_trade_management(self, *, trade_id: str, current_price: float) -> list[dict[str, Any]]:
        trade = self._trades.get(str(trade_id))
        if trade is None or int(trade.filled_qty or 0) <= 0 or trade.selected_stop_units:
            return []
        if trade.state in {PositionLifecycleState.EXIT_PENDING, PositionLifecycleState.EXITED, PositionLifecycleState.LIFECYCLE_FAILURE}:
            return []
        if trade.trade_id in self._pending_exit_requests:
            return []

        price = float(current_price)
        intents: list[dict[str, Any]] = []
        expected_partial_exits = 1
        if trade.target is not None and TakeProfitAuthority._hits_target(trade.side, price, float(trade.target.trigger_price)):
            if trade.partial_exit_count >= expected_partial_exits:
                return []
            partial_qty = int(trade.target.quantity or 0)
            if partial_qty <= 0:
                partial_qty = TakeProfitAuthority.scale_out_quantity(
                    live_position_quantity=int(trade.filled_qty),
                    fraction=0.5,
                )
            partial_qty = min(partial_qty, int(trade.filled_qty))
            intents.extend(self._create_exit_request(trade=trade, qty=partial_qty, reason="TARGET1_PARTIAL"))
            return intents

        if trade.stop is not None and price <= float(trade.stop.trigger_price):
            intents.extend(self._create_exit_request(trade=trade, qty=int(trade.filled_qty), reason="STOP_EXIT"))
        return intents

    def _create_exit_request(self, *, trade: ManagedTradeLifecycle, qty: int, reason: str) -> list[dict[str, Any]]:
        if trade.trade_id in self._pending_exit_requests:
            return []
        requested_qty = int(qty or 0)
        if requested_qty <= 0:
            return []
        intent_id = f"{trade.trade_id}-EXIT-{len(self._pending_exit_requests) + 1}"
        self._pending_exit_requests[trade.trade_id] = {
            "intent_id": intent_id,
            "requested_qty": requested_qty,
            "reason": str(reason),
            "created_at": self._ts(),
        }
        self.mark_exit_pending(trade.trade_id, f"exit_request:{reason}")
        print(
            "[TRADE][EXIT_REQUEST] "
            f"trade_id={trade.trade_id} qty={requested_qty} reason={reason}"
        )
        return [
            {
                "trade_id": trade.trade_id,
                "symbol": trade.symbol,
                "side": "SELL",
                "action": "EXIT",
                "qty": requested_qty,
                "reason": str(reason),
                "intent_id": intent_id,
            }
        ]

    def execute_exit_intents(self, *, intents: list[Any], execute_intents_fn: Any) -> list[Any]:
        if not intents:
            return []
        for intent in intents:
            print(
                "[EXECUTION][EXIT_SUBMIT] "
                f"trade_id={intent.get('trade_id', 'UNKNOWN')} intent_id={intent.get('intent_id', 'UNKNOWN')}"
            )
        return list(execute_intents_fn(intents=intents))

    @staticmethod
    def _exit_execution_id(payload: dict[str, Any]) -> tuple[str | None, str | None]:
        identity_container_present = any(
            key in payload for key in ("exec_id", "execId", "execution_id", "execution")
        )
        supplied = [payload[key] for key in ("exec_id", "execId", "execution_id") if key in payload]
        execution = payload.get("execution")
        if isinstance(execution, dict):
            supplied.extend(execution[key] for key in ("exec_id", "execId", "execution_id") if key in execution)
        elif execution is not None:
            supplied.extend(
                value for key in ("exec_id", "execId", "execution_id")
                if (value := getattr(execution, key, None)) is not None
            )
        if not supplied and not identity_container_present:
            # Retain compatibility for existing synthetic component callbacks.
            # Native IBKR execDetails should always supply an execution identity.
            return None, None
        if not supplied:
            return None, "invalid_execution_identity"
        if any(type(value) is not str or not value.strip() for value in supplied):
            return None, "invalid_execution_identity"
        identities = {value.strip() for value in supplied}
        if len(identities) != 1:
            return None, "conflicting_execution_identity"
        return identities.pop(), None

    @staticmethod
    def _exit_execution_quantity(payload: dict[str, Any]) -> int | None:
        supplied = [payload[key] for key in ("shares", "filled", "qty") if key in payload]
        if not supplied or any(isinstance(value, bool) for value in supplied):
            return None
        try:
            numeric = [float(value) for value in supplied]
        except (TypeError, ValueError, OverflowError):
            return None
        if (any(not math.isfinite(value) or value <= 0 or not value.is_integer() for value in numeric)
                or len(set(numeric)) != 1):
            return None
        return int(numeric[0])

    def _exit_execution_disposition(
        self,
        *,
        trade: ManagedTradeLifecycle,
        execution_id: str | None,
        facts: dict[str, Any],
    ) -> str:
        if execution_id is None:
            return "NEW_UNIDENTIFIED"
        for owner in self._trades.values():
            if execution_id in owner.retained_exit_execution_ids:
                return "RETAINED_UNVERIFIED"
            prior = owner.applied_exit_executions.get(execution_id)
            if prior is None:
                continue
            return "DUPLICATE" if owner.trade_id == trade.trade_id and prior == facts else "CONFLICT"
        return "NEW"

    @staticmethod
    def _remember_exit_execution(
        trade: ManagedTradeLifecycle,
        *,
        execution_id: str | None,
        facts: dict[str, Any],
    ) -> None:
        if execution_id is not None:
            trade.applied_exit_executions[execution_id] = dict(facts)

    @staticmethod
    def _restore_exit_executions(lifecycle: Any | None, *, trade_id: str) -> dict[str, dict[str, Any]]:
        if lifecycle is None or not hasattr(lifecycle, "applied_exit_executions"):
            return {}
        raw = getattr(lifecycle, "applied_exit_executions")
        if type(raw) is not dict:
            raise ValueError("invalid retained exit execution history")
        restored: dict[str, dict[str, Any]] = {}
        required = {"trade_id", "order_id", "leg", "quantity", "price", "time"}
        for raw_execution_id, raw_facts in raw.items():
            if (type(raw_execution_id) is not str or not raw_execution_id.strip()
                    or type(raw_facts) is not dict or set(raw_facts) != required):
                raise ValueError("invalid retained exit execution history")
            execution_id = raw_execution_id.strip()
            if raw_execution_id != execution_id or execution_id in restored:
                raise ValueError("invalid retained exit execution history")
            quantity = raw_facts["quantity"]
            price = raw_facts["price"]
            facts_trade_id = raw_facts["trade_id"]
            order_id = raw_facts["order_id"]
            leg = raw_facts["leg"]
            fill_time = raw_facts["time"]
            if (type(quantity) is not int or isinstance(quantity, bool) or quantity <= 0
                    or isinstance(price, bool) or not isinstance(price, (int, float))
                    or not math.isfinite(float(price)) or float(price) <= 0
                    or type(facts_trade_id) is not str or facts_trade_id != trade_id
                    or type(order_id) is not str or not order_id.strip()
                    or type(leg) is not str or leg not in {"STOP", "TARGET"}
                    or type(fill_time) is not str or not fill_time.strip()):
                raise ValueError("invalid retained exit execution history")
            try:
                normalized_fill_time = PostFillLifecycleEngine._normalize_exit_execution_time(
                    fill_time)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("invalid retained exit execution history") from exc
            restored[execution_id] = {
                "trade_id": trade_id,
                "order_id": order_id.strip(),
                "leg": leg,
                "quantity": quantity,
                "price": float(price),
                "time": normalized_fill_time,
            }
        return restored

    @staticmethod
    def _restore_exit_execution_tombstones(
        lifecycle: Any | None,
        *, known_execution_ids: set[str],
    ) -> set[str]:
        if lifecycle is None or not hasattr(lifecycle, "retained_exit_execution_ids"):
            return set()
        raw = getattr(lifecycle, "retained_exit_execution_ids")
        if (type(raw) is not set
                or any(type(value) is not str or not value or value != value.strip() for value in raw)
                or raw & known_execution_ids):
            raise ValueError("invalid retained exit execution history")
        return set(raw)

    def handle_broker_callback(self, payload: dict[str, Any]) -> dict[str, Any]:
        event_type = str(payload.get("event_type", "") or "").lower()
        if event_type not in {"execdetails", "orderstatus"}:
            return {"handled": False, "reason": "unsupported_event"}
        order_id = str(payload.get("order_id") or payload.get("orderId") or "").strip()
        status = str(payload.get("status", "") or "").upper()
        if not order_id:
            return {"handled": False, "reason": "missing_order_id"}

        for trade in self._trades.values():
            stop = trade.stop
            target = trade.target
            if stop and str(stop.broker_order_id or "") == order_id:
                if event_type == "orderstatus" and status:
                    stop.status = status
                if event_type == "execdetails":
                    print(f"[IBKR][EXEC_DETAILS] trade_id={trade.trade_id} symbol={trade.symbol} exit_leg=STOP")
                    fill_price = self._extract_fill_price(payload)
                    fill_time = self._extract_fill_time(payload)
                    fill_qty = self._exit_execution_quantity(payload)
                    execution_id, identity_error = self._exit_execution_id(payload)
                    if identity_error:
                        return {"handled": False, "trade_id": trade.trade_id, "error": identity_error}
                    if fill_price is None or fill_time is None or fill_qty is None:
                        return {"handled": False, "trade_id": trade.trade_id, "error": "missing_fill_truth"}
                    execution_facts = {
                        "trade_id": trade.trade_id,
                        "order_id": order_id,
                        "leg": "STOP",
                        "quantity": fill_qty,
                        "price": fill_price,
                        "time": fill_time,
                    }
                    disposition = self._exit_execution_disposition(
                        trade=trade, execution_id=execution_id, facts=execution_facts)
                    if disposition == "DUPLICATE":
                        return {
                            "handled": True,
                            "trade_id": trade.trade_id,
                            "exit_reason": "STOP_FILLED",
                            "duplicate_execution": True,
                        }
                    if disposition == "RETAINED_UNVERIFIED":
                        return {
                            "handled": False,
                            "trade_id": trade.trade_id,
                            "error": "retained_execution_identity_unverifiable",
                        }
                    if disposition == "CONFLICT":
                        return {
                            "handled": False,
                            "trade_id": trade.trade_id,
                            "error": "conflicting_execution_identity",
                        }
                    self._record_stop_event(
                        trade,
                        StopAuditEventType.STOP_TRIGGERED,
                        stop_price=stop.trigger_price,
                        active_stop_order_id=stop.broker_order_id,
                        status="FILLED",
                        reason="stop_fill_broker",
                        payload={"fill_price": fill_price, "fill_time": fill_time},
                    )
                    exit_result = self.record_exit_fill(
                        trade_id=trade.trade_id,
                        fill_price=fill_price,
                        fill_time=fill_time,
                        actual_qty=fill_qty,
                        exit_order_id=order_id,
                        reason="stop_fill_broker",
                    )
                    if not exit_result.get("success"):
                        return {"handled": False, "trade_id": trade.trade_id, **exit_result}
                    self._remember_exit_execution(
                        trade, execution_id=execution_id, facts=execution_facts)
                    if target:
                        if trade.state == PositionLifecycleState.EXITED:
                            target.status = "CANCEL_PENDING"
                            if self.execution_provider is not None and target.broker_order_id:
                                try:
                                    self.execution_provider.cancel_order(broker_order_id=str(target.broker_order_id))
                                    target.status = "CANCELLED"
                                    if target.target_id:
                                        cancelled = self.take_profit_authority.mark_cancelled(
                                            target_id=target.target_id,
                                            reason="stop_exit_filled_cancel_remaining_target",
                                        )
                                        self._record_take_profit_event(
                                            trade,
                                            cancelled.lifecycle_event,
                                            cancelled.to_audit_payload(),
                                        )
                                except Exception as exc:
                                    target.status = "CANCEL_FAILED"
                                    print(
                                        "[LIFECYCLE][CANCEL_FAILED] "
                                        f"trade_id={trade.trade_id} symbol={trade.symbol} order_id={target.broker_order_id} reason={exc}"
                                    )
                    return {
                        "handled": True,
                        "trade_id": trade.trade_id,
                        "exit_reason": "STOP_FILLED",
                        "cancel_order_id": target.broker_order_id if target and trade.state == PositionLifecycleState.EXITED else None,
                        "partial": bool(exit_result.get("partial")),
                    }
                return {"handled": True, "trade_id": trade.trade_id, "leg": "STOP", "status": stop.status}

            if target and str(target.broker_order_id or "") == order_id:
                if event_type == "orderstatus" and status:
                    target.status = status
                    if status in {"CANCELLED", "CANCELED"} and target.target_id:
                        cancelled = self.take_profit_authority.mark_cancelled(
                            target_id=target.target_id,
                            reason="broker_cancel_status",
                        )
                        self._record_take_profit_event(
                            trade,
                            cancelled.lifecycle_event,
                            cancelled.to_audit_payload(),
                        )
                    elif status in {"REJECTED", "INACTIVE"} and target.target_id:
                        rejected = self.take_profit_authority.mark_rejected(
                            target_id=target.target_id,
                            reason=f"broker_status:{status}",
                        )
                        self._record_take_profit_event(
                            trade,
                            rejected.lifecycle_event,
                            rejected.to_audit_payload(),
                        )
                if event_type == "execdetails":
                    print(f"[IBKR][EXEC_DETAILS] trade_id={trade.trade_id} symbol={trade.symbol} exit_leg=TARGET")
                    fill_price = self._extract_fill_price(payload)
                    fill_time = self._extract_fill_time(payload)
                    fill_qty = self._exit_execution_quantity(payload)
                    execution_id, identity_error = self._exit_execution_id(payload)
                    if identity_error:
                        return {"handled": False, "trade_id": trade.trade_id, "error": identity_error}
                    if fill_price is None or fill_time is None or fill_qty is None:
                        return {"handled": False, "trade_id": trade.trade_id, "error": "missing_fill_truth"}
                    execution_facts = {
                        "trade_id": trade.trade_id,
                        "order_id": order_id,
                        "leg": "TARGET",
                        "quantity": fill_qty,
                        "price": fill_price,
                        "time": fill_time,
                    }
                    disposition = self._exit_execution_disposition(
                        trade=trade, execution_id=execution_id, facts=execution_facts)
                    if disposition == "DUPLICATE":
                        return {
                            "handled": True,
                            "trade_id": trade.trade_id,
                            "exit_reason": "TARGET_FILLED",
                            "duplicate_execution": True,
                        }
                    if disposition == "RETAINED_UNVERIFIED":
                        return {
                            "handled": False,
                            "trade_id": trade.trade_id,
                            "error": "retained_execution_identity_unverifiable",
                        }
                    if disposition == "CONFLICT":
                        return {
                            "handled": False,
                            "trade_id": trade.trade_id,
                            "error": "conflicting_execution_identity",
                        }
                    exit_result = self.record_exit_fill(
                        trade_id=trade.trade_id,
                        fill_price=fill_price,
                        fill_time=fill_time,
                        actual_qty=fill_qty,
                        exit_order_id=order_id,
                        reason="target_fill_broker",
                    )
                    if not exit_result.get("success"):
                        return {"handled": False, "trade_id": trade.trade_id, **exit_result}
                    self._remember_exit_execution(
                        trade, execution_id=execution_id, facts=execution_facts)
                    if stop:
                        if trade.state == PositionLifecycleState.EXITED:
                            stop.status = "CANCEL_PENDING"
                            if self.execution_provider is not None and stop.broker_order_id:
                                try:
                                    self.execution_provider.cancel_order(broker_order_id=str(stop.broker_order_id))
                                    stop.status = "CANCELLED"
                                except Exception as exc:
                                    stop.status = "CANCEL_FAILED"
                                    print(
                                        "[LIFECYCLE][CANCEL_FAILED] "
                                        f"trade_id={trade.trade_id} symbol={trade.symbol} order_id={stop.broker_order_id} reason={exc}"
                                    )
                    return {
                        "handled": True,
                        "trade_id": trade.trade_id,
                        "exit_reason": "TARGET_FILLED",
                        "cancel_order_id": stop.broker_order_id if stop and trade.state == PositionLifecycleState.EXITED else None,
                        "partial": bool(exit_result.get("partial")),
                    }
                return {"handled": True, "trade_id": trade.trade_id, "leg": "TARGET", "status": target.status}
        return {"handled": False, "reason": "order_not_mapped"}

    def _uses_paper_selected_stop(self, trade: ManagedTradeLifecycle) -> bool:
        return (self.run_mode == "PAPER" and trade.preserve_selected_protection
                and trade.intended_qty == 1 and trade.selected_target_price is None)

    def _repair_missing_stop(self, trade: ManagedTradeLifecycle, reason: str) -> bool:
        if trade.selected_stop_units:
            return False  # A generic whole-quantity replacement would overlap units.
        if self._uses_paper_selected_stop(trade):
            return False  # Missing broker evidence cannot authorize a second protective order.
        if self.execution_provider is None or self.run_mode not in {"PAPER", "LIVE"}:
            return False
        if trade.stop is None:
            return False
        try:
            result = self.execution_provider.place_stop_order(
                symbol=trade.symbol,
                side=trade.stop.side,
                quantity=trade.filled_qty,
                stop_price=trade.stop.trigger_price,
                trade_id=trade.trade_id,
                parent_order_id=trade.trade_id,
            )
            trade.stop.broker_order_id = str(result.get("broker_order_id"))
            trade.stop.status = str(result.get("status") or "Submitted")
            self._record_stop_event(
                trade,
                StopAuditEventType.STOP_RECOVERY_RESULT,
                stop_price=trade.stop.trigger_price,
                active_stop_order_id=trade.stop.broker_order_id,
                pending_stop_order_intent=trade.stop.pending_intent_id,
                status=trade.stop.status,
                reason=reason,
                recovery_classification=StopRecoveryClassification.STOP_RECOVERED,
            )
            print(
                "[LIFECYCLE][CRITICAL][PROTECTION_REPAIRED] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} reason={reason} stop_order_id={trade.stop.broker_order_id}"
            )
            return True
        except Exception as exc:
            self._record_stop_event(
                trade,
                StopAuditEventType.STOP_RECOVERY_RESULT,
                stop_price=trade.stop.trigger_price,
                active_stop_order_id=trade.stop.broker_order_id,
                pending_stop_order_intent=trade.stop.pending_intent_id,
                status="REPAIR_FAILED",
                reason=f"{reason}:{exc}",
                recovery_classification=StopRecoveryClassification.STOP_UNSAFE,
            )
            print(
                "[LIFECYCLE][CRITICAL][PROTECTION_REPAIR_FAILED] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} reason={reason} error={exc}"
            )
            return False

    def _repair_missing_target(self, trade: ManagedTradeLifecycle, reason: str) -> bool:
        if trade.selected_stop_units:
            return False  # A generic whole-quantity replacement would overlap units.
        if self.execution_provider is None or self.run_mode not in {"PAPER", "LIVE"}:
            return False
        if trade.target is None:
            return False
        try:
            if trade.target.target_id:
                superseded = self.take_profit_authority.supersede_target(
                    target_id=trade.target.target_id,
                    reason=reason,
                )
                self._record_take_profit_event(
                    trade,
                    superseded.lifecycle_event,
                    superseded.to_audit_payload(),
                )
                replacement = self.take_profit_authority.create_fixed_price_target(
                    trade_id=trade.trade_id,
                    symbol=trade.symbol,
                    side=trade.side,
                    target_price=trade.target.trigger_price,
                    live_position_quantity=trade.filled_qty,
                    source_strategy=trade.strategy_id,
                    target_stage=trade.target.target_stage or "PARTIAL_1",
                    quantity=min(int(trade.target.quantity or trade.filled_qty), int(trade.filled_qty)),
                    rationale=f"replacement target after missing broker order: {reason}",
                )
                if not replacement.accepted:
                    self._record_take_profit_event(
                        trade,
                        replacement.lifecycle_event,
                        replacement.to_audit_payload(),
                    )
                    return False
                trade.target.target_id = replacement.target_id
                trade.target.quantity = replacement.target_quantity
                trade.target.target_type = replacement.target_type
                trade.target.target_stage = replacement.target_stage
                trade.target.rationale = replacement.rationale
                self._record_take_profit_event(
                    trade,
                    replacement.lifecycle_event,
                    replacement.to_audit_payload(),
                )
            result = self.execution_provider.place_target_order(
                symbol=trade.symbol,
                side=trade.target.side,
                quantity=trade.target.quantity or trade.filled_qty,
                limit_price=trade.target.trigger_price,
                trade_id=trade.trade_id,
                parent_order_id=trade.trade_id,
            )
            trade.target.broker_order_id = str(result.get("broker_order_id"))
            trade.target.status = str(result.get("status") or "Submitted")
            if trade.target.target_id:
                submitted = self.take_profit_authority.mark_submitted(
                    target_id=trade.target.target_id,
                    broker_order_id=trade.target.broker_order_id,
                )
                self._record_take_profit_event(
                    trade,
                    submitted.lifecycle_event,
                    submitted.to_audit_payload(),
                )
            print(
                "[LIFECYCLE][DEGRADED][TARGET_REPAIRED] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} reason={reason} target_order_id={trade.target.broker_order_id}"
            )
            return True
        except Exception as exc:
            print(
                "[LIFECYCLE][DEGRADED][TARGET_REPAIR_FAILED] "
                f"trade_id={trade.trade_id} symbol={trade.symbol} reason={reason} error={exc}"
            )
            return False

    def _escalate_failsafe(self, trade: ManagedTradeLifecycle, *, reason: str) -> None:
        self._transition(trade, PositionLifecycleState.FAILSAFE_TRIGGERED, reason)
        self._transition(trade, PositionLifecycleState.LIFECYCLE_FAILURE, f"{reason}_terminal")

    def reconcile_orders(self, broker_orders: list[Any], *, repair: bool = True) -> dict[str, Any]:
        normalized = [self._order_fields(order) for order in broker_orders]
        open_ids = {
            row["order_id"]
            for row in normalized
            if row["order_id"] and not self._is_filled_status(row["status"]) and not self._is_cancelled_status(row["status"])
        }
        findings: list[dict[str, Any]] = []
        stop_recovery: list[dict[str, Any]] = []
        repaired = 0
        block_new_entries = False

        known_ids: set[str] = set()
        for trade in self._trades.values():
            if trade.selected_stop_units:
                for leg in trade.stop_legs:
                    if leg.broker_order_id:
                        known_ids.add(str(leg.broker_order_id))
                    if leg.quantity > leg.filled_quantity and str(leg.broker_order_id) not in open_ids:
                        leg.independently_confirmed = False
                        block_new_entries = True
                        findings.append({"trade_id": trade.trade_id, "issue": "SELECTED_UNIT_STOP_UNVERIFIED", "leg_id": leg.leg_id})
                continue  # No generic stop repair/resize or assumed replacement.
            if trade.stop and trade.stop.broker_order_id:
                known_ids.add(str(trade.stop.broker_order_id))
            if trade.target and trade.target.broker_order_id:
                known_ids.add(str(trade.target.broker_order_id))

            if trade.state in {PositionLifecycleState.EXITED, PositionLifecycleState.LIFECYCLE_FAILURE}:
                continue

            if trade.selected_exit_pending:
                # An explicit bound close-leg amendment must not trigger a
                # duplicate stop repair or masquerade as STP certification.
                block_new_entries = True
                continue

            uses_paper_selected_stop = self._uses_paper_selected_stop(trade)
            if (uses_paper_selected_stop and trade.stop is not None
                    and trade.stop.status in {"SUBMISSION_UNKNOWN", "UNVERIFIED"}):
                block_new_entries = True

            stop_missing = trade.stop is not None and (not trade.stop.broker_order_id or str(trade.stop.broker_order_id) not in open_ids)
            target_missing = trade.target is not None and (not trade.target.broker_order_id or str(trade.target.broker_order_id) not in open_ids)

            if stop_missing:
                recovery = classify_stop_recovery(
                    lifecycle_stop_order_id=trade.stop.broker_order_id if trade.stop else None,
                    lifecycle_stop_price=trade.stop.trigger_price if trade.stop else None,
                    broker_stop_orders=normalized,
                    symbol=trade.symbol,
                    broker_position_quantity=int(trade.filled_qty or 0),
                )
                recovery["trade_id"] = trade.trade_id
                stop_recovery.append(recovery)
                self._record_stop_event(
                    trade,
                    StopAuditEventType.STOP_RECOVERY_RESULT,
                    stop_price=trade.stop.trigger_price if trade.stop else None,
                    active_stop_order_id=trade.stop.broker_order_id if trade.stop else None,
                    status=trade.stop.status if trade.stop else None,
                    reason=recovery["reason_code"],
                    recovery_classification=recovery["classification"],
                    payload=recovery,
                )
                findings.append({"trade_id": trade.trade_id, "symbol": trade.symbol, "issue": "MISSING_STOP"})
                print(f"[LIFECYCLE][RECONCILIATION][MISSING_STOP] trade_id={trade.trade_id} symbol={trade.symbol}")
                repaired_stop = repair and self._repair_missing_stop(trade, "reconciliation_missing_stop")
                if repaired_stop:
                    repaired += 1
                    stop_recovery.append(
                        {
                            "trade_id": trade.trade_id,
                            "symbol": trade.symbol,
                            "classification": StopRecoveryClassification.STOP_RECOVERED.value,
                            "reason_code": "missing_stop_repaired",
                            "broker_order_id": trade.stop.broker_order_id if trade.stop else None,
                        }
                    )
                elif repair:
                    stop_recovery.append(
                        {
                            "trade_id": trade.trade_id,
                            "symbol": trade.symbol,
                            "classification": StopRecoveryClassification.STOP_UNSAFE.value,
                            "reason_code": "stop_repair_failed",
                        }
                    )
                    findings.append({"trade_id": trade.trade_id, "symbol": trade.symbol, "issue": "STOP_REPAIR_FAILED"})
                    block_new_entries = True
                    trade.failure_flags.append("STOP_REPAIR_FAILED")
                    print(f"[LIFECYCLE][CRITICAL][STOP_REPAIR_FAILED] trade_id={trade.trade_id} symbol={trade.symbol}")
                    self._escalate_failsafe(trade, reason="stop_repair_failed")
                    action = self.policy.fail_safe_action_live if self.run_mode == "LIVE" else self.policy.fail_safe_action_paper
                    print(f"[LIFECYCLE][FAILSAFE][{action}] trade_id={trade.trade_id} symbol={trade.symbol}")
            elif trade.stop is not None:
                recovery = classify_stop_recovery(
                    lifecycle_stop_order_id=trade.stop.broker_order_id,
                    lifecycle_stop_price=trade.stop.trigger_price,
                    broker_stop_orders=normalized,
                    symbol=trade.symbol,
                    broker_position_quantity=int(trade.filled_qty or 0),
                )
                recovery["trade_id"] = trade.trade_id
                stop_recovery.append(recovery)
                self._record_stop_event(
                    trade,
                    StopAuditEventType.STOP_RECOVERY_RESULT,
                    stop_price=trade.stop.trigger_price,
                    active_stop_order_id=trade.stop.broker_order_id,
                    status=trade.stop.status,
                    reason=recovery["reason_code"],
                    recovery_classification=recovery["classification"],
                    payload=recovery,
                )
                if recovery["classification"] == StopRecoveryClassification.STOP_STALE.value:
                    findings.append({"trade_id": trade.trade_id, "symbol": trade.symbol, "issue": "STALE_STOP"})
                    print(f"[LIFECYCLE][RECONCILIATION][STALE_STOP] trade_id={trade.trade_id} symbol={trade.symbol}")
                    if uses_paper_selected_stop:
                        # The generic inventory lacks the selected order's native ownership scope.
                        if trade.stop.status != "SUBMISSION_UNKNOWN":
                            trade.stop.status = "UNVERIFIED"
                        block_new_entries = True
                    elif repair and self.execution_provider is not None and trade.stop.broker_order_id:
                        self.execution_provider.modify_stop_order(
                            broker_order_id=trade.stop.broker_order_id,
                            symbol=trade.symbol,
                            side=trade.stop.side,
                            quantity=trade.filled_qty,
                            new_stop_price=trade.stop.trigger_price,
                            trade_id=trade.trade_id,
                        )
                        repaired += 1
                        stop_recovery.append(
                            {
                                "trade_id": trade.trade_id,
                                "symbol": trade.symbol,
                                "classification": StopRecoveryClassification.STOP_RECOVERED.value,
                                "reason_code": "stale_stop_repaired",
                                "broker_order_id": trade.stop.broker_order_id,
                            }
                        )
            if target_missing:
                findings.append({"trade_id": trade.trade_id, "symbol": trade.symbol, "issue": "MISSING_TARGET"})
                print(f"[LIFECYCLE][DEGRADED][TARGET_MISSING] trade_id={trade.trade_id} symbol={trade.symbol}")
                repaired_target = repair and self._repair_missing_target(trade, "reconciliation_missing_target")
                if repaired_target:
                    repaired += 1
                elif repair:
                    findings.append({"trade_id": trade.trade_id, "symbol": trade.symbol, "issue": "TARGET_REPAIR_FAILED"})
                    block_new_entries = True
                    trade.failure_flags.append("TARGET_REPAIR_FAILED")
                    print(
                        f"[LIFECYCLE][DEGRADED][TARGET_REPAIR_FAILED] trade_id={trade.trade_id} symbol={trade.symbol} "
                        "policy=stop_intact_no_forced_flatten"
                    )
                    self._escalate_failsafe(trade, reason="target_repair_failed")
                    action = self.policy.fail_safe_action_live if self.run_mode == "LIVE" else self.policy.fail_safe_action_paper
                    print(f"[LIFECYCLE][FAILSAFE][{action}] trade_id={trade.trade_id} symbol={trade.symbol}")

        orphan_orders = sorted(open_ids - known_ids)
        for order_id in orphan_orders:
            findings.append({"order_id": order_id, "issue": "ORPHAN_ORDER"})
            orphan = next((row for row in normalized if row["order_id"] == order_id), {})
            stop_recovery.append(
                {
                    "order_id": order_id,
                    "symbol": orphan.get("symbol"),
                    "classification": StopRecoveryClassification.STOP_ORPHAN.value,
                    "reason_code": "open_order_not_owned_by_lifecycle",
                }
            )
            print(f"[LIFECYCLE][RECONCILIATION][ORPHAN_ORDER] order_id={order_id}")
        return {
            "findings": findings,
            "stop_recovery": stop_recovery,
            "repaired": repaired,
            "orphan_orders": orphan_orders,
            "block_new_entries": block_new_entries,
        }

    def mark_exit_pending(self, trade_id: str, reason: str) -> None:
        trade = self._trades.get(str(trade_id))
        if trade is None:
            return
        if self._transition(trade, PositionLifecycleState.EXIT_PENDING, reason):
            print(f"[TRAIL][EXIT_TRIGGERED] trade_id={trade.trade_id} reason={reason}")

    def mark_exited(self, trade_id: str, reason: str = "fill_exit") -> None:
        trade = self._trades.get(str(trade_id))
        if trade is None:
            return
        if self._transition(trade, PositionLifecycleState.EXITED, reason):
            assert trade.exit_fill_price is not None, "exit_fill_price required before EXITED"
            assert trade.exit_fill_time is not None, "exit_fill_time required before EXITED"
            self._update_in_memory_state()

    def startup_safe_state(
        self,
        broker_positions: list[Any],
        broker_orders: list[Any],
        *,
        lifecycle_trades: list[Any] | None = None,
        allow_repair: bool = True,
    ) -> dict[str, Any]:
        print("[STARTUP][SAFE_STATE][BEGIN]")
        print(f"[STARTUP][SAFE_STATE][POSITIONS_FOUND] count={len(broker_positions)}")
        print(f"[STARTUP][SAFE_STATE][ORDERS_FOUND] count={len(broker_orders)}")
        print("[RECOVERY][START]")
        print(f"[RECOVERY][BROKER_POSITIONS] count={len(broker_positions)}")
        print(f"[RECOVERY][BROKER_ORDERS] count={len(broker_orders)}")

        normalized_orders = [self._order_fields(order) for order in broker_orders]
        lifecycle_by_symbol = {
            str(getattr(trade, "symbol", "") or "").upper(): trade
            for trade in (lifecycle_trades or [])
            if str(getattr(trade, "symbol", "") or "").strip()
        }
        retained_execution_history: dict[
            str,
            tuple[dict[str, dict[str, Any]], set[str]],
        ] = {}
        retained_execution_owners: dict[str, tuple[str, str, dict[str, Any] | None]] = {}
        for existing in self._trades.values():
            for execution_id, facts in existing.applied_exit_executions.items():
                prior = retained_execution_owners.get(execution_id)
                candidate = (existing.trade_id, "FACTS", dict(facts))
                if prior is not None and prior != candidate:
                    raise ValueError("duplicate retained exit execution identity")
                retained_execution_owners[execution_id] = candidate
            for execution_id in existing.retained_exit_execution_ids:
                prior = retained_execution_owners.get(execution_id)
                candidate = (existing.trade_id, "TOMBSTONE", None)
                if prior is not None and prior != candidate:
                    raise ValueError("duplicate retained exit execution identity")
                retained_execution_owners[execution_id] = candidate
        for lifecycle in lifecycle_by_symbol.values():
            lifecycle_trade_id = str(getattr(lifecycle, "lifecycle_trade_id", "") or "")
            if not lifecycle_trade_id:
                raise ValueError("invalid retained exit execution history")
            restored_facts = self._restore_exit_executions(
                lifecycle, trade_id=lifecycle_trade_id)
            restored_tombstones = self._restore_exit_execution_tombstones(
                lifecycle, known_execution_ids=set(restored_facts))
            existing_trade = self._trades.get(lifecycle_trade_id)
            if existing_trade is not None and (
                    restored_facts != existing_trade.applied_exit_executions
                    or restored_tombstones != existing_trade.retained_exit_execution_ids):
                # Never replace an already adopted replay fence with a
                # shortened, enlarged or otherwise changed retained history.
                raise ValueError("retained exit execution history changed")
            candidates = {
                execution_id: (lifecycle_trade_id, "FACTS", dict(facts))
                for execution_id, facts in restored_facts.items()
            }
            candidates.update({
                execution_id: (lifecycle_trade_id, "TOMBSTONE", None)
                for execution_id in restored_tombstones
            })
            for execution_id, candidate in candidates.items():
                prior = retained_execution_owners.get(execution_id)
                if prior is not None and prior != candidate:
                    raise ValueError("duplicate retained exit execution identity")
                retained_execution_owners[execution_id] = candidate
            retained_execution_history[lifecycle_trade_id] = (
                restored_facts,
                restored_tombstones,
            )
        recovered = 0
        recovery_pending = 0
        stop_adopted = 0
        target_reconstructed = 0
        for position in broker_positions:
            symbol = self._position_symbol(position)
            qty = self._position_quantity(position)
            if not symbol or qty <= 0:
                continue
            lifecycle = lifecycle_by_symbol.get(symbol)
            trade_id = str(getattr(lifecycle, "lifecycle_trade_id", "") or f"recovery:{symbol}")
            side = self._position_side(position)
            strategy_id = str(
                getattr(position, "strategy_name", None)
                or (getattr(lifecycle, "strategy_name", None) if lifecycle is not None else None)
                or "RECOVERY"
            )
            entry_price = self._position_entry_price(position)
            if entry_price <= 0.0 and lifecycle is not None:
                entry_price = float(getattr(lifecycle, "entry_avg_price", 0.0) or 0.0)

            stop_order = self._match_broker_order(
                normalized_orders=normalized_orders,
                symbol=symbol,
                trade_id=trade_id,
                order_types={"STP", "STOP", "STP LMT", "STPLMT"},
            )
            target_order = self._match_broker_order(
                normalized_orders=normalized_orders,
                symbol=symbol,
                trade_id=trade_id,
                order_types={"LMT", "LIMIT"},
            )

            stop = getattr(position, "stop_loss_price", None)
            if stop is None and lifecycle is not None:
                stop = getattr(lifecycle, "stop_price", None)
            if stop is None and stop_order is not None:
                stop = stop_order.get("stop_price")
            if stop is None:
                print(f"[RECOVERY][ORPHAN_POSITION] symbol={symbol} qty={qty}")
                print(
                    "[CRITICAL][UNPROTECTED_POSITION] "
                    f"stage=startup_recovery symbol={symbol} quantity={qty}"
                )
                recovery_pending += 1
                continue
            validate_stop_price(
                side=side,
                stop_price=float(stop),
                entry_price=entry_price or None,
            )
            stop_status = str(stop_order.get("status") or "RECOVERED") if stop_order else "REGISTERED"
            stop_order_id = str(stop_order.get("order_id") or "") if stop_order else None
            if stop_order_id:
                stop_adopted += 1

            target_meta: ProtectionOrderMeta | None = None
            target_price = getattr(position, "take_profit_price", None)
            if target_price is None and lifecycle is not None:
                target_price = getattr(lifecycle, "target_price", None)
            if target_price is None and target_order is not None:
                target_price = target_order.get("limit_price")
            target_quantity = 0
            if lifecycle is not None:
                target_quantity = int(getattr(lifecycle, "target_quantity", 0) or 0)
            if target_quantity <= 0 and target_order is not None:
                target_quantity = int(self._int_or_none(target_order.get("quantity")) or 0)
            if target_quantity <= 0 and target_price is not None:
                target_quantity = qty
            target_stage = "PARTIAL_1" if 0 < target_quantity < qty else "FULL"
            target_event: tuple[str, dict[str, Any]] | None = None

            if target_price is not None and target_quantity > 0:
                if target_order is not None and target_order.get("order_id"):
                    target_decision = self.take_profit_authority.restore_submitted_target(
                        trade_id=trade_id,
                        symbol=symbol,
                        side=side,
                        target_price=float(target_price),
                        target_quantity=min(int(target_quantity), qty),
                        live_position_quantity=qty,
                        source_strategy=strategy_id,
                        broker_order_id=str(target_order["order_id"]),
                        target_stage=target_stage,
                        rationale="startup recovery restored broker target order",
                    )
                else:
                    target_decision = self.take_profit_authority.create_fixed_price_target(
                        trade_id=trade_id,
                        symbol=symbol,
                        side=side,
                        target_price=float(target_price),
                        live_position_quantity=qty,
                        source_strategy=strategy_id,
                        target_stage=target_stage,
                        quantity=min(int(target_quantity), qty),
                        rationale="startup recovery restored stored target state",
                    )
                target_event = (target_decision.lifecycle_event, target_decision.to_audit_payload())
                if target_decision.accepted and target_decision.target_id:
                    target_reconstructed += 1
                    target_meta = ProtectionOrderMeta(
                        order_type="LIMIT",
                        side=str(target_order.get("side") or "SELL") if target_order else "SELL",
                        trigger_price=float(target_decision.target_price or target_price),
                        broker_order_id=str(target_order.get("order_id") or "") if target_order else None,
                        status=str(target_order.get("status") or target_decision.status) if target_order else target_decision.status,
                        lifecycle_trade_id=trade_id,
                        strategy_owner=strategy_id,
                        entry_order_id=trade_id,
                        entry_intent_id=trade_id,
                        quantity=int(target_decision.target_quantity),
                        target_id=target_decision.target_id,
                        target_type=target_decision.target_type,
                        target_stage=target_decision.target_stage,
                        source_strategy=target_decision.source_strategy,
                        rationale=target_decision.rationale,
                    )
                else:
                    recovery_pending += 1

            lifecycle_status = str(getattr(lifecycle, "status", "") or "").upper() if lifecycle is not None else ""
            trailing_recovered = lifecycle_status in {"TRAILING_ACTIVE", "TRAILING_ELIGIBLE"}
            recovered_high_water = (
                self._float_or_none(getattr(lifecycle, "last_mark_price", None)) if lifecycle is not None else None
            )
            if recovered_high_water is None:
                recovered_high_water = entry_price
            if lifecycle_status == "TRAILING_ACTIVE":
                recovered_state = PositionLifecycleState.TRAILING_ACTIVE
            elif lifecycle_status == "TRAILING_ELIGIBLE":
                recovered_state = PositionLifecycleState.TRAILING_ELIGIBLE
            elif target_meta is not None:
                recovered_state = PositionLifecycleState.TARGET_ACTIVE
            else:
                recovered_state = PositionLifecycleState.RECOVERED

            restored_exit_executions, restored_exit_tombstones = retained_execution_history.get(
                trade_id, ({}, set()))

            trade = ManagedTradeLifecycle(
                trade_id=trade_id,
                symbol=symbol,
                strategy_id=strategy_id,
                side=side,
                run_mode=self.run_mode,
                session_label="startup_recovery",
                intended_qty=qty,
                filled_qty=qty,
                avg_fill_price=entry_price,
                stop=ProtectionOrderMeta(
                    order_type="STOP",
                    side="SELL",
                    trigger_price=float(stop),
                    broker_order_id=stop_order_id,
                    status=stop_status,
                    lifecycle_trade_id=trade_id,
                    strategy_owner=strategy_id,
                    entry_order_id=trade_id,
                    entry_intent_id=trade_id,
                    pending_intent_id=f"startup-stop:{trade_id}",
                    quantity=qty,
                ),
                target=target_meta,
                state=recovered_state,
                trailing_active=trailing_recovered,
                last_recovery_status=StopRecoveryClassification.STOP_RECOVERED.value,
                high_water_mark=recovered_high_water,
                applied_exit_executions=restored_exit_executions,
                retained_exit_execution_ids=restored_exit_tombstones,
            )
            self._trades[trade_id] = trade
            if trailing_recovered:
                print(
                    "[TRAILING_STOP][RECOVER] "
                    f"trade_id={trade.trade_id} symbol={trade.symbol} state={trade.state.value} "
                    f"stop_order_id={trade.stop.broker_order_id if trade.stop else None} "
                    f"reference={float(trade.high_water_mark or 0.0):.4f}"
                )
            if target_event is not None:
                self._record_take_profit_event(trade, target_event[0], target_event[1])
            self._record_stop_event(
                trade,
                StopAuditEventType.STOP_RECOVERY_RESULT,
                stop_price=trade.stop.trigger_price if trade.stop else None,
                active_stop_order_id=trade.stop.broker_order_id if trade.stop else None,
                pending_stop_order_intent=trade.stop.pending_intent_id if trade.stop else None,
                status=trade.stop.status if trade.stop else None,
                reason="startup_recovery_position_with_stop",
                recovery_classification=StopRecoveryClassification.STOP_RECOVERED,
            )
            self._update_in_memory_state()
            recovered += 1
            print(f"[RECOVERY][MATCH] symbol={symbol} trade_id={trade_id}")

        if broker_orders:
            self.reconcile_orders(list(broker_orders), repair=False)

        startup_repaired = 0
        for trade in self._trades.values():
            if trade.stop is None:
                continue
            if not trade.stop.broker_order_id and allow_repair:
                if self._repair_missing_stop(trade, "startup_missing_stop"):
                    startup_repaired += 1

        print(
            "[RECOVERY][SUMMARY] "
            f"recovered={recovered} pending={recovery_pending} "
            f"stop_adopted={stop_adopted} target_reconstructed={target_reconstructed}"
        )
        decision = "READY" if self.run_mode in {"SIM", "READ_ONLY"} or recovery_pending == 0 else "QUARANTINE"
        print(f"[STARTUP][SAFE_STATE][DECISION] action={decision}")
        if decision == "READY":
            print("[STARTUP][SAFE_STATE][READY]")
        return {
            "recovered": recovered,
            "recovery_pending": recovery_pending,
            "decision": decision,
            "startup_repaired": startup_repaired,
            "stop_adopted": stop_adopted,
            "target_reconstructed": target_reconstructed,
        }

    def get_trade(self, trade_id: str) -> ManagedTradeLifecycle | None:
        return self._trades.get(str(trade_id))

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {trade_id: _p02_trade_payload(self, trade) for trade_id, trade in self._trades.items()}


_P02_POST_FILL_DATA = (ManagedTradeLifecycle, ProtectionOrderMeta)
_P02_POST_FILL_ENUMS = (PositionLifecycleState,)


def _p02_trade_payload(owner, trade):
    if owner._p02_local_authority is None:
        return trade.to_dict()
    copied = _p02_copy_or_taint(owner, trade, _P02_POST_FILL_DATA,
        _P02_POST_FILL_ENUMS, refuse=True)
    return copied.to_dict()


def _p02_protection_payload(owner, protection):
    if owner._p02_local_authority is None:
        return asdict(protection)
    copied = _p02_copy_or_taint(owner, protection, _P02_POST_FILL_DATA,
        _P02_POST_FILL_ENUMS, refuse=True)
    return asdict(copied)


def _p02_validate_post_fill_values(owner):
    # Inspect exact fields before asdict or any custom object can run a hook.
    try:
        _p02_copy_value((owner._trades, owner._pending_exit_requests,
            owner._active_trade_ids, owner._active_position_qty_by_symbol),
            _P02_POST_FILL_DATA, _P02_POST_FILL_ENUMS)
    except _P02UnsupportedValue:
        _p02_taint_owner(owner, "P02_LOCAL_UNSUPPORTED_POST_FILL_VALUE")
        return False
    return True


def _p02_post_fill_method(method, *, mutation=False, private=False):
    from functools import wraps
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        authority = getattr(self, "_p02_local_authority", None)
        if authority is None:
            self._p02_local_pristine = False
            return method(self, *args, **kwargs)
        parent = _p02_original_frame(self, sys._getframe(1).f_code)
        if not _p02_exact_methods(self, _P02_POST_FILL_METHODS):
            _p02_taint_owner(self, "P02_LOCAL_CUSTOM_POST_FILL_OWNER")
        input_data = _P02_POST_FILL_DATA
        if method.__name__ == "reconcile_orders":
            # The actual provider returns this exact frozen field container.
            # Its mutable metadata still needs the same strict recursive copy.
            from src.execution.execution_providers import OrderSnapshot
            input_data += (OrderSnapshot,)
        if mutation:
            with authority._p02_owner_mutation(self, method.__name__, parent_frame=parent):
                if parent is None:
                    if private:
                        _p02_taint_owner(self, "P02_LOCAL_DIRECT_POST_FILL_HELPER")
                    args, kwargs = _p02_copy_or_taint(self, (args, kwargs),
                        input_data, _P02_POST_FILL_ENUMS)
                    _p02_validate_post_fill_values(self)
                result = method(self, *args, **kwargs)
                return (_p02_copy_or_taint(self, result, _P02_POST_FILL_DATA,
                    _P02_POST_FILL_ENUMS, refuse=True) if parent is None else result)
        if parent is not None:
            return method(self, *args, **kwargs)
        state = authority._p02_local
        if not state["gate"].acquire(blocking=False):
            raise RuntimeError("P02_LOCAL_OWNER_BUSY")
        try:
            args, kwargs = _p02_copy_or_taint(self, (args, kwargs),
                input_data, _P02_POST_FILL_ENUMS)
            if not _p02_validate_post_fill_values(self):
                raise RuntimeError("P02_LOCAL_UNSUPPORTED_OWNER_VALUE")
            return _p02_copy_or_taint(self, method(self, *args, **kwargs),
                _P02_POST_FILL_DATA, _P02_POST_FILL_ENUMS, refuse=True)
        finally:
            state["gate"].release()
    return wrapped


for _p02_name in ("set_startup_recovery_complete", "activate_trade_management_after_fill",
        "update_selected_exposure", "record_exit_fill", "handle_broker_callback", "reconcile_orders",
        "evaluate_trade_management", "evaluate_trailing", "replace_stop", "cancel_stop",
        "execute_exit_intents", "mark_exit_pending", "mark_exited", "startup_safe_state",
        "_install_selected_unit_stops", "_update_in_memory_state", "_transition",
        "_record_take_profit_event", "_clear_unsubmitted_take_profit_target", "_compute_stop_target",
        "_tighten_stop_after_take_profit", "_create_exit_request", "_repair_missing_stop",
        "_repair_missing_target", "_escalate_failsafe", "_record_stop_event", "_record_trailing_decision"):
    setattr(PostFillLifecycleEngine, _p02_name,
        _p02_post_fill_method(getattr(PostFillLifecycleEngine, _p02_name),
            mutation=True, private=_p02_name.startswith("_")))
for _p02_name in ("get_trade", "snapshot", "selected_unit_leg", "assess_trade_stop_protection",
        "_get_open_trades_for_symbol"):
    setattr(PostFillLifecycleEngine, _p02_name,
        _p02_post_fill_method(getattr(PostFillLifecycleEngine, _p02_name)))
_P02_POST_FILL_METHODS = {name: method for name, method in PostFillLifecycleEngine.__dict__.items()
    if callable(method)}
