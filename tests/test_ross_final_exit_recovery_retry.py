"""Offline cross-boundary regression for a reserved Ross one-share final exit."""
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
