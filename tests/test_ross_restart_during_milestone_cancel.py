"""Offline recovery between a late original fill and an oversized retry's cancel ACK."""
import pytest

from src.execution.trade_management_engine import TradeManagementEngine
from test_ross_bullflag_micro_management import milestone, opened


@pytest.mark.parametrize("retry_fills", [0, 1, 2])
def test_restart_during_retry_cancel_preserves_only_remaining_milestone(retry_fills):
    manager, store = opened(8)
    original = milestone(manager).management_action_id

    def update(engine, action, cumulative, status):
        engine.on_relationship_order_update(
            relationship_id="r", order_id=action, cumulative_quantity=cumulative,
            average_price=12., terminal=status == "Cancelled", status=status,
        )

    update(manager, original, 1, "Cancelled")
    assert manager.reconcile_relationship("r", confirmed_quantity=7, pending_orders={}, complete=True)
    retry = milestone(manager)
    assert retry.quantity == 3
    action = retry.management_action_id
    manager._relationship_plans["r"].orders[action].update(
        broker_order_id="retry", request={"sent": True})
    cancels = []
    manager._cancel_order_callback = lambda **kwargs: cancels.append(kwargs)
    update(manager, original, 2, "Cancelled")
    assert cancels == [{"broker_order_id": "retry"}]

    restored = TradeManagementEngine(persistence_adapter=store)
    restored.restore_relationship_state()
    restored._cancel_order_callback = manager._cancel_order_callback
    plan = restored._relationship_plans["r"]
    assert plan.orders[action]["cancel_requested"] and not plan.orders[action]["terminal"]
    restored.cancel_excess_milestone_orders(plan)
    assert restored.reconcile_relationship("r", confirmed_quantity=6, pending_orders={action: 3}, complete=True)
    assert milestone(restored) is None
    assert len(cancels) == 1

    # A cancel acknowledgement can disclose additional fills. Duplicate delivery
    # must neither consume more shares nor make a full-size retry possible.
    for _ in range(2):
        update(restored, action, retry_fills, "Cancelled")
    remaining_position = 6 - retry_fills
    assert restored.snapshot_positions()["FIXTURE"].quantity == remaining_position
    assert plan.milestone_filled == 2 + retry_fills
    assert restored.reconcile_relationship("r", confirmed_quantity=remaining_position,
                                           pending_orders={}, complete=True)
    residual = milestone(restored)
    if retry_fills == 2:
        assert plan.milestone_consumed and residual is None
    else:
        assert residual.quantity == 2 - retry_fills
        assert residual.management_action_id not in {original, action}
    assert milestone(restored) is None
    assert len(cancels) == 1
