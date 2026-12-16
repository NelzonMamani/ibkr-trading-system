from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import socket
from sqlite3 import OperationalError
from types import SimpleNamespace

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract
from ibapi.execution import Execution
from ibapi.order import Order
from ibapi.order_state import OrderState

from src.adapters.brokers.ibkr.ibkr_client import ExecutionQueryResult, IbkrClient, ScopedExecution
from src.adapters.brokers.ibkr import open_order_observer
from src.config.config_resolver import set_config_overrides
from src.core.acquisition import bounded_timeout
from src.core.engines.trade_lifecycle_engine import LifecycleEvent, TradeLifecycleEngine
from src.execution.live_restart_ownership import (
    LiveRestartInspection,
    capture_live_restart_ownership,
    inspect_live_restart_ownership,
)
from src.ibkr.open_order_snapshot import BrokerOpenOrderResult, BrokerOpenOrderRow
from src.ibkr.position_snapshot import BrokerPositionResult
from src.storage.sqlite_store import SQLiteStore
from src.storage.storage_engine import StorageEngine


_ACCOUNT = "U10001"
_ROOT = "synthetic-ross-entry"
_STOP = f"{_ROOT}:stop:102"
_STRATEGY = "RossMomentumStrategyV1"
_NOW = datetime(2026, 11, 30, 15, 1, tzinfo=timezone.utc)
_FILLED_AT = _NOW - timedelta(minutes=1)
_COMPLETED_AT = _NOW - timedelta(seconds=2)
_SCOPE = (71, 8, 2)
_NATIVE_STATE = "execution.native_orders.v1:LIVE"


@pytest.fixture
def live_restart_case(isolated_runtime_schema, monkeypatch, request):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Restart inspection must never create a client or open a socket")

    set_config_overrides(dict(RUN_MODE="LIVE", RUN_MODE_EFFECTIVE="LIVE", PERSISTENCE_ENABLED=True,
                              PERSISTENCE_SQLITE_PATH=str(isolated_runtime_schema), PERSISTENCE_BACKEND="sqlite",
                              PERSIST_FLUSH_EACH_CYCLE=True, IBKR_SNAPSHOT_MAX_AGE_SECONDS=15))

    original = StorageEngine()
    try:
        engine = TradeLifecycleEngine(original)
        owner = dict(root_order_id=_ROOT, account=_ACCOUNT, strategy=_STRATEGY, native_order_id="101",
                     client_id=71, connection_epoch=3, con_id=123, symbol="JPM", side="LONG")
        event = LifecycleEvent("entry-committed", _ROOT, "JPM", "LONG", "ENTRY_FILL", 1, 10.5,
                               _FILLED_AT.isoformat(), order_id="101", execution_id="fixture-execution",
                               source="native_cached_fill", metadata={"feedback_id": "fixture-feedback"})
        assert engine.apply_event(event, strategy_name=_STRATEGY, stop_price=10., strict=True,
                                  native_identity=owner, expected_quantity=0).quantity_open == 1
        engine.complete_native_feedback("fixture-feedback")

        def request(client_order_id, direction, order_type):
            return dict(client_order_id=client_order_id, direction=direction, order_type=order_type,
                        symbol="JPM", strategy_name=_STRATEGY, quantity=1, relationship_context=None)

        order_common = dict(decision_id="fixture-approved", account=_ACCOUNT, mode="LIVE", symbol="JPM",
                            requested=1)
        entry = dict(order_common, request=request(_ROOT, "BUY", "LMT"), side="BUY", terminal=True,
                     status="FILLED", filled=1, protection_confirmed=True, broker_order_id="101",
                     security_id=123, native_client_id=71, native_connection_epoch=3,
                     canonical_feedback=[dict(identity=owner, applied_execution_ids=["fixture-execution"],
                                              state="COMPLETE", accounting_complete=True)])
        stop = dict(order_common, request=request(_STOP, "SELL", "STP"), side="SELL", terminal=False,
                    status="SUBMITTED", filled=0, broker_order_id="102", broker_perm_id=9031,
                    protection_parent_order_id=_ROOT, protection_trade_id=_ROOT)
        journal = dict(version=1, mode="LIVE", orders={_ROOT: entry, _STOP: stop})
        original.store_execution_order_state(_NATIVE_STATE, journal, expected=None)
    finally:
        original.shutdown()
        set_config_overrides(None)

    contract = SimpleNamespace(symbol="JPM", conId=123, secType="STK")
    position = BrokerPositionResult(
        (SimpleNamespace(account=_ACCOUNT, symbol="JPM", contract=contract, position=Decimal("1")),),
        "COMPLETE", _ACCOUNT, _COMPLETED_AT, _SCOPE)
    order = BrokerOpenOrderRow(account=_ACCOUNT, symbol="JPM", con_id=123, order_id=102, client_id=71,
                              perm_id=9031, parent_id=101, order_ref=f"PROTECT|{_ROOT}", action="SELL",
                              order_type="STP", status="Submitted", total_quantity=Decimal("1"),
                              stop_price=Decimal("10.0"))
    orders = BrokerOpenOrderResult((order,), "COMPLETE", _ACCOUNT, _COMPLETED_AT, _SCOPE)
    execution = ScopedExecution("fixture-execution", 101, 123, "JPM", _ACCOUNT, 71, "BUY", Decimal("1"),
                               Decimal("10.5"), Decimal("1"), Decimal("10.5"), _FILLED_AT.isoformat())
    executions = ExecutionQueryResult("COMPLETE", 75, _SCOPE[1], _ACCOUNT, _SCOPE[0], 101, 123, "JPM", "BUY",
                                      (execution,), _COMPLETED_AT)
    monkeypatch.setattr(socket, "socket", forbidden)
    if getattr(request, "param", False):
        observer = open_order_observer.AccountOpenOrderObserver("127.0.0.1", 7496, _SCOPE[0], 1)
        observer.connState = EClient.CONNECTED
        observer.conn = SimpleNamespace(isConnected=lambda: True)
        observer.clientId = observer.client_id
        observer._thread = SimpleNamespace(is_alive=lambda: True)
        observer._position_transport_available = True
        observer._position_connection_epoch = _SCOPE[1]
        observer._managed_accounts_generation = _SCOPE[2] - 1
        observer.managedAccounts(_ACCOUNT)
        monkeypatch.setattr(open_order_observer, "datetime", SimpleNamespace(now=lambda _: _COMPLETED_AT))

        def reply(client):
            contract = Contract()
            contract.conId, contract.symbol = order.con_id, order.symbol
            native_order = Order()
            native_order.account, native_order.clientId = order.account, order.client_id
            native_order.parentId, native_order.permId, native_order.orderRef = order.parent_id, order.perm_id, order.order_ref
            native_order.action, native_order.orderType = order.action, order.order_type
            native_order.totalQuantity, native_order.auxPrice = order.total_quantity, float(order.stop_price)
            state = OrderState()
            state.status = order.status
            client.openOrder(order.order_id, contract, native_order, state)
            client.openOrderEnd()

        monkeypatch.setattr(EClient, "reqAllOpenOrders", reply)
        orders = observer.account_open_order_snapshot(expected_account=_ACCOUNT)

    store = SQLiteStore(str(isolated_runtime_schema))
    try:
        store.connection.execute("PRAGMA query_only = ON")
        monkeypatch.setattr(IbkrClient, "__init__", forbidden)
        yield store, journal, dict(expected_account=_ACCOUNT, position=position, open_orders=orders,
                                   entry_executions=executions, now=_NOW)
    finally:
        store.close()


@pytest.mark.parametrize("live_restart_case", [False, True], indirect=True, ids=["typed-snapshot", "observer-callbacks"])
def test_cold_live_restart_matches_exact_entry_and_stop_without_recovery(live_restart_case, monkeypatch):
    store, _, evidence = live_restart_case
    before = store.fetch_committed_lifecycle_accounting(run_mode="LIVE")
    changes = store.connection.total_changes
    reads = []
    read = store.fetch_committed_lifecycle_accounting

    def counted(*, run_mode):
        reads.append(run_mode)
        return read(run_mode=run_mode)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Historical inspection must not restore runtime or broker authority")

    monkeypatch.setattr(store, "fetch_committed_lifecycle_accounting", counted)
    monkeypatch.setattr(TradeLifecycleEngine, "recover_open_state", forbidden)

    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection(
        "IDENTITY_MATCH_INSPECTION_ONLY", "LIVE_DURABLE_ENTRY_AND_STOP_IDENTITY_MATCH")
    assert reads == ["LIVE"]
    assert store.connection.total_changes == changes
    assert read(run_mode="LIVE") == before
    assert not store.connection.in_transaction


@pytest.mark.parametrize("field, value, reason", [
    ("status", "TIMEOUT", "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED"),
    ("account", "U20002", "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED"),
    ("scope_identity", (71, 7, 2), "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED"),
    ("completed_at", _NOW - timedelta(minutes=1), "LIVE_ALL_ORDER_SNAPSHOT_UNVERIFIED"),
])
def test_live_restart_refuses_incomplete_or_foreign_order_snapshot(live_restart_case, field, value, reason):
    store, _, evidence = live_restart_case
    evidence["open_orders"] = replace(evidence["open_orders"], **{field: value})
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection("REFUSED", reason)


@pytest.mark.parametrize(("filled", "remaining", "matched"), [
    (Decimal("0"), Decimal("1"), True),
    (Decimal("0.25"), Decimal("0.75"), False),
    (Decimal("1"), Decimal("0"), False),
    (None, Decimal("1"), False),
])
def test_live_restart_checks_reported_working_stop_coverage(live_restart_case, filled, remaining, matched):
    store, _, evidence = live_restart_case
    orders = evidence["open_orders"]
    stop, = orders.rows
    evidence["open_orders"] = replace(
        orders, rows=(replace(stop, filled_quantity=filled, remaining_quantity=remaining),))
    verdict = inspect_live_restart_ownership(store, **evidence)
    if matched:
        assert verdict.status == "IDENTITY_MATCH_INSPECTION_ONLY"
        assert verdict.working_stop_quantity_verified
    else:
        assert verdict == LiveRestartInspection("REFUSED", "LIVE_WORKING_STOP_QUANTITY_CONFLICT")


@pytest.mark.parametrize("field,value", [
    ("account", "U20002"), ("con_id", 124), ("perm_id", 9032), ("client_id", 0), ("order_id", 103),
    ("perm_id", Decimal("9031")), ("total_quantity", True),
    ("parent_id", 104), ("action", "BUY"), ("order_type", "LMT"), ("status", "Filled"),
    ("order_ref", "manual"), ("total_quantity", Decimal("1.01")), ("stop_price", Decimal("9.99")),
])
def test_live_restart_denies_same_symbol_when_stop_facts_disagree(live_restart_case, field, value):
    store, _, evidence = live_restart_case
    orders = evidence["open_orders"]
    evidence["open_orders"] = replace(orders, rows=(replace(orders.rows[0], **{field: value}),))
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection(
        "REFUSED", "LIVE_BROKER_STOP_OWNERSHIP_CONFLICT")


@pytest.mark.parametrize("case", ["wrong-account", "wrong-contract", "mixed-quantity", "more-holdings", "more-orders"])
def test_live_restart_leaves_unowned_or_ambiguous_inventory_unreleased(live_restart_case, case):
    store, _, evidence = live_restart_case
    position = evidence["position"].rows[0]
    if case == "wrong-account":
        position.account = "U20002"
    elif case == "wrong-contract":
        position.contract.conId = 124
    elif case == "mixed-quantity":
        position.position = Decimal("1.00001")
    elif case == "more-holdings":
        evidence["position"] = replace(evidence["position"], rows=(position, deepcopy(position)))
    else:
        orders = evidence["open_orders"]
        evidence["open_orders"] = replace(orders, rows=orders.rows * 2)
    reason = ("LIVE_SINGLE_POSITION_AND_STOP_REQUIRED" if case.startswith("more-")
              else "LIVE_BROKER_POSITION_OWNERSHIP_CONFLICT")
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection("REFUSED", reason)


@pytest.mark.parametrize("case,reason", [
    ("no-match", "LIVE_ENTRY_EXECUTION_IDS_CONFLICT"),
    ("duplicate", "LIVE_ENTRY_EXECUTION_IDS_CONFLICT"),
    ("same-id-wrong-order", "LIVE_ENTRY_EXECUTION_FACT_CONFLICT"),
    ("same-id-wrong-shares", "LIVE_ENTRY_EXECUTION_FACT_CONFLICT"),
    ("same-id-wrong-average", "LIVE_ENTRY_EXECUTION_FACT_CONFLICT"),
    ("wrong-epoch", "LIVE_ENTRY_EXECUTION_QUERY_UNVERIFIED"),
])
def test_live_restart_requires_current_positive_reobservation_of_committed_fills(live_restart_case, case, reason):
    store, _, evidence = live_restart_case
    result = evidence["entry_executions"]
    fill = result.rows[0]
    if case == "no-match":
        result = replace(result, rows=())
    elif case == "duplicate":
        result = replace(result, rows=(fill, fill))
    elif case == "same-id-wrong-order":
        result = replace(result, rows=(replace(fill, order_id=103),))
    elif case == "same-id-wrong-shares":
        result = replace(result, rows=(replace(fill, quantity=Decimal("0.9")),))
    elif case == "same-id-wrong-average":
        result = replace(result, rows=(replace(fill, average_price=Decimal("10.51")),))
    else:
        result = replace(result, connection_epoch=7)
    evidence["entry_executions"] = result
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection("REFUSED", reason)


@pytest.mark.parametrize("case,reason", [
    ("missing-stop-perm-id", "LIVE_RETAINED_STOP_PERM_ID_UNAVAILABLE"),
    ("incomplete-committed-witness", "LIVE_COMMITTED_ACCOUNTING_UNVERIFIED"),
    ("quarantine", "LIVE_RETAINED_ORDER_UNCERTAIN"),
])
def test_live_restart_denies_incomplete_committed_ownership(live_restart_case, case, reason):
    store, original, evidence = live_restart_case
    damaged = deepcopy(original)
    entries = damaged["orders"]
    if case == "missing-stop-perm-id":
        del entries[_STOP]["broker_perm_id"]
    elif case == "incomplete-committed-witness":
        entries[_ROOT]["canonical_feedback"][0]["state"] = "UNCERTAIN"
    else:
        entries[_STOP]["quarantine"] = "CALLBACK_PROCESSING_UNRESOLVED"
    store.connection.execute("PRAGMA query_only = OFF")
    run_id = store.connection.execute("SELECT run_id FROM runs").fetchone()[0]
    store.store_execution_order_state(_NATIVE_STATE, damaged, expected=original, run_id=run_id)
    store.connection.execute("PRAGMA query_only = ON")
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection("REFUSED", reason)


def test_live_restart_fails_closed_when_store_read_unavailable(live_restart_case, monkeypatch):
    store, _, evidence = live_restart_case

    def unavailable(*, run_mode):
        raise OperationalError("Private storage error")

    monkeypatch.setattr(store, "fetch_committed_lifecycle_accounting", unavailable)
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection(
        "REFUSED", "LIVE_INSPECTION_EVIDENCE_INVALID")


@pytest.fixture
def restart_observer():
    observer = open_order_observer.AccountOpenOrderObserver("127.0.0.1", 7496, _SCOPE[0], 5)
    observer.connState = EClient.CONNECTED
    observer.conn = SimpleNamespace(isConnected=lambda: True)
    observer.clientId = observer.client_id
    observer._thread = SimpleNamespace(is_alive=lambda: True)
    observer._position_transport_available = True
    observer._position_connection_epoch = _SCOPE[1]
    observer._managed_accounts_generation = _SCOPE[2] - 1
    observer.managedAccounts(_ACCOUNT)
    return observer


@pytest.fixture
def live_restart_capture_case(restart_observer, live_restart_case, monkeypatch, request):
    store, _, _ = live_restart_case
    observer = restart_observer
    case = getattr(request, "param", "normal")
    sent = []

    def note(kind):
        sent.append(kind)
        assert 0 <= bounded_timeout(5) < 1

    contract = Contract()
    contract.conId, contract.symbol, contract.secType = 123, "JPM", "STK"

    def positions_reply(req_id, account, model_code):
        assert (account, model_code) == (_ACCOUNT, "")
        note("positions")
        if case == "timeout":
            return
        observer.positionMulti(req_id, account, model_code, contract, Decimal("2" if case == "foreign" else "1"), 10.5)
        observer.positionMultiEnd(req_id)

    def orders_reply(client):
        assert client is observer
        note("orders")
        stop = Order()
        stop.action, stop.orderType, stop.auxPrice, stop.totalQuantity = "SELL", "STP", 10., Decimal("1")
        stop.clientId, stop.parentId, stop.permId = _SCOPE[0], 101, 9032 if case == "wrong_stop" else 9031
        stop.account, stop.orderRef = _ACCOUNT, f"PROTECT|{_ROOT}"
        state = OrderState()
        state.status = "Submitted"
        observer.openOrder(102, contract, stop, state)
        observer.openOrderEnd()
        if case == "generation_change":
            observer.managedAccounts("U20002")
            observer.managedAccounts(_ACCOUNT)

    def execution_reply(req_id, request_filter):
        note("execution")
        assert (request_filter.clientId, request_filter.acctCode, request_filter.symbol) == (_SCOPE[0], _ACCOUNT, "JPM")
        execution = Execution()
        execution.orderId, execution.clientId, execution.acctNumber = 101, _SCOPE[0], _ACCOUNT
        execution.side, execution.time, execution.execId = "BOT", _FILLED_AT.isoformat(), "fixture-execution"
        execution.shares, execution.cumQty, execution.price, execution.avgPrice = Decimal("1"), Decimal("1"), 10.5, 10.5
        observer.execDetails(req_id, contract, execution)
        observer.execDetailsEnd(req_id)

    monkeypatch.setattr(observer, "reqPositionsMulti", positions_reply)
    monkeypatch.setattr(observer, "cancelPositionsMulti", lambda _: sent.append("retire_positions"))
    monkeypatch.setattr(EClient, "reqAllOpenOrders", orders_reply)
    monkeypatch.setattr(observer, "reqExecutions", execution_reply)
    monkeypatch.setattr(observer, "serverVersion", lambda: 180)
    return store, observer, sent


def test_restart_capture_uses_one_observer_and_existing_read_only_queries(live_restart_capture_case, monkeypatch):
    store, observer, sent = live_restart_capture_case
    read = store.fetch_committed_lifecycle_accounting
    durable = read(run_mode="LIVE")
    changes = store.connection.total_changes

    def mark_read(*, run_mode):
        assert run_mode == "LIVE"
        sent.append("read_journal")
        return read(run_mode=run_mode)

    monkeypatch.setattr(store, "fetch_committed_lifecycle_accounting", mark_read)
    assert capture_live_restart_ownership(store, observer=observer, expected_account=_ACCOUNT, timeout_seconds=.5) == (
        LiveRestartInspection("IDENTITY_MATCH_INSPECTION_ONLY", "LIVE_DURABLE_ENTRY_AND_STOP_IDENTITY_MATCH"))
    assert sent == ["read_journal", "positions", "retire_positions", "orders", "execution", "read_journal"]
    assert read(run_mode="LIVE") == durable
    assert store.connection.total_changes == changes
    assert not store.connection.in_transaction
    assert observer.cached_open_order_rows() == ()
    assert not observer._position_queries


@pytest.mark.parametrize(("live_restart_capture_case", "reason", "requests"), [
    ("foreign", "LIVE_BROKER_POSITION_OWNERSHIP_CONFLICT", ["positions", "retire_positions"]),
    ("wrong_stop", "LIVE_BROKER_STOP_OWNERSHIP_CONFLICT", ["positions", "retire_positions", "orders"]),
    ("generation_change", "LIVE_OBSERVER_SCOPE_CHANGED", ["positions", "retire_positions", "orders"]),
    ("timeout", "LIVE_CAPTURE_DEADLINE_REACHED", ["positions", "retire_positions"]),
], indirect=["live_restart_capture_case"])
def test_restart_capture_refuses_before_further_reads(live_restart_capture_case, reason, requests):
    store, observer, sent = live_restart_capture_case
    result = capture_live_restart_ownership(store, observer=observer, expected_account=_ACCOUNT, timeout_seconds=.5)
    assert result == LiveRestartInspection("REFUSED", reason)
    assert sent == requests


def test_restart_capture_refuses_changed_committed_state(live_restart_capture_case, monkeypatch):
    store, observer, sent = live_restart_capture_case
    read = store.fetch_committed_lifecycle_accounting

    def observe_change(*, run_mode):
        evidence = read(run_mode=run_mode)
        if sent:
            evidence["native_states"] = []
        return evidence

    monkeypatch.setattr(store, "fetch_committed_lifecycle_accounting", observe_change)
    result = capture_live_restart_ownership(store, observer=observer, expected_account=_ACCOUNT, timeout_seconds=.5)
    assert result == LiveRestartInspection("REFUSED", "LIVE_COMMITTED_JOURNAL_CHANGED_DURING_CAPTURE")
    assert sent == ["positions", "retire_positions", "orders", "execution"]


def test_restart_capture_refuses_replayed_position(live_restart_capture_case, monkeypatch):
    store, observer, sent = live_restart_capture_case
    original = observer.position_snapshot

    def old_position():
        result = original()
        return replace(result, completed_at=result.completed_at - timedelta(seconds=1))

    monkeypatch.setattr(observer, "position_snapshot", old_position)
    result = capture_live_restart_ownership(store, observer=observer, expected_account=_ACCOUNT, timeout_seconds=.5)
    assert result == LiveRestartInspection("REFUSED", "LIVE_POSITION_SNAPSHOT_UNVERIFIED")
    assert sent == ["positions", "retire_positions"]


def test_restart_capture_refuses_wrong_current_client_or_unavailable_journal(live_restart_capture_case, monkeypatch):
    store, observer, sent = live_restart_capture_case
    observer.clientId = observer.client_id = 99
    result = capture_live_restart_ownership(store, observer=observer, expected_account=_ACCOUNT, timeout_seconds=.5)
    assert result == LiveRestartInspection("REFUSED", "LIVE_OBSERVER_CLIENT_CONFLICT")
    monkeypatch.setattr(store, "fetch_committed_lifecycle_accounting", lambda **_: {"native_states": []})
    result = capture_live_restart_ownership(store, observer=observer, expected_account=_ACCOUNT, timeout_seconds=.5)
    assert result == LiveRestartInspection("REFUSED", "LIVE_NATIVE_JOURNAL_UNAVAILABLE")
    assert sent == []


@pytest.mark.parametrize("record,field,bad,reason", [
    (_ROOT, "pending_initial_stop_identity", {"order_id": "999"}, "LIVE_RETAINED_ORDER_UNCERTAIN"),
    (_STOP, "broker_perm_id", 2**63 - 1, "LIVE_RETAINED_STOP_PERM_ID_UNAVAILABLE"),
    (_STOP, "broker_perm_id", 2**63, "LIVE_RETAINED_STOP_PERM_ID_UNAVAILABLE"),
    (_STOP, "security_id", 124, "LIVE_RETAINED_STOP_CONFLICT"),
    (_STOP, "native_client_id", 72, "LIVE_RETAINED_STOP_CONFLICT"),
    (_STOP, "native_connection_epoch", 4, "LIVE_RETAINED_STOP_CONFLICT"),
])
def test_ross_restart_refuses_contradictory_retained_stop(live_restart_case, record, field, bad, reason):
    store, original, evidence = live_restart_case
    damaged = deepcopy(original)
    damaged["orders"][record][field] = bad
    if field == "broker_perm_id":
        orders = evidence["open_orders"]
        evidence["open_orders"] = replace(orders, rows=(replace(orders.rows[0], perm_id=bad),))
    store.connection.execute("PRAGMA query_only = OFF")
    run_id = store.connection.execute("SELECT run_id FROM runs").fetchone()[0]
    store.store_execution_order_state(_NATIVE_STATE, damaged, expected=original, run_id=run_id)
    store.connection.execute("PRAGMA query_only = ON")
    changes = store.connection.total_changes
    assert inspect_live_restart_ownership(store, **evidence) == LiveRestartInspection("REFUSED", reason)
    assert store.connection.total_changes == changes


@pytest.mark.parametrize("field,bad", [
    ("setup_family_id", "ABCD"), ("trigger_id", "XL_CUP_HANDLE_BREAK"),
    ("target_model", "Unrelated target"), ("trader_type", "SWING"),
    ("setup_family_id", None), ("trigger_id", True),
])
def test_ross_restart_requires_selected_stop_request_lineage(live_restart_case, field, bad):
    store, original, evidence = live_restart_case
    retained = deepcopy(original)
    lineage = dict(setup_family_id="PREMARKET_HIGH_BREAK", trigger_id="XL_PREMARKET_HIGH_BREAK",
                   target_model="HOD / next resistance", trader_type="SCALPER")
    for record in (_ROOT, _STOP):
        retained["orders"][record]["request"].update(lineage)
    damaged = deepcopy(retained)
    damaged["orders"][_STOP]["request"][field] = bad
    run_id = store.connection.execute("SELECT run_id FROM runs").fetchone()[0]
    for prior, state, expected in (
        (original, retained, LiveRestartInspection("IDENTITY_MATCH_INSPECTION_ONLY",
                                                   "LIVE_DURABLE_ENTRY_AND_STOP_IDENTITY_MATCH")),
        (retained, damaged, LiveRestartInspection("REFUSED", "LIVE_RETAINED_STOP_CONFLICT")),
    ):
        store.connection.execute("PRAGMA query_only = OFF")
        store.store_execution_order_state(_NATIVE_STATE, state, expected=prior, run_id=run_id)
        store.connection.execute("PRAGMA query_only = ON")
        changes = store.connection.total_changes
        assert inspect_live_restart_ownership(store, **evidence) == expected
        assert store.connection.total_changes == changes


@pytest.mark.parametrize("case,reason", [
    ("duplicate-perm-id", "LIVE_NATIVE_JOURNAL_DUPLICATE_KEY"),
    ("duplicate-stop-price", "LIVE_NATIVE_JOURNAL_DUPLICATE_KEY"),
    ("child-units", "LIVE_RETAINED_STOP_CONFLICT"),
    ("child-pending", "LIVE_RETAINED_ORDER_UNCERTAIN"),
    ("decision-alias", "LIVE_RETAINED_STOP_CONFLICT"),
    ("wrong-stop", "LIVE_RETAINED_STOP_CONFLICT"),
    ("null-stop", "LIVE_RETAINED_STOP_CONFLICT"),
    ("matching-stop", None),
])
def test_restart_requires_unambiguous_original_stop(live_restart_case, case, reason):
    store, original, evidence = live_restart_case
    durable = deepcopy(store.fetch_committed_lifecycle_accounting(run_mode="LIVE"))
    journal = deepcopy(original)
    entry, child = journal["orders"][_ROOT], journal["orders"][_STOP]
    entry["request"]["stop_loss_price"] = 10.0
    child["request"]["selected_stop_units"] = False
    if case == "child-units":
        child["request"]["selected_stop_units"] = True
    elif case == "child-pending":
        child["pending_initial_stop_identity"] = {"order_id": "999"}
    elif case == "decision-alias":
        entry["decision_id"], child["decision_id"] = True, 1
    elif case in {"wrong-stop", "null-stop"}:
        entry["request"]["stop_loss_price"] = 9.25 if case == "wrong-stop" else None
    raw = json.dumps(journal)
    if case == "duplicate-perm-id":
        raw = raw.replace('"broker_perm_id": 9031', '"broker_perm_id": 456, "broker_perm_id": 9031')
    elif case == "duplicate-stop-price":
        raw = raw.replace('"stop_loss_price": 10.0', '"stop_loss_price": 9.25, "stop_loss_price": 10.0')
    durable["native_states"][0]["reason"] = raw
    reader = SimpleNamespace(fetch_committed_lifecycle_accounting=lambda **kwargs: durable)
    result = inspect_live_restart_ownership(reader, **evidence)
    if reason is None:
        assert result.status == "IDENTITY_MATCH_INSPECTION_ONLY"
    else:
        assert result == LiveRestartInspection("REFUSED", reason)


@pytest.mark.parametrize("historical_id", ["101", 101, "102", 102, "103"])
def test_restart_requires_unique_entry_and_stop_ids(live_restart_case, historical_id):
    store, original, evidence = live_restart_case
    durable = deepcopy(store.fetch_committed_lifecycle_accounting(run_mode="LIVE"))
    journal = deepcopy(original)
    prior = deepcopy(journal["orders"][_ROOT])
    prior.update(status="CANCELLED", filled=0, protection_confirmed=False,
                 canonical_feedback=[], broker_order_id=historical_id, decision_id="prior")
    prior["request"]["client_order_id"] = "prior"
    journal["orders"]["prior"] = prior
    durable["native_states"][0]["reason"] = json.dumps(journal)
    reader = SimpleNamespace(fetch_committed_lifecycle_accounting=lambda **kwargs: durable)
    result = inspect_live_restart_ownership(reader, **evidence)
    if historical_id == "103":
        assert result.status == "IDENTITY_MATCH_INSPECTION_ONLY"
    else:
        assert result == LiveRestartInspection("REFUSED", "LIVE_RETAINED_NATIVE_ID_CONFLICT")
