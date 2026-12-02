"""Read-only reconciliation of an already captured native LIVE restart case."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from sqlite3 import Error as SQLiteError

from src.adapters.brokers.ibkr.ibkr_client import ExecutionQueryResult, IbkrClient, ScopedExecution
from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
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


class _Refusal(ValueError):
    pass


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


def _verified_committed_entry(storage, account, trading_day_for):
    # The accounting projection and its retained orders must come from the
    # same existing read transaction. Never recover a TradeLifecycleEngine.
    durable = storage.fetch_committed_lifecycle_accounting(run_mode="LIVE")
    states = durable["native_states"]
    _require(len(states) == 1, "LIVE_NATIVE_JOURNAL_UNAVAILABLE")
    state, = states
    _require(state["transition_id"] == _NATIVE_STATE, "LIVE_NATIVE_JOURNAL_SCOPE_INVALID")
    native = json.loads(state["reason"])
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
    _require(type(perm_id) is int and perm_id > 0, "LIVE_RETAINED_STOP_PERM_ID_UNAVAILABLE")
    _require(native_id is not None and native_id != int(owner["native_order_id"])
             and stop_id == f"{root}:stop:{native_id}" and request["client_order_id"] == stop_id
             and stop["mode"] == "LIVE" and stop["account"] == owner["account"]
             and stop["symbol"] == owner["symbol"] and stop["side"] == "SELL"
             and stop["terminal"] is False and stop["status"] in _WORKING
             and stop["decision_id"] == parent["decision_id"] and bool(parent["decision_id"])
             and stop["protection_parent_order_id"] == root and stop["protection_trade_id"] == root
             and type(stop["filled"]) is int and stop["filled"] == 0
             and type(stop["requested"]) is int and stop["requested"] == quantity
             and request["direction"] == "SELL" and request["order_type"] == "STP"
             and request["symbol"] == owner["symbol"] and request["strategy_name"] == owner["strategy"]
             and type(request["quantity"]) is int and request["quantity"] == quantity
             and request["relationship_context"] is None and not stop.get("stop_price_revision"),
             "LIVE_RETAINED_STOP_CONFLICT")
    _require(all(not any(key in record for key in ("quarantine", "unresolved_update", "cached_update_in_progress"))
                 for record in orders.values()), "LIVE_RETAINED_ORDER_UNCERTAIN")
    return native_id, perm_id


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


def inspect_live_restart_ownership(
    storage, *, expected_account: str, position: BrokerPositionResult,
    open_orders: BrokerOpenOrderResult, entry_executions: ExecutionQueryResult, now: datetime,
    trading_day_for=None,
) -> LiveRestartInspection:
    """Compare a single fully filled Ross long and one original stop.

    The caller supplies captures from one quiescent read-only session with the
    retained nonzero client ID. A match identifies the durable fills and the
    loaded stop order. Account activity outside the scoped execution query,
    live remaining quantity and permission to adopt or mutate are outside
    this inspection.
    """
    try:
        _require(isinstance(now, datetime) and now.utcoffset() is not None
                 and isinstance(expected_account, str) and bool(expected_account)
                 and expected_account == expected_account.strip(), "LIVE_INSPECTION_SCOPE_REQUIRED")
        max_age = get_ibkr_snapshot_max_age_seconds()
        _require(isinstance(position, BrokerPositionResult), "LIVE_POSITION_SNAPSHOT_UNVERIFIED")
        scope = position.scope_identity
        _require(position.status == "COMPLETE" and position.account == expected_account
                 and isinstance(scope, tuple) and len(scope) == 3
                 and all(type(value) is int and value >= 0 for value in scope) and scope[0] > 0
                 and _fresh(position.completed_at, now, max_age), "LIVE_POSITION_SNAPSHOT_UNVERIFIED")
        _require(type(open_orders) is BrokerOpenOrderResult, "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED")
        order_scope = open_orders.scope_identity
        _require(open_orders.status == "COMPLETE" and open_orders.account == expected_account
                 and isinstance(open_orders.rows, tuple)
                 and all(type(row) is BrokerOpenOrderRow for row in open_orders.rows)
                 and isinstance(order_scope, tuple) and all(type(value) is int for value in order_scope)
                 and order_scope == scope and _fresh(open_orders.completed_at, now, max_age),
                 "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED")
        _require(len(position.rows) == len(open_orders.rows) == 1, "LIVE_SINGLE_POSITION_AND_STOP_REQUIRED")

        orders, parent, owner, trade, fills = _verified_committed_entry(storage, expected_account, trading_day_for)
        quantity = trade["quantity_open"]
        _require(scope[0] == owner["client_id"], "LIVE_OBSERVER_CLIENT_CONFLICT")
        held, = position.rows
        _require(held.account == expected_account and held.symbol == held.contract.symbol == owner["symbol"]
                 and held.contract.secType == "STK" and type(held.contract.conId) is int
                 and held.contract.conId == owner["con_id"]
                 and Decimal(str(held.position)) == quantity,
                 "LIVE_BROKER_POSITION_OWNERSHIP_CONFLICT")

        stop_id, stop_perm_id = _retained_stop(orders, parent, owner, quantity)
        stop, = open_orders.rows
        _require(stop.account == expected_account and stop.symbol == owner["symbol"]
                 and all(type(value) is int for value in (stop.con_id, stop.client_id, stop.order_id, stop.perm_id,
                                                           stop.parent_id))
                 and stop.con_id == owner["con_id"] and stop.client_id == owner["client_id"]
                 and stop.order_id == stop_id and stop.perm_id == stop_perm_id
                 and stop.parent_id == int(owner["native_order_id"])
                 and stop.order_ref == "PROTECT|" + owner["root_order_id"]
                 and stop.action == "SELL" and stop.order_type == "STP" and stop.status.upper() in _WORKING
                 and isinstance(stop.total_quantity, Decimal) and stop.total_quantity == quantity
                 and isinstance(stop.stop_price, Decimal) and stop.stop_price == Decimal(str(trade["stop_price"])),
                 "LIVE_BROKER_STOP_OWNERSHIP_CONFLICT")
        _verify_entry_reobservation(entry_executions, owner, fills, scope, now, max_age)
    except _Refusal as exc:
        return LiveRestartInspection("REFUSED", str(exc))
    except (AttributeError, InvalidOperation, KeyError, OSError, RuntimeError, SQLiteError, TypeError, ValueError,
            OverflowError):
        return LiveRestartInspection("REFUSED", "LIVE_INSPECTION_EVIDENCE_INVALID")
    return LiveRestartInspection("IDENTITY_MATCH_INSPECTION_ONLY", "LIVE_DURABLE_ENTRY_AND_STOP_IDENTITY_MATCH")
