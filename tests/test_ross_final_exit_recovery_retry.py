"""Offline cross-boundary regression for a reserved Ross one-share final exit."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.execution.execution_engine import ExecutionEngine
from src.execution.trade_management_engine import TradeManagementEngine
from test_ross_bullflag_micro_management import _offline_exit_authority, protected_one_share


@pytest.mark.parametrize("veto", ["breaker", "recovery"])
def test_restart_after_veto_rejects_changed_reason_before_retry(veto):
    manager, store, plan, _, child, _ = protected_one_share()
    position = manager.snapshot_positions()["FIXTURE"]
    first = manager._emit_exit_intent(
        position, qty=1, rationale="TIME_STOP", exit_type="TIME", stage="FINAL"
    )
    assert first.management_action_id == child
    engine = object.__new__(ExecutionEngine)
    engine.relationship_manager = manager
    engine._execute_trade = lambda *a: pytest.fail("unexpected generic SELL")
    attempts = []

    def reject_before_write(order_id, failure, **kwargs):
        attempts.append((order_id, failure["final_reason"]))
        return False

    engine._request_selected_unit_exit = reject_before_write

    def submit(reason):
        result = engine.execute_trade(SimpleNamespace(
            symbol=position.symbol, direction="SELL", max_position_size=1,
            rationale=f"TRADE_MANAGEMENT:{reason}", trader_type="MANUAL",
            allowed=True, execution_blocked=False, decision_id="mgmt-exit",
            relationship_context={"relationship_id": "r", "management_action_id": child,
                                  "action": "REDUCE"},
        ))
        assert result.status == "BLOCKED" and not result.attempted

    _offline_exit_authority(engine, veto)
    submit(first.rationale)
    assert attempts == []

    restored = TradeManagementEngine(persistence_adapter=store)
    restored.restore_relationship_state()
    recovered = restored.snapshot_positions()["FIXTURE"]
    assert restored._evaluate_exit_rules(recovered, {}) is None
    assert restored.reconcile_relationship("r", confirmed_quantity=1, pending_orders={}, complete=True)
    engine.relationship_manager = restored
    _offline_exit_authority(engine)
    submit("MOMENTUM_WEAKNESS")
    assert attempts == []

    replay = restored._evaluate_exit_rules(recovered, {})
    assert (replay.management_action_id, replay.rationale) == (child, "TIME_STOP")
    submit(replay.rationale)
    assert attempts == [(plan.initial_order_id, "TIME_STOP")]
    recovered_plan = restored._relationship_plans["r"]
    assert recovered_plan.final_exit_reason == "TIME_STOP"
    assert set(recovered_plan.orders) == set(plan.orders)
    assert recovered_plan.orders[child]["close_role"] == "PROTECTION"
    assert "unit_amendment" not in recovered_plan.orders[child]


@pytest.mark.parametrize("amendment", [
    {"status": "RESERVED"}, {"status": "DISPATCH_UNCERTAIN"},
    {"status": "MKT_CONFIRMED"}, {}, None, False,
])
def test_restart_with_persisted_amendment_blocks_final_exit_replay(amendment):
    manager, store, plan, _, child, protection = protected_one_share()
    position = manager.snapshot_positions()["FIXTURE"]
    first = manager._emit_exit_intent(
        position, qty=1, rationale="TIME_STOP", exit_type="TIME", stage="FINAL"
    )
    assert first.management_action_id == child
    protection["unit_amendment"] = amendment
    manager._save_relationship_state()

    restored = TradeManagementEngine(persistence_adapter=store)
    restored.restore_relationship_state()
    recovered = restored.snapshot_positions()["FIXTURE"]
    assert restored._evaluate_exit_rules(recovered, {}) is None
    assert restored.reconcile_relationship("r", confirmed_quantity=1, pending_orders={}, complete=True)
    assert restored._evaluate_exit_rules(recovered, {}) is None
    assert restored._emit_exit_intent(
        recovered, qty=1, rationale="MOMENTUM_WEAKNESS", exit_type="WEAKNESS", stage="FINAL"
    ) is None
    recovered_plan = restored._relationship_plans["r"]
    assert recovered_plan.final_exit_reason == "TIME_STOP"
    assert set(recovered_plan.orders) == set(plan.orders)
    assert recovered_plan.orders[child]["unit_amendment"] == amendment


@pytest.mark.parametrize("quantity", [True, False, None, "1", 0.5, 1.5, float("inf"), float("nan")])
def test_bad_protective_fill_cannot_close_or_release_stop_after_restart(quantity):
    from src.core.orchestrator import CoreOrchestrator

    manager, store, plan, _, child, protection = protected_one_share()
    result = SimpleNamespace(
        client_order_id=child, relationship_context=protection["request"]["relationship_context"],
        status="FILLED", filled_quantity=quantity, average_fill_price=2.5,
    )
    CoreOrchestrator._apply_execution_results_to_trade_management(
        SimpleNamespace(trade_management_engine=manager), [result])
    assert plan.paused and not plan.reconciled
    assert manager.snapshot_positions()["FIXTURE"].quantity == 1
    restored = TradeManagementEngine(persistence_adapter=store)
    restored.restore_relationship_state()
    recovered = restored._relationship_plans["r"]
    assert recovered.paused and not recovered.reconciled
    assert recovered.orders[child]["filled"] == 0
    assert not recovered.orders[child]["terminal"]
    assert restored.snapshot_positions()["FIXTURE"].quantity == 1


@pytest.mark.parametrize("quantity", [1, 1.0, Decimal("1.0")])
def test_whole_share_protective_fill_still_closes(quantity):
    manager, _, plan, _, child, protection = protected_one_share()
    manager.on_relationship_order_update(
        relationship_id=plan.relationship_id, order_id=child,
        cumulative_quantity=quantity, average_price=2.5, terminal=True, status="FILLED")
    assert protection["filled"] == 1 and protection["terminal"]
    assert "FIXTURE" not in manager.snapshot_positions()


@pytest.mark.parametrize("price", [
    None, True, False, 0, -1, "2.50", float("inf"), float("nan"),
    Decimal("sNaN"), Decimal("1e-500"), 10 ** 400,
])
def test_bad_protective_average_never_uses_entry_price_as_exit_fill(price):
    from src.core.orchestrator import CoreOrchestrator

    manager, store, plan, _, child, protection = protected_one_share()
    result = SimpleNamespace(
        client_order_id=child, relationship_context=protection["request"]["relationship_context"],
        status="FILLED", filled_quantity=1, average_fill_price=price, entry_price=11.0,
    )
    CoreOrchestrator._apply_execution_results_to_trade_management(
        SimpleNamespace(trade_management_engine=manager), [result])
    assert plan.paused and not plan.reconciled
    assert manager.snapshot_positions()["FIXTURE"].quantity == 1
    restored = TradeManagementEngine(persistence_adapter=store)
    restored.restore_relationship_state()
    recovered = restored._relationship_plans["r"]
    assert recovered.paused and not recovered.reconciled
    assert recovered.orders[child]["filled"] == 0
    assert not recovered.orders[child]["terminal"]
    assert restored.snapshot_positions()["FIXTURE"].quantity == 1


def test_paper_fixture_entry_stop_restart_fill_and_duplicate_reconciliation():
    from datetime import datetime, timezone
    from src.core.orchestrator import CoreOrchestrator
    from test_ross_bullflag_micro_management import MemoryStorage

    store = MemoryStorage()
    manager = TradeManagementEngine(persistence_adapter=store)
    assert manager.register_relationship_order(
        relationship_id="r", symbol="FIXTURE", security_id="conId:123",
        parent_id="p", child_id="c1", order_id="entry", quantity=1, stop=9.0)

    def report(order_id, action, price):
        CoreOrchestrator._apply_execution_results_to_trade_management(
            SimpleNamespace(trade_management_engine=manager), [SimpleNamespace(
                client_order_id=order_id, status="FILLED", filled_quantity=1,
                average_fill_price=price, relationship_context={
                    "relationship_id": "r", "action": action,
                    "protective_stop_fill": action == "EXIT",
                })])

    def snapshot(positions, orders):
        manager.reconcile_broker_snapshot(
            positions=positions, open_orders=orders, complete=True,
            as_of=datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc))
        return manager._relationship_plans["r"].reconciled

    def restart():
        restored = TradeManagementEngine(persistence_adapter=store)
        restored.restore_relationship_state()
        assert not restored._relationship_plans["r"].reconciled
        return restored

    pending = {"symbol": "FIXTURE", "order_id": "entry", "order_type": "MKT",
               "metadata": {"remaining": 1}}
    for remaining in (True, 1.5, "invalid", float("nan")):
        assert not snapshot({}, [{**pending, "metadata": {"remaining": remaining}}])
    assert not snapshot({}, [pending, pending])
    assert not manager.reconcile_relationship("r", confirmed_quantity=0, pending_orders={"entry": True}, complete=True)
    assert not manager.reconcile_relationship("r", confirmed_quantity=0, pending_orders={"entry": 1}, complete="false")
    assert snapshot({}, [pending])
    report("entry", "ENTRY", 10.)
    assert manager.snapshot_positions()["FIXTURE"].stop_loss_price == 9.
    plan = manager._relationship_plans["r"]
    # Deterministic broker acknowledgment using the established PAPER fixture.
    _, _, fixture, _, child, protection = protected_one_share()
    plan.protection_trade_id = fixture.protection_trade_id
    plan.protection_broker_order_id = protection["broker_order_id"]
    plan.orders[child] = protection
    position = {"FIXTURE": {"quantity": 1, "con_id": 123}}
    orders = [{"symbol": "FIXTURE", "order_type": "STP", "order_id": "72"}]
    for malformed in (True, "1", Decimal("1.000000000000000001"), None, Decimal("sNaN")):
        assert not snapshot({"FIXTURE": {"quantity": malformed, "con_id": 123}}, orders)
        assert not manager.reconcile_relationship("r", confirmed_quantity=malformed,
                                                  pending_orders={}, complete=True)
    assert snapshot(position, orders)
    manager = restart()
    stop = SimpleNamespace(quantity=1, trigger_price=9., broker_order_id="72")
    trade = SimpleNamespace(symbol="FIXTURE", trade_id=plan.protection_trade_id,
                            stop=stop, filled_qty=1, target=None)
    manager.bind_recovered_protection(SimpleNamespace(_trades={trade.trade_id: trade}))
    assert trade.preserve_selected_protection and snapshot(position, orders)
    report(child, "EXIT", 9.)
    assert not snapshot(position, orders)
    assert snapshot({}, [])
    manager = restart()
    assert snapshot({}, [])
    report(child, "EXIT", 9.)
    assert manager.snapshot_positions() == {}
    assert manager._relationship_plans["r"].orders[child]["filled"] == 1
    assert snapshot({}, [])


@pytest.mark.parametrize("complete,quantity,expected", [
    ("false", 1, False), (1, 1, False), (False, 1, False),
    (True, True, False), (True, "1", False), (True, None, False),
    (True, Decimal("1.000000000000000001"), False), (True, Decimal("sNaN"), False),
    (True, 1, True), (True, 1.0, True), (True, Decimal("1.0"), True),
])
def test_uncertain_exit_requires_exact_snapshot_before_release(complete, quantity, expected):
    from datetime import datetime, timezone
    from src.execution.trade_management_engine import BullFlagMicroPlan

    now = datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc)
    manager = TradeManagementEngine()
    plan = BullFlagMicroPlan("r", "FIXTURE", "conId:123", "p", "entry", 9.0)
    manager._relationship_plans["r"] = plan
    manager._positions["FIXTURE"] = SimpleNamespace(relationship_id="r", quantity=1)
    manager._pending_exit.add("FIXTURE")
    order = plan.orders["exit"] = dict(action="EXIT", requested=1, filled=0,
                                        terminal=False, submission_uncertain_at=now.isoformat())
    manager.reconcile_broker_snapshot(
        positions={"FIXTURE": {"quantity": quantity, "con_id": 123}},
        open_orders=[], complete=complete, as_of=now, orders_as_of=now)
    assert plan.reconciled is expected
    assert order["terminal"] is expected
    assert order.get("release_reservation", False) is expected
    assert ("FIXTURE" in manager._pending_exit) is not expected


@pytest.mark.parametrize("complete,metadata,expected", [
    ("false", {"remaining": 1}, False), (True, ["bad"], False),
    (True, {"remaining": True}, False), (True, {"remaining": 1}, True),
])
def test_pending_entry_requires_literal_completion_and_valid_metadata(complete, metadata, expected):
    from datetime import datetime, timezone
    from src.execution.trade_management_engine import BullFlagMicroPlan

    manager = TradeManagementEngine()
    plan = BullFlagMicroPlan("r", "FIXTURE", "conId:123", "p", "entry", 9.0)
    manager._relationship_plans["r"] = plan
    plan.orders["entry"] = dict(action="ENTRY", requested=1, filled=0, terminal=False)
    manager.reconcile_broker_snapshot(
        positions={}, open_orders=[dict(symbol="FIXTURE", order_id="entry", metadata=metadata)],
        complete=complete, as_of=datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc))
    assert plan.reconciled is expected
