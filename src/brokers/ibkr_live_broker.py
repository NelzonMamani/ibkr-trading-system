from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4
from typing import Optional

try:
    from ibapi.contract import Contract
    from ibapi.order import Order
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency
    Contract = None  # type: ignore
    Order = None  # type: ignore

from src.adapters.brokers.ibkr.ibkr_order_submitter import (
    IbkrOrderSubmitter,
    OrderSubmissionSettings,
)
from src.adapters.brokers.ibkr.ibkr_order_translator import IbkrOrderTranslator
from src.adapters.brokers.ibkr.submission_guard import SubmissionGuard
from src.brokers.base_broker import BaseBroker, BrokerOrderRequest
from src.adapters.brokers.ibkr.ibkr_connection_manager import (
    IbkrConnectionManager,
    get_shared_ibkr_connection_manager,
)
from src.config.runtime_config import (
    RunMode,
    get_ibkr_ack_timeout_seconds,
    get_ibkr_api_write_allowed,
    get_ibkr_default_currency,
    get_ibkr_default_exchange,
    get_ibkr_guard_persist_path,
    get_ibkr_kill_switch,
    get_ibkr_live_port,
    get_ibkr_max_orders_per_run,
    get_ibkr_order_submission_enabled,
    get_ibkr_order_translation_enabled,
    get_ibkr_paper_host,
    get_ibkr_paper_only_enforced,
    get_ibkr_paper_port,
    get_ibkr_readonly_enabled,
    get_risk_profile_name,
    is_execution_enabled,
)
from src.config.risk_profiles import RISK_PROFILES
from src.core.active_trade_registry import ActiveTrade, ActiveTradeRegistry
from src.core.position_lifecycle_engine import (
    LifecycleIntent,
    PositionLifecycle,
    PositionLifecycleEngine,
    PositionState,
)
from src.core.event_collector import EventCollector
from src.domain.models.internal_order import InternalOrder
from src.execution.exit_plan import compute_stop_price, compute_take_profit_price
from src.models.execution_result import ExecutionResult

VALID_IBKR_STATUSES = {
    "Submitted",
    "PreSubmitted",
    "Filled",
    "PendingSubmit",
    "PendingCancel",
}


@dataclass
class IbkrLiveBroker(BaseBroker):
    """
    Live execution broker for Phase 16.
    """

    event_collector: EventCollector
    trade_registry: ActiveTradeRegistry
    run_mode: RunMode = RunMode.LIVE
    connection_manager: Optional[IbkrConnectionManager] = field(default=None)
    translator: Optional[IbkrOrderTranslator] = field(default=None)
    submitter: Optional[IbkrOrderSubmitter] = field(default=None)

    def __post_init__(self) -> None:
        if self.run_mode == RunMode.LIVE and not is_execution_enabled(self.run_mode):
            raise RuntimeError("EXECUTION_ENABLED must be True for broker execution.")
        if get_ibkr_readonly_enabled() and self.run_mode == RunMode.LIVE:
            raise RuntimeError("IBKR_READONLY_ENABLED must be False for LIVE execution.")
        if not get_ibkr_order_translation_enabled():
            raise RuntimeError("IBKR order translation disabled; cannot submit live orders.")
        if not get_ibkr_order_submission_enabled(default=False):
            raise RuntimeError("IBKR order submission disabled; enable IBKR_ORDER_SUBMISSION_ENABLED.")

        if self.connection_manager is None:
            self.connection_manager = get_shared_ibkr_connection_manager(readonly_enabled=False)
        if self.translator is None:
            self.translator = IbkrOrderTranslator(
                order_translation_enabled=True,
                default_exchange=get_ibkr_default_exchange(),
                default_currency=get_ibkr_default_currency(),
            )
        paper_only_enforced = get_ibkr_paper_only_enforced()
        if self.run_mode == RunMode.LIVE:
            paper_only_enforced = False
            print("[EXECUTION][MODE] LIVE execution unlocked")

        kill_switch_enabled = get_ibkr_kill_switch() if self.run_mode == RunMode.LIVE else False
        if self.run_mode == RunMode.PAPER and get_ibkr_kill_switch():
            print("[EXECUTION][PAPER] Ignoring IBKR_KILL_SWITCH for paper submission path")

        settings = OrderSubmissionSettings(
            run_mode=self.run_mode,
            order_submission_enabled=get_ibkr_order_submission_enabled(default=False),
            kill_switch=kill_switch_enabled,
            max_orders_per_run=get_ibkr_max_orders_per_run(),
            paper_only_enforced=paper_only_enforced,
            paper_host=get_ibkr_paper_host(),
            paper_port=get_ibkr_paper_port(),
            live_port=get_ibkr_live_port(),
            submit_only_symbol=None,
            ack_timeout_seconds=get_ibkr_ack_timeout_seconds(),
            client_id=self.connection_manager.config.base_client_id,
            submit_only_order_type=None,
            allow_shorting=False,
        )
        guard = SubmissionGuard(
            max_orders_per_run=settings.max_orders_per_run,
            persist_path=get_ibkr_guard_persist_path(),
        )
        self.submitter = IbkrOrderSubmitter(
            ibkr_client=None,
            translator=self.translator,
            event_bus=self.event_collector,
            config=settings,
            guard=guard,
            client_provider=self.connection_manager.get_client,
        )

    def name(self) -> str:
        return "IBKR_LIVE_BROKER"

    def is_live(self) -> bool:
        return True

    def ensure_connection(self) -> None:
        assert self.connection_manager is not None
        client = self.connection_manager.ensure_connected()
        metadata = self.connection_manager.connection_metadata()
        print(
            "[TRACE][stage=broker_connection] "
            f"owner={self.__class__.__name__} host={metadata.get('host')} port={metadata.get('port')} "
            f"client_id={metadata.get('connected_client_id')} connected={client.is_connected()}"
        )

    def disconnect(self, reason: str = "manual", *, disconnect_admission=None) -> None:
        if self.connection_manager is None:
            if disconnect_admission is not None:
                raise RuntimeError("PAPER_RELEASE_SHUTDOWN_FINAL_SCOPE_CHANGED")
            return
        self.connection_manager.disconnect(reason=reason, **(
            {"disconnect_admission": disconnect_admission} if disconnect_admission is not None else {}))

    def place_order(self, request: BrokerOrderRequest, *, entry_admission=None) -> ExecutionResult:
        profile_name = str(get_risk_profile_name() or "NORMAL").upper()
        profile = RISK_PROFILES.get(profile_name)
        if profile and profile.max_shares is not None and request.quantity > profile.max_shares:
            rationale = f"RISK_PROFILE_{profile_name}_SIZE_LIMIT"
            return ExecutionResult(
                symbol=request.symbol,
                trader_type=request.trader_type or "UNKNOWN",
                attempted=False,
                status="BLOCKED",
                rationale=rationale,
                direction=request.direction,
                quantity=request.quantity,
                requested_quantity=request.quantity,
                filled_quantity=0,
                remaining_quantity=request.quantity,
                fill_status="NONE",
                note=rationale,
                rejection_reason=rationale,
                client_order_id=request.client_order_id,
                attempt_number=request.attempt_number,
            )

        cycle_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        trace_id = f"{request.client_order_id}-{uuid4().hex[:8]}"
        timestamp = datetime.now(timezone.utc).isoformat()
        print(
            "[TRACE] "
            f"cycle_id={cycle_id} trace_id={trace_id} symbol={request.symbol} mode={self.run_mode.value} "
            f"stage=order_intake approved_quantity={request.quantity}"
        )
        if int(request.quantity) <= 0:
            return ExecutionResult(
                symbol=request.symbol,
                trader_type=request.trader_type or "UNKNOWN",
                attempted=False,
                status="BLOCKED",
                rationale="INVALID_INTERNAL_ORDER_QUANTITY",
                direction=request.direction,
                quantity=request.quantity,
                requested_quantity=request.quantity,
                filled_quantity=0,
                remaining_quantity=request.quantity,
                fill_status="NONE",
                note="INVALID_INTERNAL_ORDER_QUANTITY",
                rejection_reason="INVALID_INTERNAL_ORDER_QUANTITY",
                client_order_id=request.client_order_id,
                attempt_number=request.attempt_number,
            )
        internal_order = InternalOrder(
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            direction=request.direction,
            quantity=request.quantity,
            order_type=request.order_type,
            limit_price=request.limit_price,
            time_in_force="DAY",
            strategy_name=request.strategy_name or "UNKNOWN",
            trader_type=request.trader_type or "UNKNOWN",
        )

        print(
            "[TRACE] "
            f"cycle_id={cycle_id} trace_id={trace_id} symbol={request.symbol} "
            f"stage=order_build internal_order_quantity={internal_order.quantity}"
        )
        if int(internal_order.quantity) != int(request.quantity):
            return ExecutionResult(
                symbol=request.symbol,
                trader_type=request.trader_type or "UNKNOWN",
                attempted=False,
                status="BLOCKED",
                rationale="EXECUTION_QUANTITY_MISMATCH",
                direction=request.direction,
                quantity=request.quantity,
                requested_quantity=request.quantity,
                filled_quantity=0,
                remaining_quantity=request.quantity,
                fill_status="NONE",
                note="EXECUTION_QUANTITY_MISMATCH",
                rejection_reason="EXECUTION_QUANTITY_MISMATCH",
                client_order_id=request.client_order_id,
                attempt_number=request.attempt_number,
            )
        try:
            self.ensure_connection()
            assert self.submitter is not None
            result = self.submitter.submit_once(
                internal_order, **({"entry_admission": entry_admission} if entry_admission is not None else {}),
            )
        except Exception as exc:
            rationale = f"LIVE_SUBMISSION_FAILED: {exc}"
            return ExecutionResult(
                symbol=request.symbol,
                trader_type=request.trader_type or "UNKNOWN",
                attempted=False,
                status="FAILED",
                rationale=rationale,
                direction=request.direction,
                quantity=request.quantity,
                requested_quantity=request.quantity,
                filled_quantity=0,
                remaining_quantity=request.quantity,
                fill_status="NONE",
                note="IBKR_SUBMISSION_FAILED",
                rejection_reason=str(exc),
                client_order_id=request.client_order_id,
                attempt_number=request.attempt_number,
            )

        average_fill_price = (
            float(result.average_fill_price)
            if result.average_fill_price is not None
            else None
        )
        filled_quantity = int(result.filled_quantity or 0)
        remaining_quantity = int(result.remaining_quantity or request.quantity)
        fill_status = result.fill_status or "NONE"
        resolved_stop_loss = request.stop_loss_price
        resolved_take_profit = request.take_profit_price

        if entry_admission is None and fill_status in {"FULL", "PARTIAL"} and filled_quantity > 0:
            entry_price = average_fill_price
            if entry_price is not None:
                pattern_name = request.pattern_name
                if resolved_stop_loss is None:
                    resolved_stop_loss = request.invalidation_level
                if resolved_stop_loss is None:
                    resolved_stop_loss = compute_stop_price(
                        entry_price,
                        request.direction,
                        pattern_name=pattern_name,
                        strategy_name=request.strategy_name,
                    )
                if resolved_take_profit is None and not request.relationship_context:
                    resolved_take_profit = compute_take_profit_price(
                        entry_price,
                        resolved_stop_loss,
                        request.direction,
                        pattern_name=pattern_name,
                        strategy_name=request.strategy_name,
                    )
                active_trade = ActiveTrade(
                    symbol=request.symbol,
                    trader_type=request.trader_type or "UNKNOWN",
                    entry_tick=request.created_tick or 0,
                    entry_price=entry_price,
                    direction=request.direction,
                    quantity=filled_quantity,
                    strategy_name=request.strategy_name or "UNKNOWN",
                    stop_loss_price=resolved_stop_loss,
                    take_profit_price=resolved_take_profit,
                    pattern_name=pattern_name,
                    invalidation_level=request.invalidation_level,
                )
                self.event_collector.emit(
                    event_type="PROTECTIVE_STOP_PLACED",
                    source="IbkrLiveBroker",
                    payload={
                        "symbol": request.symbol,
                        "trader_type": request.trader_type or "UNKNOWN",
                        "strategy_name": request.strategy_name or "UNKNOWN",
                        "pattern_name": pattern_name,
                        "stop_loss_price": float(resolved_stop_loss),
                        "take_profit_price": float(resolved_take_profit) if resolved_take_profit is not None else None,
                        "rationale": "Protective stop assigned immediately upon fill.",
                        "tick": request.created_tick or 0,
                    },
                )
                self.trade_registry.register_trade(active_trade) if not request.relationship_context else None
                if active_trade.state_history:
                    last_transition = active_trade.state_history[-1]
                    if last_transition.get("to") == "OPEN":
                        self.event_collector.emit(
                            event_type="TRADE_STATE_UPDATED",
                            source="IbkrLiveBroker",
                            payload={
                                "symbol": request.symbol,
                                "trader_type": request.trader_type or "UNKNOWN",
                                "strategy_name": request.strategy_name or "UNKNOWN",
                                "from_state": last_transition.get("from"),
                                "to_state": last_transition.get("to"),
                                "tick": last_transition.get("tick"),
                                "reason": last_transition.get("reason"),
                            },
                        )
                self.event_collector.emit(
                    event_type="TRADE_OPENED",
                    source="IbkrLiveBroker",
                    payload={
                        "symbol": request.symbol,
                        "trader_type": request.trader_type or "UNKNOWN",
                        "strategy_name": request.strategy_name or "UNKNOWN",
                        "entry_tick": request.created_tick or 0,
                        "opened_at_tick": request.created_tick or 0,
                        "entry_price": float(entry_price),
                        "raw_price": float(entry_price),
                        "slippage_applied": 0.0,
                        "execution_price": float(entry_price),
                        "mode": self.run_mode.value,
                        "direction": request.direction,
                        "quantity": filled_quantity,
                        "stop_loss_price": float(resolved_stop_loss),
                        "take_profit_price": float(resolved_take_profit) if resolved_take_profit is not None else None,
                        "requested_quantity": request.quantity,
                        "filled_quantity": filled_quantity,
                        "remaining_quantity": remaining_quantity,
                        "fill_status": fill_status,
                        "client_order_id": request.client_order_id,
                        "attempt_number": request.attempt_number,
                        "gateway_decision": "LIVE",
                        "pattern_name": pattern_name,
                    },
                )
                lifecycle_engine = PositionLifecycleEngine(event_collector=self.event_collector)
                lifecycle_position = PositionLifecycle(
                    symbol=request.symbol,
                    trader_type=request.trader_type or "UNKNOWN",
                    quantity=0,
                    state=PositionState.FLAT,
                )
                lifecycle_engine.apply_intent(
                    lifecycle_position,
                    LifecycleIntent.OPEN,
                    requested_quantity=filled_quantity,
                    run_mode=self.run_mode,
                    reason="Live fill recorded",
                    risk_approved=True,
                    filled_quantity_override=filled_quantity,
                    fill_status_override=fill_status,
                )

        status = result.status
        attempted = status in VALID_IBKR_STATUSES and result.ibkr_order_id is not None
        print(
            "[TRACE] "
            f"cycle_id={cycle_id} trace_id={trace_id} symbol={request.symbol} stage=submission "
            f"submitted_qty={request.quantity} final_execution_status={status}"
        )

        execution_result = ExecutionResult(
            symbol=request.symbol,
            trader_type=request.trader_type or "UNKNOWN",
            attempted=attempted,
            status=status,
            rationale=result.error or "Live micro order submission completed.",
            direction=request.direction,
            quantity=request.quantity,
            entry_price=average_fill_price,
            stop_loss_price=resolved_stop_loss,
            take_profit_price=resolved_take_profit,
            requested_quantity=request.quantity,
            filled_quantity=filled_quantity,
            remaining_quantity=remaining_quantity,
            fill_status=fill_status,
            average_fill_price=average_fill_price,
            commission=result.commission or 0.0,
            note="LIVE_EXECUTION",
            attempt_number=request.attempt_number,
            client_order_id=request.client_order_id,
            retry_scheduled=False,
            next_retry_tick=None,
            gateway_decision="BLOCK" if status == "BLOCKED" else "LIVE",
            rejection_reason=result.rejection_reason or result.error,
            broker_error_code=result.broker_error_code,
            broker_error_message=result.broker_error_message,
            ibkr_order_id=result.ibkr_order_id,
            acknowledged_at=(result.acked_at.isoformat() if getattr(result, "acked_at", None) else None),
        )
        if execution_result.submission_confirmed():
            self.event_collector.emit(
                event_type="ORDER_SUBMITTED",
                source="IbkrLiveBroker",
                payload={
                    "client_order_id": request.client_order_id,
                    "symbol": request.symbol,
                    "trader_type": request.trader_type,
                    "strategy_name": request.strategy_name,
                    "direction": request.direction,
                    "requested_quantity": request.quantity,
                    "created_tick": request.created_tick or 0,
                    "attempt_number": request.attempt_number,
                    "order_type": request.order_type,
                    "quantity": request.quantity,
                    "timestamp": timestamp,
                },
            )
        return execution_result

    def cancel_order(self, client_order_id: str) -> None:
        raise RuntimeError("Live order cancellation not implemented in LIVE mode.")

    def replace_order(self, client_order_id: str, new_request: BrokerOrderRequest) -> None:
        raise RuntimeError("Live order replace not implemented in LIVE mode.")

    def _submit_protective_order(
        self,
        *,
        symbol: str,
        action: str,
        quantity: int,
        order_type: str,
        stop_price: float | None,
        limit_price: float | None,
        trade_id: str,
        parent_order_id: str | None,
        before_submit=None,
        final_entry_admission=None,
        con_id=None,
    ) -> dict[str, str]:
        if Contract is None or Order is None:
            raise RuntimeError("ibapi dependency missing; protective order unavailable")
        if before_submit is not None or final_entry_admission is not None:
            # New unit ownership cannot acquire/reconnect a client implicitly.
            client = getattr(self.connection_manager, "existing_client", None)
            if self.run_mode != RunMode.PAPER or client is None or not client.isConnected():
                raise RuntimeError("NATIVE_UNIT_STOP_CLIENT_UNAVAILABLE")
        else:
            self.ensure_connection()
            assert self.connection_manager is not None
            client = self.connection_manager.get_client()
        contract = Contract()
        contract.symbol = str(symbol).upper()
        if before_submit is not None or final_entry_admission is not None:
            if type(con_id) is not int or con_id <= 0:
                raise RuntimeError("NATIVE_UNIT_STOP_SECURITY_UNAVAILABLE")
            contract.conId = con_id
        contract.exchange = get_ibkr_default_exchange()
        contract.currency = get_ibkr_default_currency()
        contract.secType = "STK"

        order = Order()
        order.action = str(action).upper()
        order.totalQuantity = int(quantity)
        order.orderType = str(order_type).upper()
        order.tif = "GTC"
        order.outsideRth = True
        if stop_price is not None:
            order.auxPrice = float(stop_price)
        if limit_price is not None:
            order.lmtPrice = float(limit_price)
        if parent_order_id is not None:
            order.parentId = int(parent_order_id)
        order.transmit = True
        order.orderRef = f"PROTECT|{trade_id}"
        broker_order_id = client.submit_order(
            contract, order,
            **({"before_submit": before_submit} if before_submit is not None else {}),
            **({"final_entry_admission": final_entry_admission} if final_entry_admission is not None else {}),
        )
        print(
            "[IBKR][ORDER_SUBMITTED] "
            f"type={order.orderType} order_id={broker_order_id} trade_id={trade_id} symbol={symbol} "
            f"parent_id={parent_order_id or 'NONE'} transmit={getattr(order, 'transmit', None)}"
        )
        return {"broker_order_id": str(broker_order_id), "status": "Submitted"}

    def place_stop_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        stop_price: float,
        trade_id: str,
        parent_order_id: str | None = None,
        before_submit=None,
        final_entry_admission=None,
        con_id=None,
    ) -> dict[str, str]:
        return self._submit_protective_order(
            symbol=symbol,
            action=side,
            quantity=quantity,
            order_type="STP",
            stop_price=stop_price,
            limit_price=None,
            trade_id=trade_id,
            parent_order_id=parent_order_id,
            before_submit=before_submit,
            final_entry_admission=final_entry_admission,
            con_id=con_id,
        )

    def place_target_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: float,
        trade_id: str,
        parent_order_id: str | None = None,
    ) -> dict[str, str]:
        return self._submit_protective_order(
            symbol=symbol,
            action=side,
            quantity=quantity,
            order_type="LMT",
            stop_price=None,
            limit_price=limit_price,
            trade_id=trade_id,
            parent_order_id=parent_order_id,
        )

    def convert_selected_stop_to_market(self, *, broker_order_id, parent_order_id,
            symbol, con_id, total_quantity, trade_id, stop_price, expected_client, scope_as_of, authorization_guard=None, unit_orders=None, unit_account=None, unit_epoch=None, unit_stop_prices=None, _revision_price=None, _revision_rule=None, _revision_quote=None):
        """Amend the ONE existing close leg, never allocate a second SELL ID.

        Dispatch is not acknowledgement. Native inventory/callback truth must
        subsequently confirm the amended order or the original still-live stop.
        """
        from copy import deepcopy
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        def enabled():
            return (self.run_mode == RunMode.PAPER and is_execution_enabled() and not get_ibkr_kill_switch()
                and not get_ibkr_readonly_enabled() and get_ibkr_api_write_allowed()
                and get_ibkr_order_submission_enabled() and get_ibkr_order_translation_enabled()
                and scope_as_of.tzinfo is not None
                and (unit_orders is None or (type(unit_epoch) is int
                    and expected_client._position_connection_epoch == unit_epoch))
                and 0 <= (datetime.now(timezone.utc)-scope_as_of).total_seconds() <= get_ibkr_snapshot_max_age_seconds())
        if not enabled():
            raise RuntimeError("PMH_NATIVE_AMENDMENT_DISABLED")
        manager = self.connection_manager
        client = getattr(manager, "existing_client", None) if manager else None
        if client is None or client is not expected_client or not client.isConnected():
            raise RuntimeError("PMH_NATIVE_AMENDMENT_NO_EXISTING_CONNECTION")
        inventory = client.openOrders(require_complete=True)
        allowed_units = dict((identity, (total, filled, kind)) for identity, total, filled, kind in (unit_orders or ()))
        if unit_orders is not None:
            if (not allowed_units or len(allowed_units) != len(unit_orders) or total_quantity != 1
                    or str(broker_order_id) not in allowed_units
                    or not callable(authorization_guard)):
                raise RuntimeError("NATIVE_UNIT_AMENDMENT_SCOPE_INVALID")
            matching = [row for row in inventory if getattr(row.contract, "symbol", "").upper() == symbol]
            if {str(row.orderId) for row in matching} != set(allowed_units) or len(matching) != len(allowed_units):
                raise RuntimeError("NATIVE_UNIT_AMENDMENT_INVENTORY_MISMATCH")
            for row in matching:
                total, filled, kind = allowed_units[str(row.orderId)]
                if (type(total) is not int or total != 1 or type(filled) is not int or filled != 0
                        or row.order.totalQuantity != 1 or isinstance(row.order.totalQuantity, bool)
                        or not unit_account or row.order.account != unit_account
                        or row.order.clientId != expected_client.client_id
                        or row.order.action != "SELL" or row.order.orderType != kind or kind not in {"STP", "MKT"}
                        or row.contract.conId != con_id or str(row.order.parentId) != str(parent_order_id)
                        or row.order.orderRef != "PROTECT|"+trade_id
                        or row.orderState.status.upper() not in {"SUBMITTED", "PRESUBMITTED"}
                        or (row.order.orderType == "STP" and row.order.auxPrice != (unit_stop_prices or {}).get(str(row.orderId), stop_price))):
                    raise RuntimeError("NATIVE_UNIT_AMENDMENT_IDENTITY_MISMATCH")
        if any(getattr(row.contract, "symbol", "").upper() == symbol
                and str(row.orderId) != str(broker_order_id) and str(row.orderId) not in allowed_units
                and row.orderState.status.upper() not in {"FILLED", "CANCELLED", "CANCELED", "REJECTED", "INACTIVE"}
                for row in inventory):
            raise RuntimeError("PMH_NATIVE_AMENDMENT_OVERLAPPING_ORDER")
        rows = [row for row in inventory if str(getattr(row, "orderId", "")) == str(broker_order_id)]
        if len(rows) != 1:
            raise RuntimeError("PMH_NATIVE_AMENDMENT_ORDER_UNKNOWN")
        row = rows[0]; contract = deepcopy(row.contract); original = deepcopy(row.order)
        if (contract.symbol.upper() != symbol or type(contract.conId) is not int or contract.conId != con_id
                or original.action.upper() != "SELL" or original.orderType.upper() != "STP"
                or isinstance(original.totalQuantity, bool) or original.totalQuantity != total_quantity or original.auxPrice != stop_price
                or str(original.parentId) != str(parent_order_id) or original.orderRef != "PROTECT|"+trade_id
                or row.orderState.status.upper() not in {"SUBMITTED", "PRESUBMITTED"}):
            raise RuntimeError("PMH_NATIVE_AMENDMENT_BINDING_CONFLICT")
        if unit_orders is not None:
            # Reuse canonical independent position truth after blocking inventory.
            # This does not renew the original action's quote/bar/truth clocks.
            from src.execution.position_truth import collect_broker_position_snapshot, PositionTruthConfig
            positions = collect_broker_position_snapshot(client, as_of=datetime.now(timezone.utc),
                config=PositionTruthConfig(broker_required=True, run_mode=self.run_mode))
            owned = positions.get(symbol)
            if (positions.status != "COMPLETE" or positions.account != unit_account or owned is None
                    or owned.con_id != con_id or owned.quantity != sum(total-filled for total,filled,_ in allowed_units.values())):
                raise RuntimeError("NATIVE_UNIT_AMENDMENT_POSITION_UNVERIFIED")
        amended = deepcopy(original)
        if _revision_price is not None:
            from src.adapters.brokers.ibkr.ibkr_client import _price_decimal
            proposed = _price_decimal(_revision_price)
            if (unit_orders is None or not callable(authorization_guard)
                    or proposed <= _price_decimal(stop_price)
                    or _price_decimal(float(proposed)) != proposed):
                raise RuntimeError("STOP_REVISION_NATIVE_PRICE_UNREPRESENTABLE_OR_UNAUTHORIZED")
        amended.orderType = "MKT" if _revision_price is None else "STP"
        amended.auxPrice = 0.0 if _revision_price is None else float(proposed)
        # Blocking queries are complete. Keep standalone callback state fixed
        # from final authorization through the SDK call.
        guarded_standalone = authorization_guard is not None and unit_orders is None
        with client._lock if guarded_standalone else nullcontext():
            if not enabled() or manager.existing_client is not client or not client.isConnected():
                raise RuntimeError("PMH_NATIVE_AMENDMENT_AUTHORITY_CHANGED")
            if authorization_guard is not None and (not callable(authorization_guard)
                    or not authorization_guard(datetime.now(timezone.utc))):
                raise RuntimeError("SELECTED_EXIT_AUTHORIZATION_EXPIRED")
            if _revision_price is not None:
                from src.strategies.ross_momentum.strategy_policy import standalone_profit_quote_evidence
                if (not client.validate_price_rule(_revision_rule,contract,route=contract.exchange,
                        observed_at=datetime.now(timezone.utc),max_age_seconds=get_ibkr_snapshot_max_age_seconds())
                        or not standalone_profit_quote_evidence(_revision_quote,symbol=symbol,milestone=float(proposed),observed_at=datetime.now(timezone.utc))
                        or proposed >= _price_decimal(_revision_quote.bid)):
                    raise RuntimeError("STOP_REVISION_PRICE_AUTHORITY_EXPIRED")
                if not authorization_guard(datetime.now(timezone.utc)):
                    raise RuntimeError("STOP_REVISION_FINAL_AUTHORIZATION_CHANGED")
            if guarded_standalone:
                client.require_no_pending_stop_amendment_callbacks()
            client.placeOrder(int(broker_order_id), deepcopy(contract), amended)
        return {"broker_order_id": str(broker_order_id), "status": "DISPATCHED_UNCONFIRMED"}

    def revise_selected_stop_price(self, *, proposed_price, price_rule, quote, **scope):
        """Same-ID/TOTAL1 mechanism only; caller must seal owned risk authority.

        No automatic BE/trailing policy or reconnect/cancel/replace fallback.
        Dispatch return is never confirmation of an effective price revision.
        """
        return self.convert_selected_stop_to_market(**scope, _revision_price=proposed_price, _revision_rule=price_rule, _revision_quote=quote)

    def modify_stop_order(
        self,
        *,
        broker_order_id: str,
        symbol: str,
        side: str,
        quantity: int,
        new_stop_price: float,
        trade_id: str,
    ) -> dict[str, str]:
        if Contract is None or Order is None:
            raise RuntimeError("ibapi dependency missing; stop modification unavailable")
        self.ensure_connection()
        assert self.connection_manager is not None
        client = self.connection_manager.get_client()
        contract = Contract()
        contract.symbol = str(symbol).upper()
        contract.exchange = get_ibkr_default_exchange()
        contract.currency = get_ibkr_default_currency()
        contract.secType = "STK"
        order = Order()
        order.action = str(side).upper()
        order.totalQuantity = int(quantity)
        order.orderType = "STP"
        order.auxPrice = float(new_stop_price)
        order.tif = "GTC"
        order.outsideRth = True
        order.transmit = True
        order.orderRef = f"PROTECT|{trade_id}"
        client.placeOrder(int(broker_order_id), contract, order)
        print(
            "[IBKR][ORDER_MODIFIED] "
            f"order_id={broker_order_id} trade_id={trade_id} symbol={symbol} stop={new_stop_price:.4f}"
        )
        return {"broker_order_id": str(broker_order_id), "status": "Submitted"}

    def cancel_order(self, *, broker_order_id: str) -> dict[str, str]:
        self.ensure_connection()
        assert self.connection_manager is not None
        client = self.connection_manager.get_client()
        client.cancelOrder(int(broker_order_id))
        print(f"[IBKR][ORDER_CANCELLED] order_id={broker_order_id}")
        return {"broker_order_id": str(broker_order_id), "status": "Cancelled"}

    def open_orders(self, *, require_complete=False, expected_client=None) -> list[object]:
        if require_complete:
            client = getattr(self.connection_manager, "existing_client", None)
            if client is None or client is not expected_client or not client.isConnected():
                raise RuntimeError("OPEN_ORDERS_OWNER_CONNECTION_UNAVAILABLE")
            rows = client.openOrders(require_complete=True)
            if self.connection_manager.existing_client is not client or not client.isConnected():
                raise RuntimeError("OPEN_ORDERS_OWNER_CONNECTION_CHANGED")
            return list(rows)
        self.ensure_connection()
        assert self.connection_manager is not None
        client = self.connection_manager.get_client()
        return list(client.openOrders())

    def positions(self) -> list[object]:
        self.ensure_connection()
        assert self.connection_manager is not None
        client = self.connection_manager.get_client()
        return list(client.positions())
