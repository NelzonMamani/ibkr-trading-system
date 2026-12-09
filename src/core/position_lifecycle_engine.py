from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Iterable
from uuid import uuid4

from src.config.runtime_config import RunMode
from src.core.stop_loss_authority import StopProtectionEvidence, assess_stop_protection
from src.storage.storage_engine import StorageEngine


class PositionState(str, Enum):
    FLAT = "FLAT"
    PENDING_ENTRY = "PENDING_ENTRY"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    OPEN = "OPEN"
    SCALING_IN = "SCALING_IN"
    SCALING_OUT = "SCALING_OUT"
    REDUCING = "REDUCING"
    EXIT_PENDING = "EXIT_PENDING"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"
    REJECTED = "REJECTED"
    RECOVERING = "RECOVERING"


class LifecycleIntent(str, Enum):
    OPEN = "OPEN"
    ADD = "ADD"
    SCALE_OUT = "SCALE_OUT"
    ADD_TO_WINNER = "ADD_TO_WINNER"
    PARTIAL_PROFIT = "PARTIAL_PROFIT"
    TRAILING_STOP_UPDATE = "TRAILING_STOP_UPDATE"
    FULL_EXIT = "FULL_EXIT"
    STOP_EXIT = "STOP_EXIT"
    TIME_EXIT = "TIME_EXIT"
    RISK_EXIT = "RISK_EXIT"
    SYSTEM_EXIT = "SYSTEM_EXIT"


ALLOWED_TRANSITIONS = {
    (PositionState.FLAT, PositionState.PENDING_ENTRY),
    (PositionState.FLAT, PositionState.REJECTED),
    (PositionState.FLAT, PositionState.OPEN),
    (PositionState.PENDING_ENTRY, PositionState.PARTIALLY_FILLED),
    (PositionState.PENDING_ENTRY, PositionState.OPEN),
    (PositionState.PENDING_ENTRY, PositionState.REJECTED),
    (PositionState.PARTIALLY_FILLED, PositionState.OPEN),
    (PositionState.PARTIALLY_FILLED, PositionState.EXIT_PENDING),
    (PositionState.OPEN, PositionState.SCALING_IN),
    (PositionState.OPEN, PositionState.SCALING_OUT),
    (PositionState.OPEN, PositionState.REDUCING),
    (PositionState.OPEN, PositionState.EXIT_PENDING),
    (PositionState.SCALING_IN, PositionState.OPEN),
    (PositionState.SCALING_OUT, PositionState.OPEN),
    (PositionState.REDUCING, PositionState.OPEN),
    (PositionState.OPEN, PositionState.OPEN),
    (PositionState.OPEN, PositionState.CLOSING),
    (PositionState.CLOSING, PositionState.EXIT_PENDING),
    (PositionState.CLOSING, PositionState.CLOSED),
    (PositionState.EXIT_PENDING, PositionState.CLOSED),
    (PositionState.EXIT_PENDING, PositionState.OPEN),
    (PositionState.RECOVERING, PositionState.OPEN),
    (PositionState.RECOVERING, PositionState.EXIT_PENDING),
    (PositionState.RECOVERING, PositionState.CLOSED),
}


class LifecycleTransitionError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def normalize_state(value: PositionState | str) -> PositionState:
    if isinstance(value, PositionState):
        return value
    if isinstance(value, Enum):
        raw = str(value.value).upper()
    else:
        raw = str(value).upper()
    aliases = {
        "ENTRY_SUBMITTED": PositionState.PENDING_ENTRY,
        "PARTIAL_POSITION_OPEN": PositionState.PARTIALLY_FILLED,
        "POSITION_OPEN": PositionState.OPEN,
        "POSITION_REDUCING": PositionState.SCALING_OUT,
        "POSITION_CLOSED": PositionState.CLOSED,
        "REDUCING": PositionState.SCALING_OUT,
        "CLOSING": PositionState.EXIT_PENDING,
        "EXITED": PositionState.CLOSED,
        "RECOVERY_PENDING": PositionState.RECOVERING,
        "RECOVERED": PositionState.OPEN,
    }
    if raw in aliases:
        return aliases[raw]
    return PositionState(raw)


def is_transition_allowed(from_state: PositionState, to_state: PositionState) -> bool:
    return (from_state, to_state) in ALLOWED_TRANSITIONS


@dataclass
class PositionLifecycle:
    symbol: str
    trader_type: str
    strategy_owner: str | None = None
    entry_source: str | None = None
    entry_intent_id: str | None = None
    entry_order_id: str | None = None
    entry_requested_quantity: int = 0
    quantity: int = 0
    state: PositionState = PositionState.FLAT
    stop_loss_price: float | None = None
    active_stop_order_id: str | None = None
    pending_stop_order_intent: str | None = None
    emergency_stop_exception: str | None = None
    trailing_stop_price: float | None = None
    partial_profit_taken: bool = False
    state_history: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.strategy_owner is None:
            self.strategy_owner = self.trader_type

    @property
    def current_size(self) -> int:
        return int(self.quantity or 0)

    @property
    def remaining_size(self) -> int:
        return max(int(self.entry_requested_quantity or 0) - int(self.quantity or 0), 0)

    def stop_protection_evidence(self) -> StopProtectionEvidence:
        return StopProtectionEvidence(
            symbol=self.symbol,
            state=self.state.value,
            active_stop_order_id=self.active_stop_order_id,
            pending_stop_order_intent=self.pending_stop_order_intent,
            emergency_stop_exception=self.emergency_stop_exception,
        )

    def stop_protection_assessment(self) -> dict:
        return assess_stop_protection(self.stop_protection_evidence())


@dataclass
class LifecycleTransition:
    transition_id: str
    symbol: str
    trader_type: str
    from_state: PositionState
    to_state: PositionState
    intent: LifecycleIntent
    reason_code: str
    reason: str
    mode: str
    requested_quantity: int
    filled_quantity: int
    quantity_before: int
    quantity_after: int
    fill_status: str
    execution_blocked: bool
    fill_latency_ms: int | None
    transition_seq: int
    timestamp: datetime

    def to_storage_record(self, run_id: str) -> dict:
        return {
            "transition_id": self.transition_id,
            "run_id": run_id,
            "symbol": self.symbol,
            "trader_type": self.trader_type,
            "strategy_owner": getattr(self, "strategy_owner", None),
            "entry_source": getattr(self, "entry_source", None),
            "entry_intent_id": getattr(self, "entry_intent_id", None),
            "entry_order_id": getattr(self, "entry_order_id", None),
            "stop_loss_price": getattr(self, "stop_loss_price", None),
            "active_stop_order_id": getattr(self, "active_stop_order_id", None),
            "pending_stop_order_intent": getattr(self, "pending_stop_order_intent", None),
            "emergency_stop_exception": getattr(self, "emergency_stop_exception", None),
            "trailing_stop_price": getattr(self, "trailing_stop_price", None),
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "intent": self.intent.value,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "mode": self.mode,
            "requested_quantity": self.requested_quantity,
            "filled_quantity": self.filled_quantity,
            "remaining_quantity": max(int(self.requested_quantity or 0) - int(self.filled_quantity or 0), 0),
            "quantity_before": self.quantity_before,
            "quantity_after": self.quantity_after,
            "fill_status": self.fill_status,
            "execution_blocked": int(self.execution_blocked),
            "fill_latency_ms": self.fill_latency_ms,
            "transition_seq": self.transition_seq,
            "timestamp": self.timestamp.isoformat(),
            "created_at": self.timestamp.isoformat(),
        }


@dataclass
class LifecycleResult:
    accepted: bool
    transitions: list[LifecycleTransition]
    rejection_reason_code: str | None = None
    rejection_reason: str | None = None


class PositionLifecycleEngine:
    def __init__(
        self,
        *,
        event_collector=None,
        storage_engine: StorageEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.event_collector = event_collector
        self.storage_engine = storage_engine
        self._seq = 0
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _emit_event(self, event_type: str, payload: dict) -> None:
        if not self.event_collector:
            return
        self.event_collector.emit(
            event_type=event_type,
            source="PositionLifecycleEngine",
            payload=payload,
        )

    def _persist_transitions(self, transitions: Iterable[LifecycleTransition]) -> None:
        if not self.storage_engine:
            return
        for transition in transitions:
            self.storage_engine.store_lifecycle_transition(
                transition.to_storage_record(self.storage_engine.run_id)
            )

    def _reject(
        self,
        *,
        position: PositionLifecycle,
        intent: LifecycleIntent,
        run_mode: RunMode,
        reason_code: str,
        reason: str,
    ) -> LifecycleResult:
        payload = {
            "symbol": position.symbol,
            "trader_type": position.trader_type,
            "strategy_owner": position.strategy_owner,
            "from_state": position.state.value,
            "intent": intent.value,
            "reason_code": reason_code,
            "reason": reason,
            "mode": run_mode.value,
        }
        self._emit_event("LIFECYCLE_TRANSITION_REJECTED", payload)
        return LifecycleResult(
            accepted=False,
            transitions=[],
            rejection_reason_code=reason_code,
            rejection_reason=reason,
        )

    @staticmethod
    def _entry_state_for_fill(filled_quantity: int, requested_quantity: int, fill_status: str) -> PositionState:
        if filled_quantity <= 0:
            return PositionState.PENDING_ENTRY
        if filled_quantity < requested_quantity or str(fill_status).upper() == "PARTIAL":
            return PositionState.PARTIALLY_FILLED
        return PositionState.OPEN

    def expire_simulated_entry(self, position: PositionLifecycle, *, run_mode: RunMode,
                               expires_at: datetime) -> LifecycleResult:
        """Settle a SIM entry deadline only while the owned entry remains unfilled."""
        if (run_mode != RunMode.SIM or position.state != PositionState.PENDING_ENTRY
                or position.quantity != 0 or position.entry_requested_quantity <= 0):
            return self._reject(position=position, intent=LifecycleIntent.OPEN, run_mode=run_mode,
                                reason_code="SIM_ENTRY_EXPIRY_REQUIRES_UNFILLED_PENDING_ENTRY",
                                reason="Only an unfilled pending SIM entry can expire.")
        observed_at = self._now()
        if (not isinstance(expires_at, datetime) or expires_at.utcoffset() is None
                or observed_at.utcoffset() is None or observed_at < expires_at):
            return self._reject(position=position, intent=LifecycleIntent.OPEN, run_mode=run_mode,
                                reason_code="SIM_ENTRY_EXPIRY_NOT_DUE",
                                reason="The replay clock has not reached the entry deadline.")
        transition = self._apply_transition(
            position=position, to_state=PositionState.REJECTED, intent=LifecycleIntent.OPEN, run_mode=run_mode,
            requested_quantity=position.entry_requested_quantity, filled_quantity=0, fill_status="EXPIRED",
            execution_blocked=True, fill_latency_ms=None, reason_code="SIM_ENTRY_EXPIRED_UNFILLED",
            reason="The simulated entry expired with zero filled quantity.",
        )
        self._persist_transitions([transition])
        return LifecycleResult(accepted=True, transitions=[transition])

    def apply_pending_simulated_fill(
        self, position: PositionLifecycle, *, run_mode: RunMode, entry_intent_id: str,
        filled_quantity: int, expires_at: datetime,
    ) -> LifecycleResult:
        """Record the first fill for the exact still-open simulated entry."""
        observed_at = self._now()
        if (run_mode != RunMode.SIM or position.state != PositionState.PENDING_ENTRY
                or position.quantity != 0 or not entry_intent_id or position.entry_intent_id != entry_intent_id
                or type(filled_quantity) is not int or not 0 < filled_quantity <= position.entry_requested_quantity
                or not isinstance(expires_at, datetime) or expires_at.utcoffset() is None
                or observed_at.utcoffset() is None or observed_at >= expires_at):
            return self._reject(position=position, intent=LifecycleIntent.OPEN, run_mode=run_mode,
                                reason_code="SIM_PENDING_FILL_REFUSED", reason="The simulated fill is not owned and due.")
        requested = position.entry_requested_quantity
        status = "FULL" if filled_quantity == requested else "PARTIAL"
        position.quantity = filled_quantity
        transition = self._apply_transition(
            position=position, to_state=self._entry_state_for_fill(filled_quantity, requested, status),
            intent=LifecycleIntent.OPEN, run_mode=run_mode, requested_quantity=requested,
            filled_quantity=filled_quantity, fill_status=status, execution_blocked=False,
            fill_latency_ms=None, reason_code="SIM_PENDING_ENTRY_FILLED",
            reason="The pending simulated entry received its first owned fill.",
        )
        self._persist_transitions([transition])
        return LifecycleResult(accepted=True, transitions=[transition])

    def expire_simulated_entry_remainder(
        self, position: PositionLifecycle, *, run_mode: RunMode, entry_intent_id: str,
        expires_at: datetime,
    ) -> LifecycleResult:
        """Retire the unfilled portion of an owned partial SIM entry."""
        observed_at = self._now()
        if (run_mode != RunMode.SIM or position.state != PositionState.PARTIALLY_FILLED
                or not entry_intent_id or position.entry_intent_id != entry_intent_id
                or not 0 < position.quantity < position.entry_requested_quantity
                or not isinstance(expires_at, datetime) or expires_at.utcoffset() is None
                or observed_at.utcoffset() is None or observed_at < expires_at):
            return self._reject(position=position, intent=LifecycleIntent.OPEN, run_mode=run_mode,
                                reason_code="SIM_ENTRY_REMAINDER_NOT_DUE",
                                reason="Expiring an entry remainder requires the exact owned partial fill and deadline.")
        transition = self._apply_transition(
            position=position, to_state=PositionState.OPEN, intent=LifecycleIntent.OPEN, run_mode=run_mode,
            requested_quantity=position.remaining_size, filled_quantity=0, fill_status="EXPIRED",
            execution_blocked=True, fill_latency_ms=None, reason_code="SIM_ENTRY_REMAINDER_EXPIRED",
            reason="The unfilled portion expired while the owned position remained open.",
        )
        self._persist_transitions([transition])
        return LifecycleResult(accepted=True, transitions=[transition])

    def _simulate_fill(self, requested_quantity: int, run_mode: RunMode) -> tuple[int, str, int | None]:
        if requested_quantity <= 0:
            return 0, "NONE", None
        if run_mode == RunMode.SIM:
            filled = requested_quantity if requested_quantity <= 1 else max(1, requested_quantity // 2)
            status = "FULL" if filled == requested_quantity else "PARTIAL"
            return filled, status, None
        if run_mode == RunMode.PAPER:
            return requested_quantity, "FULL", 750
        if run_mode == RunMode.READ_ONLY:
            return 0, "BLOCKED", None
        return 0, "PENDING", None

    def _apply_transition(
        self,
        *,
        position: PositionLifecycle,
        to_state: PositionState,
        intent: LifecycleIntent,
        run_mode: RunMode,
        requested_quantity: int,
        filled_quantity: int,
        fill_status: str,
        execution_blocked: bool,
        fill_latency_ms: int | None,
        reason_code: str,
        reason: str,
    ) -> LifecycleTransition:
        from_state = position.state
        if from_state == PositionState.CLOSED:
            raise LifecycleTransitionError("STATE_IMMUTABLE", "Closed positions are immutable.")
        if not is_transition_allowed(from_state, to_state):
            raise LifecycleTransitionError(
                "INVALID_TRANSITION",
                f"Invalid transition {from_state.value} -> {to_state.value}",
            )
        quantity_before = position.quantity
        position.state = to_state
        transition = LifecycleTransition(
            transition_id=str(uuid4()),
            symbol=position.symbol,
            trader_type=position.trader_type,
            from_state=from_state,
            to_state=to_state,
            intent=intent,
            reason_code=reason_code,
            reason=reason,
            mode=run_mode.value,
            requested_quantity=requested_quantity,
            filled_quantity=filled_quantity,
            quantity_before=quantity_before,
            quantity_after=position.quantity,
            fill_status=fill_status,
            execution_blocked=execution_blocked,
            fill_latency_ms=fill_latency_ms,
            transition_seq=self._next_seq(),
            timestamp=self._now(),
        )
        transition.strategy_owner = position.strategy_owner
        transition.entry_source = position.entry_source
        transition.entry_intent_id = position.entry_intent_id
        transition.entry_order_id = position.entry_order_id
        transition.stop_loss_price = position.stop_loss_price
        transition.active_stop_order_id = position.active_stop_order_id
        transition.pending_stop_order_intent = position.pending_stop_order_intent
        transition.emergency_stop_exception = position.emergency_stop_exception
        transition.trailing_stop_price = position.trailing_stop_price
        position.state_history.append(
            {
                "from": from_state.value,
                "to": to_state.value,
                "tick": None,
                "reason": reason,
                "reason_code": reason_code,
            }
        )
        self._emit_event(
            "LIFECYCLE_TRANSITION",
            {
                "symbol": position.symbol,
                "trader_type": position.trader_type,
                "strategy_owner": position.strategy_owner,
                "entry_source": position.entry_source,
                "entry_intent_id": position.entry_intent_id,
                "entry_order_id": position.entry_order_id,
                "stop_loss_price": position.stop_loss_price,
                "active_stop_order_id": position.active_stop_order_id,
                "pending_stop_order_intent": position.pending_stop_order_intent,
                "emergency_stop_exception": position.emergency_stop_exception,
                "trailing_stop_price": position.trailing_stop_price,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "intent": intent.value,
                "reason_code": reason_code,
                "reason": reason,
                "mode": run_mode.value,
                "requested_quantity": requested_quantity,
                "filled_quantity": filled_quantity,
                "remaining_quantity": max(int(requested_quantity or 0) - int(filled_quantity or 0), 0),
                "quantity_before": quantity_before,
                "quantity_after": position.quantity,
                "fill_status": fill_status,
                "execution_blocked": execution_blocked,
                "fill_latency_ms": fill_latency_ms,
                "transition_seq": transition.transition_seq,
            },
        )
        return transition

    def apply_intent(
        self,
        position: PositionLifecycle,
        intent: LifecycleIntent,
        *,
        requested_quantity: int,
        run_mode: RunMode,
        reason: str,
        risk_approved: bool | None = None,
        filled_quantity_override: int | None = None,
        fill_status_override: str | None = None,
        fill_latency_ms_override: int | None = None,
        strategy_owner: str | None = None,
        entry_source: str | None = None,
        entry_intent_id: str | None = None,
        entry_order_id: str | None = None,
        stop_loss_price: float | None = None,
        active_stop_order_id: str | None = None,
        pending_stop_order_intent: str | None = None,
        emergency_stop_exception: str | None = None,
    ) -> LifecycleResult:
        if strategy_owner:
            placeholder_owners = {None, "", "UNKNOWN", "SYSTEM", position.trader_type}
            if position.strategy_owner not in placeholder_owners and position.strategy_owner != strategy_owner:
                return self._reject(
                    position=position,
                    intent=intent,
                    run_mode=run_mode,
                    reason_code="OWNERSHIP_CONFLICT",
                    reason=(
                        "Position ownership conflict: "
                        f"existing={position.strategy_owner} requested={strategy_owner}"
                    ),
                )
            position.strategy_owner = strategy_owner
        if intent == LifecycleIntent.OPEN:
            position.entry_source = entry_source or position.entry_source or "UNKNOWN"
            position.entry_intent_id = entry_intent_id or position.entry_intent_id
            position.entry_order_id = entry_order_id or position.entry_order_id
            if stop_loss_price is not None:
                position.stop_loss_price = float(stop_loss_price)
            position.active_stop_order_id = active_stop_order_id or position.active_stop_order_id
            position.pending_stop_order_intent = (
                pending_stop_order_intent or position.pending_stop_order_intent
            )
            position.emergency_stop_exception = (
                emergency_stop_exception or position.emergency_stop_exception
            )
            position.entry_requested_quantity = max(
                int(position.entry_requested_quantity or 0),
                int(requested_quantity or 0),
            )
        self._emit_event(
            "LIFECYCLE_INTENT",
            {
                "symbol": position.symbol,
                "trader_type": position.trader_type,
                "strategy_owner": position.strategy_owner,
                "entry_source": position.entry_source,
                "entry_intent_id": position.entry_intent_id,
                "entry_order_id": position.entry_order_id,
                "stop_loss_price": position.stop_loss_price,
                "active_stop_order_id": position.active_stop_order_id,
                "pending_stop_order_intent": position.pending_stop_order_intent,
                "emergency_stop_exception": position.emergency_stop_exception,
                "intent": intent.value,
                "requested_quantity": requested_quantity,
                "mode": run_mode.value,
                "reason": reason,
            },
        )
        if requested_quantity <= 0:
            return self._reject(
                position=position,
                intent=intent,
                run_mode=run_mode,
                reason_code="INVALID_QUANTITY",
                reason="Requested quantity must be positive.",
            )
        if run_mode == RunMode.LIVE and not risk_approved:
            return self._reject(
                position=position,
                intent=intent,
                run_mode=run_mode,
                reason_code="RISK_APPROVAL_REQUIRED",
                reason="LIVE intent requires explicit risk approval.",
            )
        execution_blocked = run_mode == RunMode.READ_ONLY
        if filled_quantity_override is None:
            filled_quantity, fill_status, fill_latency_ms = self._simulate_fill(
                requested_quantity, run_mode
            )
        else:
            filled_quantity = filled_quantity_override
            fill_status = fill_status_override or "FULL"
            fill_latency_ms = fill_latency_ms_override
        transitions: list[LifecycleTransition] = []

        try:
            if intent == LifecycleIntent.OPEN:
                if position.state != PositionState.FLAT:
                    raise LifecycleTransitionError(
                        "INVALID_STATE",
                        "OPEN intent requires FLAT state.",
                    )
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.PENDING_ENTRY,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=0,
                        fill_status="PENDING" if not execution_blocked else "BLOCKED",
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="ENTRY_ORDER_SUBMITTED" if not execution_blocked else "ENTRY_BLOCKED",
                        reason=reason,
                    )
                )
                if execution_blocked:
                    transitions.append(
                        self._apply_transition(
                            position=position,
                            to_state=PositionState.REJECTED,
                            intent=intent,
                            run_mode=run_mode,
                            requested_quantity=requested_quantity,
                            filled_quantity=0,
                            fill_status="BLOCKED",
                            execution_blocked=True,
                            fill_latency_ms=fill_latency_ms,
                            reason_code="ENTRY_REJECTED",
                            reason="Read-only mode blocks entry mutation.",
                        )
                    )
                    self._persist_transitions(transitions)
                    return LifecycleResult(accepted=True, transitions=transitions)
                if filled_quantity <= 0:
                    self._persist_transitions(transitions)
                    return LifecycleResult(accepted=True, transitions=transitions)
                position.quantity += filled_quantity
                if (
                    run_mode in {RunMode.PAPER, RunMode.LIVE}
                    and not position.active_stop_order_id
                    and not position.pending_stop_order_intent
                    and not position.emergency_stop_exception
                ):
                    position.pending_stop_order_intent = (
                        f"pending_stop:{position.entry_order_id or position.entry_intent_id or position.symbol}"
                    )
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=self._entry_state_for_fill(filled_quantity, requested_quantity, fill_status),
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=filled_quantity,
                        fill_status=fill_status,
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="OPEN_INTENT_ACCEPTED",
                        reason=reason,
                    )
                )
            elif intent in {LifecycleIntent.ADD, LifecycleIntent.ADD_TO_WINNER}:
                if position.state not in {PositionState.OPEN, PositionState.PARTIALLY_FILLED}:
                    raise LifecycleTransitionError(
                        "INVALID_STATE",
                        "ADD intent requires OPEN or PARTIALLY_FILLED state.",
                    )
                position.quantity += filled_quantity
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.SCALING_IN,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=filled_quantity,
                        fill_status=fill_status,
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="ADD_TO_WINNER_ACCEPTED" if intent == LifecycleIntent.ADD_TO_WINNER else "ADD_INTENT_ACCEPTED",
                        reason=reason,
                    )
                )
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.OPEN,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=filled_quantity,
                        fill_status=fill_status,
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="SCALING_IN_COMPLETE",
                        reason="Scaling in completed.",
                    )
                )
            elif intent in {LifecycleIntent.SCALE_OUT, LifecycleIntent.PARTIAL_PROFIT}:
                if position.state not in {PositionState.OPEN, PositionState.PARTIALLY_FILLED}:
                    raise LifecycleTransitionError(
                        "INVALID_STATE",
                        "SCALE_OUT intent requires OPEN or PARTIALLY_FILLED state.",
                    )
                if requested_quantity >= position.quantity:
                    raise LifecycleTransitionError(
                        "SCALE_OUT_EXCEEDS_POSITION",
                        "Scale-out quantity must be less than current position.",
                    )
                position.quantity = max(position.quantity - filled_quantity, 0)
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.SCALING_OUT,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=filled_quantity,
                        fill_status=fill_status,
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="PARTIAL_PROFIT_ACCEPTED" if intent == LifecycleIntent.PARTIAL_PROFIT else "SCALE_OUT_ACCEPTED",
                        reason=reason,
                    )
                )
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.OPEN if position.quantity > 0 else PositionState.CLOSED,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=filled_quantity,
                        fill_status=fill_status,
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="REDUCING_COMPLETE",
                        reason="Scale-out completed.",
                    )
                )
            elif intent == LifecycleIntent.TRAILING_STOP_UPDATE:
                if position.state not in {PositionState.OPEN, PositionState.PARTIALLY_FILLED}:
                    raise LifecycleTransitionError(
                        "INVALID_STATE",
                        "TRAILING_STOP_UPDATE requires OPEN state.",
                    )
                position.trailing_stop_price = float(reason.split("=")[-1]) if "=" in reason else position.trailing_stop_price
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.OPEN,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=0,
                        fill_status="NONE",
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="TRAILING_STOP_UPDATED",
                        reason=reason,
                    )
                )
            else:
                if position.state not in {PositionState.OPEN, PositionState.PARTIALLY_FILLED}:
                    raise LifecycleTransitionError(
                        "INVALID_STATE",
                        "Exit intent requires OPEN state.",
                    )
                if filled_quantity_override is None:
                    filled_quantity = (
                        position.quantity if run_mode in {RunMode.SIM, RunMode.PAPER} else filled_quantity
                    )
                    if run_mode in {RunMode.SIM, RunMode.PAPER}:
                        fill_status = "FULL"
                position.quantity = max(position.quantity - filled_quantity, 0)
                transitions.append(
                    self._apply_transition(
                        position=position,
                        to_state=PositionState.EXIT_PENDING,
                        intent=intent,
                        run_mode=run_mode,
                        requested_quantity=requested_quantity,
                        filled_quantity=filled_quantity,
                        fill_status=fill_status,
                        execution_blocked=execution_blocked,
                        fill_latency_ms=fill_latency_ms,
                        reason_code="EXIT_INTENT_ACCEPTED",
                        reason=reason,
                    )
                )
                if position.quantity == 0:
                    transitions.append(
                        self._apply_transition(
                            position=position,
                            to_state=PositionState.CLOSED,
                            intent=intent,
                            run_mode=run_mode,
                            requested_quantity=requested_quantity,
                            filled_quantity=filled_quantity,
                            fill_status=fill_status,
                            execution_blocked=execution_blocked,
                            fill_latency_ms=fill_latency_ms,
                            reason_code="POSITION_CLOSED",
                            reason="Exit completed.",
                        )
                    )
        except LifecycleTransitionError as exc:
            return self._reject(
                position=position,
                intent=intent,
                run_mode=run_mode,
                reason_code=exc.reason_code,
                reason=str(exc),
            )

        self._persist_transitions(transitions)
        return LifecycleResult(accepted=True, transitions=transitions)

    @staticmethod
    def replay_transitions(transitions: Iterable[dict]) -> dict[tuple[str, str], PositionLifecycle]:
        ordered = sorted(transitions, key=lambda item: item.get("transition_seq", 0))
        positions: dict[tuple[str, str], PositionLifecycle] = {}
        for transition in ordered:
            key = (transition.get("symbol"), transition.get("trader_type"))
            position = positions.get(key)
            if position is None:
                position = PositionLifecycle(
                    symbol=transition.get("symbol"),
                    trader_type=transition.get("trader_type"),
                    strategy_owner=transition.get("strategy_owner") or transition.get("trader_type"),
                    entry_source=transition.get("entry_source"),
                    entry_intent_id=transition.get("entry_intent_id"),
                    entry_order_id=transition.get("entry_order_id"),
                    stop_loss_price=(
                        float(transition.get("stop_loss_price"))
                        if transition.get("stop_loss_price") is not None
                        else None
                    ),
                    active_stop_order_id=transition.get("active_stop_order_id"),
                    pending_stop_order_intent=transition.get("pending_stop_order_intent"),
                    emergency_stop_exception=transition.get("emergency_stop_exception"),
                    trailing_stop_price=(
                        float(transition.get("trailing_stop_price"))
                        if transition.get("trailing_stop_price") is not None
                        else None
                    ),
                    entry_requested_quantity=int(transition.get("requested_quantity", 0) or 0),
                )
                positions[key] = position
            position.state = normalize_state(transition.get("to_state"))
            position.quantity = int(transition.get("quantity_after", 0))
            position.entry_requested_quantity = max(
                int(position.entry_requested_quantity or 0),
                int(transition.get("requested_quantity", 0) or 0),
            )
            position.strategy_owner = transition.get("strategy_owner") or position.strategy_owner
            position.entry_source = transition.get("entry_source") or position.entry_source
            position.entry_intent_id = transition.get("entry_intent_id") or position.entry_intent_id
            position.entry_order_id = transition.get("entry_order_id") or position.entry_order_id
            if transition.get("stop_loss_price") is not None:
                position.stop_loss_price = float(transition.get("stop_loss_price"))
            position.active_stop_order_id = transition.get("active_stop_order_id") or position.active_stop_order_id
            position.pending_stop_order_intent = (
                transition.get("pending_stop_order_intent") or position.pending_stop_order_intent
            )
            position.emergency_stop_exception = (
                transition.get("emergency_stop_exception") or position.emergency_stop_exception
            )
            if transition.get("trailing_stop_price") is not None:
                position.trailing_stop_price = float(transition.get("trailing_stop_price"))
            position.state_history.append(
                {
                    "from": transition.get("from_state"),
                    "to": transition.get("to_state"),
                    "reason": transition.get("reason"),
                    "reason_code": transition.get("reason_code"),
                    "transition_seq": transition.get("transition_seq"),
                }
            )
        return positions
