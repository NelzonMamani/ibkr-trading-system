"""One-shot, nonbinding open-order observation on a dedicated READ_ONLY client."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, Inexact, InvalidOperation, localcontext
import math
import threading
import time

from ibapi import common

try:
    from ibapi.const import UNSET_DOUBLE, UNSET_LONG
except ImportError:
    from ibapi.common import UNSET_DOUBLE, UNSET_LONG

try:
    from ibapi.protobuf.OrderStatus_pb2 import OrderStatus
except ImportError:
    OrderStatus = None

from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.core.acquisition import bounded_timeout, checkpoint, wait_event
from src.ibkr.open_order_snapshot import BrokerOpenOrderResult, BrokerOpenOrderRow


@dataclass(frozen=True)
class _OrderStatusQuantities:
    order_id: int
    client_id: int
    parent_id: int
    status: str
    filled: Decimal
    remaining: Decimal


class AccountOpenOrderObserver(IbkrClient):
    """Keep account-wide evidence out of the strategy execution callbacks.

    The native open-order stream carries no request ID. Use a fresh observer
    for each attempt and keep the managed-account scope and connection pinned.
    Completion reports an observation, never ownership or a right to mutate.
    """

    def __init__(self, host, port, client_id, snapshot_timeout_seconds):
        if type(client_id) is not int or client_id <= 0:
            raise ValueError("Account open-order observation requires a nonzero client ID")
        self._all_order_attempted = False
        self._all_order_unsolicited = False
        self._all_order_capture = None
        self._all_order_send_thread = None
        super().__init__(host=host, port=port, client_id=client_id,
                         snapshot_timeout_seconds=snapshot_timeout_seconds,
                         market_data_type="DELAYED", readonly_enabled=True)

    @property
    def readonly_enabled(self):
        return True

    @readonly_enabled.setter
    def readonly_enabled(self, value):
        if value is not True:
            raise RuntimeError("OPEN_ORDER_OBSERVER_READ_ONLY_REQUIRED")

    def connect(self):
        if type(self.client_id) is not int or self.client_id <= 0:
            raise RuntimeError("OPEN_ORDER_OBSERVER_NONZERO_CLIENT_REQUIRED")
        return super().connect()

    def reqOpenOrders(self):
        raise RuntimeError("OPEN_ORDER_OBSERVER_NONBINDING_QUERY_REQUIRED")

    def reqAutoOpenOrders(self, autoBind):
        raise RuntimeError("OPEN_ORDER_OBSERVER_NONBINDING_QUERY_REQUIRED")

    def reqAllOpenOrders(self):
        raise RuntimeError("OPEN_ORDER_OBSERVER_OWNED_QUERY_REQUIRED")

    def reqOpenOrdersProtoBuf(self, request):
        raise RuntimeError("OPEN_ORDER_OBSERVER_NONBINDING_QUERY_REQUIRED")

    def reqAutoOpenOrdersProtoBuf(self, request):
        raise RuntimeError("OPEN_ORDER_OBSERVER_NONBINDING_QUERY_REQUIRED")

    def reqAllOpenOrdersProtoBuf(self, request):
        if self._all_order_send_thread is not threading.current_thread():
            raise RuntimeError("OPEN_ORDER_OBSERVER_OWNED_QUERY_REQUIRED")
        return super().reqAllOpenOrdersProtoBuf(request)

    def account_open_order_snapshot(self, *, expected_account, timeout_seconds=None):
        checkpoint()
        if type(expected_account) is not str or not expected_account or expected_account != expected_account.strip():
            raise ValueError("Explicit account required for open-order observation")
        timeout = self.snapshot_timeout_seconds if timeout_seconds is None else timeout_seconds
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Bounded open-order timeout required")
        deadline = time.monotonic() + bounded_timeout(timeout)
        with self._lock:
            if self._all_order_attempted:
                return BrokerOpenOrderResult(status="ALREADY_ATTEMPTED")
            self._all_order_attempted = True
            scope = self._order_observer_scope(expected_account)
            if scope is None or self._all_order_unsolicited:
                return BrokerOpenOrderResult(status="SCOPE_UNAVAILABLE")
            checkpoint()
            if time.monotonic() >= deadline:
                return BrokerOpenOrderResult(status="TIMEOUT")
            capture = self._all_order_capture = {
                "account": expected_account, "scope": scope, "deadline": deadline,
                "event": threading.Event(), "rows": {}, "status": "PARTIAL", "completed_at": None,
                "quantities": {}, "status_by_api": {},
            }
            self._all_order_send_thread = threading.current_thread()
            try:
                super().reqAllOpenOrders()
            except BaseException:
                self._all_order_capture = None
                raise
            finally:
                self._all_order_send_thread = None
        try:
            wait_event(capture["event"], max(0, deadline - time.monotonic()))
            with self._lock:
                if self._order_observer_scope(expected_account) != scope:
                    return BrokerOpenOrderResult(status="SCOPE_CHANGED")
                if capture["status"] != "COMPLETE":
                    status = "TIMEOUT" if capture["status"] == "PARTIAL" else capture["status"]
                    return BrokerOpenOrderResult(status=status)
                return BrokerOpenOrderResult(
                    rows=tuple(_attach_status_quantities(row, capture["quantities"], capture["status_by_api"])
                               for row in capture["rows"].values()),
                    status="COMPLETE", account=expected_account,
                    completed_at=capture["completed_at"], scope_identity=scope)
        finally:
            with self._lock:
                self._all_order_capture = None

    def _order_observer_scope(self, account):
        if (self.readonly_enabled is not True or type(self.client_id) is not int
                or self.client_id <= 0 or type(self.clientId) is not int or self.clientId != self.client_id
                or not self._managed_accounts_event.is_set()
                or self._thread is None or not self._thread.is_alive()):
            return None
        return self.account_capital_scope(account)

    def _invalidate_position_queries(self, *, clear_account_scope=True):
        with self._lock:
            super()._invalidate_position_queries(clear_account_scope=clear_account_scope)
            capture = self._all_order_capture
            if capture is not None:
                capture["status"] = "SCOPE_CHANGED"
                capture["event"].set()

    def error(self, reqId, errorCode, errorString, *sdk_callback_tail):
        # The modern callback puts error time before the code. Since the
        # order stream has no request ID, any error other than farm notices
        # leaves the result incomplete.
        code = errorString if sdk_callback_tail else errorCode
        with self._lock:
            capture = self._all_order_capture
            if (capture is not None and capture["status"] in ("PARTIAL", "COMPLETE")
                    and code not in (2104, 2106, 2107, 2108, 2158)):
                capture["status"] = "ERROR"
                capture["event"].set()
        super().error(reqId, errorCode, errorString, *sdk_callback_tail)

    def orderStatus(self, orderId, status, filled, remaining, avgFillPrice,
                    permId, parentId, lastFillPrice, clientId, whyHeld, mktCapPrice=None):
        self._record_status_quantities(permId, orderId, clientId, parentId, status, filled, remaining)

    def orderStatusProtoBuf(self, message):
        if OrderStatus is None or type(message) is not OrderStatus:
            return
        # The SDK's scalar projection may substitute defaults for absent fields.
        # Only the raw message can attest the presence of zero or another value.
        values = [getattr(message, field) if message.HasField(field) else None
                  for field in ("orderId", "clientId", "parentId", "status", "filled", "remaining")]
        perm_id = message.permId if message.HasField("permId") else None
        self._record_status_quantities(perm_id, *values, wire_present=True)

    def _record_status_quantities(self, perm_id, order_id, client_id, parent_id, status,
                                  filled, remaining, *, wire_present=False):
        with self._lock:
            capture = self._all_order_capture
            if capture is None:
                self._all_order_unsolicited = True
                return
            if type(perm_id) is not int or not 0 < perm_id < UNSET_LONG:
                perm_id = None
            api_identity = _status_api_identity(order_id, client_id, parent_id)
            facts = (_status_quantities(order_id, client_id, parent_id, status, filled, remaining)
                     if api_identity is not None and capture["status"] == "PARTIAL" else None)
            if api_identity is not None:
                previous_id, previous_facts = capture["status_by_api"].get(api_identity, (perm_id, facts))
                # An unresolved callback can disprove working size through
                # its exact API identity. It can never attest a permanent ID.
                same_owner = perm_id is None or previous_id is None or perm_id == previous_id
                capture["status_by_api"][api_identity] = (
                    previous_id if previous_id is not None else perm_id,
                    facts if same_owner and facts == previous_facts else None,
                )
            if perm_id is None:
                return
            previous, raw_seen, scalar_seen = capture["quantities"].get(perm_id, (facts, False, False))
            # An identical replay is harmless. A disagreement stays unknown,
            # including when another callback follows the end marker. The SDK
            # normally emits a matching scalar callback after the raw message.
            capture["quantities"][perm_id] = (
                facts if facts == previous else None, raw_seen or wire_present, scalar_seen or not wire_present,
            )

    def openOrder(self, orderId, contract, order, orderState):
        with self._lock:
            capture = self._all_order_capture
            if capture is None:
                self._all_order_unsolicited = True
                return
            if capture["status"] == "COMPLETE":
                capture["status"] = "AMBIGUOUS_ORDER"
            if capture["status"] != "PARTIAL":
                return
            try:
                row = _open_order_row(orderId, contract, order, orderState)
                key = ("PERMANENT", row.perm_id) if row.perm_id else ("API", row.client_id, row.order_id)
                if row.account != capture["account"] or key in capture["rows"]:
                    raise ValueError
            except (AttributeError, InvalidOperation, TypeError, ValueError):
                capture["status"] = "AMBIGUOUS_ORDER"
                capture["event"].set()
                return
            capture["rows"][key] = row

    def openOrderEnd(self):
        with self._lock:
            capture = self._all_order_capture
            if capture is None:
                self._all_order_unsolicited = True
            elif capture["status"] == "COMPLETE":
                capture["status"] = "AMBIGUOUS_ORDER"
            elif capture["status"] == "PARTIAL":
                if time.monotonic() >= capture["deadline"]:
                    capture["status"] = "TIMEOUT"
                else:
                    capture["status"] = "COMPLETE"
                    capture["completed_at"] = datetime.now(timezone.utc)
                capture["event"].set()


def _status_api_identity(order_id, client_id, parent_id):
    identity = (order_id, client_id, parent_id)
    if (any(type(value) is not int or value in (common.UNSET_INTEGER, UNSET_LONG) for value in identity)
            or client_id < 0):
        return None
    return identity


def _status_quantities(order_id, client_id, parent_id, status, filled, remaining):
    if (type(status) is not str or not status.strip()
            or type(filled) is bool or type(remaining) is bool):
        return None
    try:
        filled = Decimal(str(filled))
        remaining = Decimal(str(remaining))
    except InvalidOperation:
        return None
    unset = getattr(common, "UNSET_DECIMAL", None)
    if any(not value.is_finite() or value < 0 or value == unset for value in (filled, remaining)):
        return None
    return _OrderStatusQuantities(order_id, client_id, parent_id, status.strip().upper(), filled, remaining)


def _attach_status_quantities(row, observations, api_observations):
    facts, raw_seen, scalar_seen = observations.get(row.perm_id, (None, False, False))
    api_identity = (row.order_id, row.client_id, row.parent_id)
    if (not (raw_seen and scalar_seen) or facts is None
            or api_observations.get(api_identity) != (row.perm_id, facts)
            or (facts.order_id, facts.client_id, facts.parent_id, facts.status)
            != (row.order_id, row.client_id, row.parent_id, row.status.strip().upper())):
        return row
    try:
        with localcontext() as context:
            context.prec = max(context.prec, len(row.total_quantity.as_tuple().digits))
            context.traps[Inexact] = True
            if facts.filled + facts.remaining != row.total_quantity:
                return row
    except DecimalException:
        return row
    return replace(row, filled_quantity=facts.filled, remaining_quantity=facts.remaining)


def _open_order_row(order_id, contract, order, state):
    ids = (order_id, order.clientId, order.permId, order.parentId, contract.conId)
    labels = (order.account, contract.symbol, order.action, order.orderType, state.status)
    # TWS can assign negative order IDs to manually bound orders.
    if (any(type(value) is not int or value in (common.UNSET_INTEGER, UNSET_LONG) for value in ids)
            or order.clientId < 0 or order.permId < 0 or contract.conId <= 0
            or any(type(value) is not str or not value.strip() for value in labels)
            or type(order.orderRef) is not str or type(order.totalQuantity) is bool):
        raise ValueError
    quantity = Decimal(str(order.totalQuantity))
    stop = order.auxPrice
    stop_price = None if stop in (None, UNSET_DOUBLE, 0) else Decimal(str(stop))
    if (not quantity.is_finite() or quantity <= 0 or quantity == getattr(common, "UNSET_DECIMAL", None)
            or (stop_price is not None and (not stop_price.is_finite() or stop_price <= 0))):
        raise ValueError
    return BrokerOpenOrderRow(
        account=order.account, con_id=contract.conId, symbol=contract.symbol, order_id=order_id,
        client_id=order.clientId, perm_id=order.permId, parent_id=order.parentId, order_ref=order.orderRef,
        action=order.action, order_type=order.orderType, status=state.status,
        total_quantity=quantity, stop_price=stop_price)
