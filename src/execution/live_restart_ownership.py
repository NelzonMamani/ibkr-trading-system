"""Read-only capture and reconciliation for one native LIVE restart case."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import math
from sqlite3 import Error as SQLiteError
import time

from src.adapters.brokers.ibkr.ibkr_client import ExecutionQueryResult, IbkrClient, ScopedExecution
from src.adapters.brokers.ibkr.open_order_observer import AccountOpenOrderObserver
from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
from src.core.acquisition import AcquisitionDeadlineExceeded, acquisition_deadline, checkpoint
from src.core.engines.trade_lifecycle_engine import TradeLifecycleEngine
from src.ibkr.open_order_snapshot import BrokerOpenOrderResult, BrokerOpenOrderRow
from src.ibkr.position_snapshot import BrokerPositionResult


_ROSS_STRATEGIES = {"RossMomentumStrategyV1", "ross_momentum"}
_NATIVE_STATE = "execution.native_orders.v1:LIVE"
_WORKING = {"SUBMITTED", "PRESUBMITTED"}


@dataclass(frozen=True)
class LiveRestartInspection:
    """Closing a match here confers no ownership on the running process."""

    status: str
    reason: str
    working_stop_quantity_verified: bool = False


@dataclass(frozen=True)
class _RestartBasis:
    owner: dict
    fills: tuple[dict, ...]
    quantity: int
    stop_price: Decimal
    stop_order_id: int
    stop_perm_id: int


class _Refusal(ValueError):
    pass


_EVIDENCE_ERRORS = (AttributeError, InvalidOperation, KeyError, OSError, RuntimeError,
                    SQLiteError, TypeError, ValueError, OverflowError)
_IDENTITY_MATCH = LiveRestartInspection(
    "IDENTITY_MATCH_INSPECTION_ONLY", "LIVE_DURABLE_ENTRY_AND_STOP_IDENTITY_MATCH")


def _require(condition, reason):
    if not condition:
        raise _Refusal(reason)


def _positive_id(value):
    if type(value) is int and value > 0:
        return value
    if type(value) is str and value.isascii() and value.isdecimal() and str(int(value)) == value:
        return int(value) or None
    return None


def _fresh(completed_at, now, max_age):
    return (isinstance(completed_at, datetime) and completed_at.utcoffset() is not None
            and 0 <= (now - completed_at).total_seconds() <= max_age)


def _unique_journal_object(pairs):
    fields = {}
    for key, value in pairs:
        _require(key not in fields, "LIVE_NATIVE_JOURNAL_DUPLICATE_KEY")
        fields[key] = value
    return fields


def _verified_committed_entry(durable, account, trading_day_for):
    states = durable["native_states"]
    _require(len(states) == 1, "LIVE_NATIVE_JOURNAL_UNAVAILABLE")
    state, = states
    _require(state["transition_id"] == _NATIVE_STATE, "LIVE_NATIVE_JOURNAL_SCOPE_INVALID")
    native = json.loads(state["reason"], object_pairs_hook=_unique_journal_object)
    _require(type(native["version"]) is int and native["version"] == 1
             and native["mode"] == "LIVE" and isinstance(native["orders"], dict),
             "LIVE_NATIVE_JOURNAL_SCOPE_INVALID")

    engine = TradeLifecycleEngine()
    history = engine._committed_accounting_from_reader(
        run_mode="LIVE", trading_day_for=trading_day_for, reader=lambda **_: durable)
    _require(history["required"] and history["available"], "LIVE_COMMITTED_ACCOUNTING_UNVERIFIED")
    _require(len(history["open_roots"]) == 1, "LIVE_SINGLE_OPEN_ROOT_REQUIRED")
    root = history["open_roots"][0]
    _require(root in history["verified_historical_roots"], "LIVE_COMMITTED_ENTRY_UNVERIFIED")
    trade, = (row for row in history["trades"] if row["lifecycle_trade_id"] == root)
    fills = [event for event in history["events"] if event["lifecycle_trade_id"] == root]
    _require(fills and all(event["event_type"] == "ENTRY_FILL" for event in fills),
             "LIVE_UNREDUCED_ENTRY_REQUIRED")
    owner = engine._native_identity(fills[0]["metadata"]["native_identity"])
    quantity = trade["quantity_open"]
    _require(owner["account"] == account and owner["strategy"] in _ROSS_STRATEGIES
             and owner["client_id"] > 0 and owner["con_id"] > 0
             and type(quantity) is int and quantity > 0, "LIVE_COMMITTED_ENTRY_OWNER_INVALID")

    orders = native["orders"]
    parent = orders[root]
    request = parent["request"]
    native_id = _positive_id(parent["broker_order_id"])
    witnesses = parent["canonical_feedback"]
    witnessed_ids = [exec_id for frame in witnesses for exec_id in frame["applied_execution_ids"]]
    _require(witnesses and len(witnessed_ids) == len(fills)
             and set(witnessed_ids) == {fill["execution_id"] for fill in fills}
             and all(engine._native_identity(frame["identity"]) == owner for frame in witnesses),
             "LIVE_COMMITTED_ENTRY_WITNESS_INVALID")
    _require(native_id == int(owner["native_order_id"]) and parent["mode"] == "LIVE"
             and parent["account"] == account and parent["symbol"] == owner["symbol"]
             and parent["side"] in {"LONG", "BUY"} and parent["status"] == "FILLED"
             and parent["terminal"] is True and parent["protection_confirmed"] is True
             and all(type(parent[key]) is int and parent[key] == owner[identity]
                     for key, identity in (("security_id", "con_id"), ("native_client_id", "client_id"),
                                           ("native_connection_epoch", "connection_epoch")))
             and type(parent["filled"]) is int and parent["filled"] == quantity
             and type(parent["requested"]) is int and parent["requested"] == quantity
             and request["client_order_id"] == root and request["direction"] in {"LONG", "BUY"}
             and request["strategy_name"] == owner["strategy"] and request["symbol"] == owner["symbol"]
             and type(request["quantity"]) is int and request["quantity"] == quantity
             and request["relationship_context"] is None and not request.get("selected_stop_units")
             and parent.get("protection_parent_order_id") is None
             and parent.get("protection_trade_id", root) == root,
             "LIVE_RETAINED_ENTRY_CONFLICT")
    return orders, parent, owner, trade, fills


def _retained_stop(orders, parent, owner, quantity):
    root = owner["root_order_id"]
    open_orders = [(key, order) for key, order in orders.items() if order["terminal"] is not True]
    _require(len(open_orders) == 1, "LIVE_SINGLE_RETAINED_STOP_REQUIRED")
    stop_id, stop = open_orders[0]
    request = stop["request"]
    native_id = _positive_id(stop["broker_order_id"])
    perm_id = stop.get("broker_perm_id")
    _require(type(perm_id) is int and 0 < perm_id < 2**63 - 1, "LIVE_RETAINED_STOP_PERM_ID_UNAVAILABLE")
    # Retaining the initial stop consumes its pending identity. A second
    # unresolved witness cannot corroborate an already confirmed child.
    _require("pending_initial_stop_identity" not in parent and "pending_initial_stop_identity" not in stop,
             "LIVE_RETAINED_ORDER_UNCERTAIN")
    # Older standalone stop records inherit the entry binding. Any explicit
    # child values must agree with the original session, not the new observer.
    for field in ("security_id", "native_client_id", "native_connection_epoch"):
        if field in stop:
            _require(type(stop[field]) is int and stop[field] == parent[field], "LIVE_RETAINED_STOP_CONFLICT")
    # _retain_native_selected_stops copies these optional fields from the
    # entry. Absent on both sides is compatible with older retained orders.
    for field in ("setup_family_id", "trigger_id", "target_model", "trader_type"):
        expected = parent["request"].get(field)
        _require((expected is None or (type(expected) is str and expected.strip()))
                 and request.get(field) == expected, "LIVE_RETAINED_STOP_CONFLICT")
    _require(native_id is not None and native_id != int(owner["native_order_id"])
             and stop_id == f"{root}:stop:{native_id}" and request["client_order_id"] == stop_id
             and stop["mode"] == "LIVE" and stop["account"] == owner["account"]
             and stop["symbol"] == owner["symbol"] and stop["side"] == "SELL"
             and stop["terminal"] is False and stop["status"] in _WORKING
             and type(parent["decision_id"]) is str and parent["decision_id"].strip()
             and stop["decision_id"] == parent["decision_id"]
             and request.get("selected_stop_units", False) is False
             and stop["protection_parent_order_id"] == root and stop["protection_trade_id"] == root
             and type(stop["filled"]) is int and stop["filled"] == 0
             and type(stop["requested"]) is int and stop["requested"] == quantity
             and request["direction"] == "SELL" and request["order_type"] == "STP"
             and request["symbol"] == owner["symbol"] and request["strategy_name"] == owner["strategy"]
             and type(request["quantity"]) is int and request["quantity"] == quantity
             and request["relationship_context"] is None and not stop.get("stop_price_revision"),
             "LIVE_RETAINED_STOP_CONFLICT")
    # The native writer reserves broker IDs across all retained orders,
    # including terminal records that no longer appear in the open snapshot.
    reserved_ids = {str(parent["broker_order_id"]), str(native_id)}
    _require(all(str(record.get("broker_order_id")) not in reserved_ids
                 for key, record in orders.items() if key not in (root, stop_id)),
             "LIVE_RETAINED_NATIVE_ID_CONFLICT")
    _require(all(not any(key in record for key in ("quarantine", "unresolved_update", "cached_update_in_progress"))
                 for record in orders.values()), "LIVE_RETAINED_ORDER_UNCERTAIN")
    return native_id, perm_id


def _verified_restart_basis(durable, account, trading_day_for):
    # The canonical accounting projection and retained orders use the same
    # existing read transaction. No lifecycle state is restored.
    orders, parent, owner, trade, fills = _verified_committed_entry(durable, account, trading_day_for)
    quantity = trade["quantity_open"]
    stop_id, perm_id = _retained_stop(orders, parent, owner, quantity)
    stop_price = Decimal(str(trade["stop_price"]))
    # Older retained entry requests can omit the price. Explicit evidence
    # must match the committed stop that will be checked against the broker.
    if "stop_loss_price" in parent["request"]:
        original = parent["request"]["stop_loss_price"]
        _require(type(original) in (int, float) and math.isfinite(original) and original > 0
                 and Decimal(str(original)) == stop_price, "LIVE_RETAINED_STOP_CONFLICT")
    return _RestartBasis(owner, tuple(fills), quantity, stop_price, stop_id, perm_id)


def _verify_entry_reobservation(executions, owner, fills, scope, now, max_age):
    native_id = int(owner["native_order_id"])
    _require(isinstance(executions, ExecutionQueryResult) and executions.status == "COMPLETE"
             and executions.completion_scope == "REQUEST_ONLY"
             and type(executions.request_id) is int and executions.request_id > 0
             and all(type(value) is int for value in (executions.client_id, executions.connection_epoch,
                                                       executions.order_id, executions.con_id))
             and executions.account == owner["account"] and executions.client_id == scope[0]
             and executions.connection_epoch == scope[1] and executions.order_id == native_id
             and executions.con_id == owner["con_id"] and executions.symbol == owner["symbol"]
             and executions.side == "BUY" and _fresh(executions.completed_at, now, max_age),
             "LIVE_ENTRY_EXECUTION_QUERY_UNVERIFIED")
    _require(all(isinstance(row, ScopedExecution) for row in executions.rows), "LIVE_ENTRY_EXECUTION_FACT_CONFLICT")
    observations = {row.exec_id: row for row in executions.rows}
    _require(len(observations) == len(executions.rows) == len(fills)
             and set(observations) == {event["execution_id"] for event in fills},
             "LIVE_ENTRY_EXECUTION_IDS_CONFLICT")
    cumulative, notional = 0, Decimal(0)
    for event in fills:
        row = observations[event["execution_id"]]
        cumulative += event["quantity"]
        price = Decimal(str(event["price"]))
        notional += price * event["quantity"]
        stamp = IbkrClient.normalize_native_execution_time(row.broker_time)
        _require(row.account == owner["account"] and row.client_id == owner["client_id"]
                 and row.order_id == native_id and row.con_id == owner["con_id"]
                 and row.symbol == owner["symbol"] and row.side == "BUY"
                 and all(type(value) is int for value in (row.client_id, row.order_id, row.con_id))
                 and all(isinstance(value, Decimal) and value.is_finite()
                         for value in (row.quantity, row.cumulative_quantity, row.price, row.average_price))
                 and row.quantity == event["quantity"] and row.cumulative_quantity == cumulative
                 and row.price == price and float(row.average_price) == float(notional / cumulative)
                 and stamp == IbkrClient.normalize_native_execution_time(event["timestamp"])
                 and stamp <= executions.completed_at, "LIVE_ENTRY_EXECUTION_FACT_CONFLICT")


def _valid_scope(scope):
    return (type(scope) is tuple and len(scope) == 3
            and all(type(value) is int and value >= 0 for value in scope) and scope[0] > 0)


def _require_account(account):
    _require(type(account) is str and bool(account) and account == account.strip(),
             "LIVE_INSPECTION_SCOPE_REQUIRED")


def _position_scope(position, account, now, max_age):
    _require(isinstance(position, BrokerPositionResult) and position.status == "COMPLETE"
             and position.account == account and _valid_scope(position.scope_identity)
             and _fresh(position.completed_at, now, max_age), "LIVE_POSITION_SNAPSHOT_UNVERIFIED")
    return position.scope_identity


def _verify_position(position, basis, scope):
    owner = basis.owner
    _require(scope[0] == owner["client_id"], "LIVE_OBSERVER_CLIENT_CONFLICT")
    _require(len(position.rows) == 1, "LIVE_SINGLE_POSITION_AND_STOP_REQUIRED")
    held, = position.rows
    _require(held.account == owner["account"] and held.symbol == held.contract.symbol == owner["symbol"]
             and held.contract.secType == "STK" and type(held.contract.conId) is int
             and held.contract.conId == owner["con_id"] and Decimal(str(held.position)) == basis.quantity,
             "LIVE_BROKER_POSITION_OWNERSHIP_CONFLICT")


def _verify_open_order(open_orders, basis, scope, now, max_age):
    owner = basis.owner
    _require(type(open_orders) is BrokerOpenOrderResult and open_orders.status == "COMPLETE"
             and open_orders.account == owner["account"] and _valid_scope(open_orders.scope_identity)
             and open_orders.scope_identity == scope and type(open_orders.rows) is tuple
             and all(type(row) is BrokerOpenOrderRow for row in open_orders.rows)
             and _fresh(open_orders.completed_at, now, max_age), "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED")
    _require(len(open_orders.rows) == 1, "LIVE_SINGLE_POSITION_AND_STOP_REQUIRED")
    stop, = open_orders.rows
    _require(stop.account == owner["account"] and stop.symbol == owner["symbol"]
             and all(type(value) is int for value in (stop.con_id, stop.client_id, stop.order_id,
                                                       stop.perm_id, stop.parent_id))
             and stop.con_id == owner["con_id"] and stop.client_id == owner["client_id"]
             and stop.order_id == basis.stop_order_id and stop.perm_id == basis.stop_perm_id
             and stop.parent_id == int(owner["native_order_id"])
             and stop.order_ref == "PROTECT|" + owner["root_order_id"]
             and stop.action == "SELL" and stop.order_type == "STP" and stop.status.upper() in _WORKING
             and isinstance(stop.total_quantity, Decimal) and stop.total_quantity == basis.quantity
             and isinstance(stop.stop_price, Decimal) and stop.stop_price == basis.stop_price,
             "LIVE_BROKER_STOP_OWNERSHIP_CONFLICT")
    if stop.filled_quantity is None and stop.remaining_quantity is None:
        return False
    _require(type(stop.filled_quantity) is Decimal and type(stop.remaining_quantity) is Decimal
             and stop.filled_quantity == 0 and stop.remaining_quantity == basis.quantity,
             "LIVE_WORKING_STOP_QUANTITY_CONFLICT")
    return True


def inspect_live_restart_ownership(
    storage, *, expected_account: str, position: BrokerPositionResult,
    open_orders: BrokerOpenOrderResult, entry_executions: ExecutionQueryResult, now: datetime,
    trading_day_for=None,
) -> LiveRestartInspection:
    """Inspect an already captured single long and original stop.

    Use captures from one quiescent read-only session with the retained nonzero
    client ID. The inspection matches the durable fills and the loaded stop.
    It neither establishes lifetime broker coverage nor grants authority to
    adopt or mutate. Known working stop quantity must cover the held shares.
    """
    try:
        _require_account(expected_account)
        _require(isinstance(now, datetime) and now.utcoffset() is not None, "LIVE_INSPECTION_SCOPE_REQUIRED")
        max_age = get_ibkr_snapshot_max_age_seconds()
        scope = _position_scope(position, expected_account, now, max_age)
        durable = storage.fetch_committed_lifecycle_accounting(run_mode="LIVE")
        basis = _verified_restart_basis(durable, expected_account, trading_day_for)
        _verify_position(position, basis, scope)
        working_quantity = _verify_open_order(open_orders, basis, scope, now, max_age)
        _verify_entry_reobservation(entry_executions, basis.owner, basis.fills, scope, now, max_age)
    except _Refusal as exc:
        return LiveRestartInspection("REFUSED", str(exc))
    except _EVIDENCE_ERRORS:
        return LiveRestartInspection("REFUSED", "LIVE_INSPECTION_EVIDENCE_INVALID")
    return replace(_IDENTITY_MATCH, working_stop_quantity_verified=working_quantity)


def capture_live_restart_ownership(
    storage, *, observer: AccountOpenOrderObserver, expected_account: str,
    timeout_seconds: float | None = None, trading_day_for=None,
) -> LiveRestartInspection:
    """Collect all three snapshots in order from one dedicated read-only client.

    The caller owns the connected observer exclusively for this attempt and
    keeps the account quiescent. The observer's existing nonbinding all-order
    request is single use. This function does not connect or adopt positions,
    and uses the same bounded inspection contract as the offline comparison.
    """
    try:
        _require_account(expected_account)
        _require(type(observer) is AccountOpenOrderObserver and observer.readonly_enabled is True,
                 "LIVE_DEDICATED_OBSERVER_REQUIRED")
        scope = observer._order_observer_scope(expected_account)
        _require(_valid_scope(scope), "LIVE_OBSERVER_SCOPE_UNAVAILABLE")
        max_age = get_ibkr_snapshot_max_age_seconds()
        timeout = observer.snapshot_timeout_seconds if timeout_seconds is None else timeout_seconds
        _require(type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0 and max_age > 0,
                 "LIVE_CAPTURE_TIMEOUT_INVALID")

        def require_same_observer():
            checkpoint()
            _require(observer._order_observer_scope(expected_account) == scope, "LIVE_OBSERVER_SCOPE_CHANGED")

        with acquisition_deadline(time.monotonic() + min(timeout, max_age)):
            durable = storage.fetch_committed_lifecycle_accounting(run_mode="LIVE")
            basis = _verified_restart_basis(durable, expected_account, trading_day_for)
            owner = basis.owner
            _require(scope[0] == owner["client_id"], "LIVE_OBSERVER_CLIENT_CONFLICT")

            started_at = datetime.now(timezone.utc)
            require_same_observer()
            position = observer.position_snapshot()
            require_same_observer()
            current_scope = _position_scope(position, expected_account, datetime.now(timezone.utc), max_age)
            _require(current_scope == scope and position.completed_at >= started_at,
                     "LIVE_POSITION_SNAPSHOT_UNVERIFIED")
            _verify_position(position, basis, scope)

            started_at = datetime.now(timezone.utc)
            open_orders = observer.account_open_order_snapshot(expected_account=expected_account)
            require_same_observer()
            working_quantity = _verify_open_order(open_orders, basis, scope, datetime.now(timezone.utc), max_age)
            _require(open_orders.completed_at >= started_at, "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED")

            started_at = datetime.now(timezone.utc)
            executions = observer.execution_snapshot(
                account=expected_account, order_id=int(owner["native_order_id"]),
                con_id=owner["con_id"], symbol=owner["symbol"], side="BUY")
            require_same_observer()
            now = datetime.now(timezone.utc)
            _verify_entry_reobservation(executions, owner, basis.fills, scope, now, max_age)
            _require(executions.completed_at >= started_at, "LIVE_ENTRY_EXECUTION_QUERY_UNVERIFIED")

            checkpoint()
            _require(storage.fetch_committed_lifecycle_accounting(run_mode="LIVE") == durable,
                     "LIVE_COMMITTED_JOURNAL_CHANGED_DURING_CAPTURE")
            require_same_observer()
            now = datetime.now(timezone.utc)
            _require(all(_fresh(result.completed_at, now, max_age) for result in (position, open_orders, executions)),
                     "LIVE_CAPTURE_EVIDENCE_STALE")
    except _Refusal as exc:
        return LiveRestartInspection("REFUSED", str(exc))
    except AcquisitionDeadlineExceeded:
        return LiveRestartInspection("REFUSED", "LIVE_CAPTURE_DEADLINE_REACHED")
    except _EVIDENCE_ERRORS:
        return LiveRestartInspection("REFUSED", "LIVE_INSPECTION_EVIDENCE_INVALID")
    return replace(_IDENTITY_MATCH, working_stop_quantity_verified=working_quantity)
