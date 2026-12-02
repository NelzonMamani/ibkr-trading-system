from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, List, Optional, Protocol, runtime_checkable, TYPE_CHECKING

from src.brokers.base_broker import BrokerOrderRequest
from src.brokers.sim_broker import SimBroker
from src.config.runtime_config import RunMode
from src.core.active_trade_registry import ActiveTradeRegistry
from src.core.event_collector import EventCollector
from src.execution.order_gateway import OrderGateway
from src.models.execution_result import ExecutionResult
from src.sim.price_feed import PriceFeed

if TYPE_CHECKING:
    from src.brokers.ibkr_live_broker import IbkrLiveBroker

@dataclass(frozen=True)
class CancelReport:
    order_id: str
    status: str
    rationale: str


@dataclass(frozen=True)
class OrderSnapshot:
    order_id: str
    symbol: str
    status: str
    order_type: str = ""
    parent_order_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PositionSnapshot:
    positions: list
    as_of: str


@runtime_checkable
class ExecutionProvider(Protocol):
    def name(self) -> str:
        ...

    def is_live(self) -> bool:
        ...

    def place_order(self, request: BrokerOrderRequest) -> ExecutionResult:
        ...

    def cancel(self, order_id: str) -> CancelReport:
        ...

    def get_positions(self) -> PositionSnapshot:
        ...

    def get_open_orders(self) -> List[OrderSnapshot]:
        ...

    def place_stop_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        stop_price: float,
        trade_id: str,
        parent_order_id: str | None = None,
    ) -> dict[str, Any]:
        ...

    def place_target_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: float,
        trade_id: str,
        parent_order_id: str | None = None,
    ) -> dict[str, Any]:
        ...

    def modify_stop_order(
        self,
        *,
        broker_order_id: str,
        symbol: str,
        side: str,
        quantity: int,
        new_stop_price: float,
        trade_id: str,
    ) -> dict[str, Any]:
        ...

    def cancel_order(self, *, broker_order_id: str) -> dict[str, Any]:
        ...


@dataclass
class PaperExecutionProvider(ExecutionProvider):
    price_feed: PriceFeed
    trade_registry: ActiveTradeRegistry
    event_collector: EventCollector
    run_mode: RunMode = RunMode.PAPER
    broker: Optional[SimBroker] = None
    _protective_seq: int = field(default=0, init=False, repr=False)
    _protective_orders: dict[str, OrderSnapshot] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.broker is None:
            self.broker = SimBroker(
                gateway=OrderGateway(),
                price_feed=self.price_feed,
                trade_registry=self.trade_registry,
                event_collector=self.event_collector,
                run_mode=self.run_mode,
            )

    def name(self) -> str:
        return "PAPER_EXECUTION_PROVIDER"

    def is_live(self) -> bool:
        return False

    def place_order(self, request: BrokerOrderRequest) -> ExecutionResult:
        return self.broker.place_order(request)

    def cancel(self, order_id: str) -> CancelReport:
        return CancelReport(
            order_id=order_id,
            status="NOT_SUPPORTED",
            rationale="Paper provider does not track cancelable open orders.",
        )

    def get_positions(self) -> PositionSnapshot:
        timestamp = datetime.now(timezone.utc).isoformat()
        return PositionSnapshot(positions=self.trade_registry.snapshot(), as_of=timestamp)

    def get_open_orders(self) -> List[OrderSnapshot]:
        return [
            OrderSnapshot(**asdict(order))
            for order in self._protective_orders.values()
            if not self._is_closed_order_status(order.status)
        ]

    @staticmethod
    def _is_closed_order_status(status: str | None) -> bool:
        return str(status or "").upper() in {"CANCELLED", "CANCELED", "FILLED"}

    def _next_protective_id(self, prefix: str) -> str:
        self._protective_seq += 1
        return f"{prefix}-{self._protective_seq}"

    def place_stop_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        stop_price: float,
        trade_id: str,
        parent_order_id: str | None = None,
    ) -> dict[str, Any]:
        order_id = self._next_protective_id("PAPER-STP")
        self._protective_orders[order_id] = OrderSnapshot(
            order_id=order_id,
            symbol=str(symbol).upper(),
            status="Submitted",
            order_type="STP",
            parent_order_id=parent_order_id,
            metadata={"side": side, "quantity": int(quantity), "stop_price": float(stop_price), "trade_id": str(trade_id)},
        )
        print(
            "[IBKR][ORDER_SUBMITTED] "
            f"type=STP mode=PAPER order_id={order_id} trade_id={trade_id} symbol={symbol} qty={quantity} stop={stop_price:.4f}"
        )
        return {
            "broker_order_id": order_id,
            "status": "Submitted",
            "order_type": "STP",
            "parent_order_id": parent_order_id,
        }

    def place_target_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        limit_price: float,
        trade_id: str,
        parent_order_id: str | None = None,
    ) -> dict[str, Any]:
        order_id = self._next_protective_id("PAPER-LMT")
        self._protective_orders[order_id] = OrderSnapshot(
            order_id=order_id,
            symbol=str(symbol).upper(),
            status="Submitted",
            order_type="LMT",
            parent_order_id=parent_order_id,
            metadata={"side": side, "quantity": int(quantity), "limit_price": float(limit_price), "trade_id": str(trade_id)},
        )
        print(
            "[IBKR][ORDER_SUBMITTED] "
            f"type=LMT mode=PAPER order_id={order_id} trade_id={trade_id} symbol={symbol} qty={quantity} limit={limit_price:.4f}"
        )
        return {
            "broker_order_id": order_id,
            "status": "Submitted",
            "order_type": "LMT",
            "parent_order_id": parent_order_id,
        }

    def modify_stop_order(
        self,
        *,
        broker_order_id: str,
        symbol: str,
        side: str,
        quantity: int,
        new_stop_price: float,
        trade_id: str,
    ) -> dict[str, Any]:
        existing = self._protective_orders.get(str(broker_order_id))
        if existing is not None:
            updated_metadata = dict(existing.metadata or {})
            updated_metadata.update({"side": side, "quantity": int(quantity), "stop_price": float(new_stop_price), "trade_id": str(trade_id)})
            self._protective_orders[str(broker_order_id)] = OrderSnapshot(
                order_id=existing.order_id,
                symbol=str(symbol).upper(),
                status="Submitted",
                order_type=existing.order_type or "STP",
                parent_order_id=existing.parent_order_id,
                metadata=updated_metadata,
            )
        print(
            "[IBKR][ORDER_MODIFIED] "
            f"mode=PAPER order_id={broker_order_id} trade_id={trade_id} symbol={symbol} qty={quantity} stop={new_stop_price:.4f}"
        )
        return {"broker_order_id": broker_order_id, "status": "Submitted", "order_type": "STP"}

    def cancel_order(self, *, broker_order_id: str) -> dict[str, Any]:
        existing = self._protective_orders.get(str(broker_order_id))
        if existing is not None:
            self._protective_orders[str(broker_order_id)] = OrderSnapshot(
                order_id=existing.order_id,
                symbol=existing.symbol,
                status="Cancelled",
                order_type=existing.order_type,
                parent_order_id=existing.parent_order_id,
                metadata=dict(existing.metadata or {}),
            )
        print(f"[IBKR][ORDER_CANCELLED] mode=PAPER order_id={broker_order_id}")
        return {"broker_order_id": broker_order_id, "status": "Cancelled"}


@dataclass
class IbkrExecutionProvider(ExecutionProvider):
    broker: "IbkrLiveBroker"
    trade_registry: ActiveTradeRegistry
    run_mode: RunMode = RunMode.LIVE

    def name(self) -> str:
        return "IBKR_EXECUTION_PROVIDER"

    def is_live(self) -> bool:
        return True

    def cached_order_update(self, broker_order_id: str) -> dict:
        client = self.broker.connection_manager.existing_client
        if client is None or not client.is_connected():
            return {}
        return client.cached_order_status(int(broker_order_id))

    def place_order(self, request: BrokerOrderRequest, *, entry_admission=None) -> ExecutionResult:
        if self.run_mode == RunMode.READ_ONLY:
            return ExecutionResult(
                symbol=request.symbol,
                trader_type=request.trader_type or "UNKNOWN",
                attempted=False,
                status="BLOCKED",
                rationale="LIVE_READ_ONLY_BLOCK",
                direction=request.direction,
                quantity=request.quantity,
                stop_loss_price=request.stop_loss_price,
                take_profit_price=request.take_profit_price,
                requested_quantity=request.quantity,
                filled_quantity=0,
                remaining_quantity=request.quantity,
                fill_status="NONE",
                note="LIVE_READ_ONLY_BLOCK",
                rejection_reason="LIVE_READ_ONLY_BLOCK",
                client_order_id=request.client_order_id,
                attempt_number=request.attempt_number,
            )
        return self.broker.place_order(
            request, **({"entry_admission": entry_admission} if entry_admission is not None else {}),
        )

    def cancel(self, order_id: str) -> CancelReport:
        return CancelReport(
            order_id=order_id,
            status="NOT_IMPLEMENTED",
            rationale="IBKR cancel integration not yet implemented.",
        )

    def get_positions(self) -> PositionSnapshot:
        timestamp = datetime.now(timezone.utc).isoformat()
        try:
            if hasattr(self.broker, "positions"):
                rows = self.broker.positions()
            else:
                connection_manager = getattr(self.broker, "connection_manager", None)
                if connection_manager is None:
                    raise RuntimeError("IBKR broker positions interface unavailable")
                client = connection_manager.get_client()
                rows = client.positions()
        except Exception as exc:
            print(f"[IBKR][POSITIONS][ERROR] reason={exc}")
            raise
        return PositionSnapshot(positions=list(rows), as_of=timestamp)

    def get_open_orders(self, *, require_complete=False, expected_client=None) -> List[OrderSnapshot]:
        try:
            rows = (self.broker.open_orders(require_complete=True, expected_client=expected_client)
                if require_complete else self.broker.open_orders())
        except Exception as exc:
            print(f"[IBKR][OPEN_ORDERS][ERROR] reason={exc}")
            raise
        return self._project_open_orders(rows)

    def cached_open_orders(self, client) -> List[OrderSnapshot]:
        """Same native projection, without issuing or completing a read."""
        return self._project_open_orders(client.cached_open_order_rows())

    @staticmethod
    def _project_open_orders(rows) -> List[OrderSnapshot]:
        snapshots: list[OrderSnapshot] = []
        for row in rows:
            contract = getattr(row, "contract", None)
            order = getattr(row, "order", None)
            order_state = getattr(row, "orderState", None)
            order_ref = str(getattr(order, "orderRef", "") or "")
            perm_id = getattr(order, "permId", None)
            trade_id = order_ref.split("|", 1)[1] if order_ref.startswith("PROTECT|") else ""
            snapshots.append(
                OrderSnapshot(
                    order_id=str(getattr(row, "orderId", "")),
                    symbol=str(getattr(contract, "symbol", "") or "").upper(),
                    status=str(getattr(order_state, "status", "") or ""),
                    order_type=str(getattr(order, "orderType", "") or ""),
                    parent_order_id=(
                        str(getattr(order, "parentId"))
                        if getattr(order, "parentId", None) not in {None, 0, ""}
                        else None
                    ),
                    metadata={
                        "side": str(getattr(order, "action", "") or ""),
                        "quantity": int(getattr(order, "totalQuantity", 0) or 0),
                        "stop_price": getattr(order, "auxPrice", None),
                        "limit_price": getattr(order, "lmtPrice", None),
                        "trade_id": trade_id,
                        "order_ref": order_ref,
                        "con_id": getattr(contract, "conId", None),
                        "native_quantity": getattr(order, "totalQuantity", None),
                        **({"perm_id": perm_id} if type(perm_id) is int and 0 < perm_id < 2**63 - 1 else {}),
                        **({"account": order.account} if hasattr(order, "account") else {}),
                        **({"client_id": order.clientId} if hasattr(order, "clientId") else {}),
                    },
                )
            )
        return snapshots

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
    ) -> dict[str, Any]:
        if self.run_mode == RunMode.READ_ONLY:
            raise RuntimeError("READ_ONLY_NO_ORDER_MUTATION")
        return self.broker.place_stop_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            stop_price=stop_price,
            trade_id=trade_id,
            parent_order_id=parent_order_id,
            **({"before_submit": before_submit} if before_submit is not None else {}),
            **({"final_entry_admission": final_entry_admission} if final_entry_admission is not None else {}),
            **({"con_id": con_id} if before_submit is not None or final_entry_admission is not None else {}),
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
    ) -> dict[str, Any]:
        if self.run_mode == RunMode.READ_ONLY:
            raise RuntimeError("READ_ONLY_NO_ORDER_MUTATION")
        return self.broker.place_target_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            trade_id=trade_id,
            parent_order_id=parent_order_id,
        )

    def modify_stop_order(
        self,
        *,
        broker_order_id: str,
        symbol: str,
        side: str,
        quantity: int,
        new_stop_price: float,
        trade_id: str,
    ) -> dict[str, Any]:
        if self.run_mode == RunMode.READ_ONLY:
            raise RuntimeError("READ_ONLY_NO_ORDER_MUTATION")
        return self.broker.modify_stop_order(
            broker_order_id=broker_order_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            new_stop_price=new_stop_price,
            trade_id=trade_id,
        )

    def convert_selected_stop_to_market(self, **binding):
        if self.run_mode != RunMode.PAPER:
            raise RuntimeError("PMH_EXIT_PAPER_ONLY")
        return self.broker.convert_selected_stop_to_market(**binding)

    def revise_selected_stop_price(self, **binding):
        if self.run_mode != RunMode.PAPER:
            raise RuntimeError("STOP_REVISION_PAPER_ONLY")
        return self.broker.revise_selected_stop_price(**binding)

    def cancel_order(self, *, broker_order_id: str) -> dict[str, Any]:
        if self.run_mode == RunMode.READ_ONLY:
            raise RuntimeError("READ_ONLY_NO_ORDER_MUTATION")
        return self.broker.cancel_order(broker_order_id=broker_order_id)
