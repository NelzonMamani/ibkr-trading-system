from types import SimpleNamespace

import json
import pytest

from src.execution.post_fill_lifecycle_engine import (
    ManagedTradeLifecycle,
    PostFillLifecycleEngine,
    PositionLifecycleState,
    ProtectionOrderMeta,
)
from src.core.stop_loss_authority import StopProtectionStatus


class _ProviderStub:
    def __init__(self) -> None:
        self.stop_calls: list[dict] = []
        self.target_calls: list[dict] = []
        self.modify_calls: list[dict] = []
        self.cancel_calls: list[dict] = []
        self.fail_stop_repairs = False
        self.fail_target_repairs = False
        self.fail_stop_modifications = False

    def place_stop_order(self, **kwargs):
        self.stop_calls.append(dict(kwargs))
        if self.fail_stop_repairs and kwargs.get("trade_id") == "T-STOP-FAIL":
            raise RuntimeError("stop repair failure")
        return {"broker_order_id": "STOP-1", "status": "Submitted"}

    def place_target_order(self, **kwargs):
        self.target_calls.append(dict(kwargs))
        if self.fail_target_repairs and kwargs.get("trade_id") == "T-TARGET-FAIL":
            raise RuntimeError("target repair failure")
        return {"broker_order_id": "TGT-1", "status": "Submitted"}

    def modify_stop_order(self, **kwargs):
        self.modify_calls.append(dict(kwargs))
        if self.fail_stop_modifications:
            raise RuntimeError("stop modification failure")
        return {"broker_order_id": kwargs["broker_order_id"], "status": "Submitted"}

    def cancel_order(self, **kwargs):
        self.cancel_calls.append(dict(kwargs))
        return {"broker_order_id": kwargs["broker_order_id"], "status": "Cancelled"}


def _manual_trailing_trade(*, trade_id: str = "T-MANUAL", stop_price: float = 99.0) -> ManagedTradeLifecycle:
    return ManagedTradeLifecycle(
        trade_id=trade_id,
        symbol="AAPL",
        strategy_id="S-TRAIL",
        side="LONG",
        run_mode="READ_ONLY",
        session_label="unit",
        intended_qty=2,
        filled_qty=2,
        avg_fill_price=100.0,
        state=PositionLifecycleState.TRAILING_ELIGIBLE,
        stop=ProtectionOrderMeta(
            order_type="STOP",
            side="SELL",
            trigger_price=stop_price,
            broker_order_id="STOP-MANUAL",
            status="Submitted",
            quantity=2,
        ),
        partial_exit_count=1,
        trailing_activation=101.0,
        high_water_mark=100.0,
    )


def test_fill_installs_stop_and_target_in_paper_mode() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    result = engine.activate_trade_management_after_fill(
        trade_id="T-1",
        symbol="AAPL",
        side="LONG",
        filled_qty=10,
        avg_fill_price=100.0,
        strategy_id="S1",
    )
    assert result["success"] is True
    assert result["installed_stop_metadata"]["trigger_price"] < 100.0
    assert result["installed_target_metadata"]["trigger_price"] > 100.0
    assert result["installed_stop_metadata"]["broker_order_id"] == "STOP-1"
    assert result["installed_target_metadata"]["broker_order_id"] == "TGT-1"
    assert len(provider.stop_calls) == 1
    assert len(provider.target_calls) == 1
    assert result["protection_state"] == PositionLifecycleState.TRAILING_ELIGIBLE.value


def test_risk_authorized_stop_cancel_clears_active_protection_evidence() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-CANCEL-STOP",
        symbol="AAPL",
        side="LONG",
        filled_qty=10,
        avg_fill_price=100.0,
        strategy_id="S1",
    )

    protected = engine.assess_trade_stop_protection("T-CANCEL-STOP")
    assert protected["status"] == StopProtectionStatus.PROTECTED.value
    assert protected["protected"] is True

    result = engine.cancel_stop(
        trade_id="T-CANCEL-STOP",
        requested_by_strategy="S1",
        risk_authorized_override=True,
        reason="risk authority approved temporary manual protection",
    )
    trade = engine.get_trade("T-CANCEL-STOP")

    assert result["allowed"] is True
    assert provider.cancel_calls == [{"broker_order_id": "STOP-1"}]
    assert trade is not None
    assert trade.stop is not None
    assert trade.stop.status == "CANCELLED"
    assert trade.stop.broker_order_id is None

    exception = engine.assess_trade_stop_protection("T-CANCEL-STOP")
    assert exception["status"] == StopProtectionStatus.EXCEPTION.value
    assert exception["protected"] is True

    trade.stop.emergency_stop_exception = None
    unsafe = engine.assess_trade_stop_protection("T-CANCEL-STOP")
    assert unsafe["status"] == StopProtectionStatus.UNSAFE.value
    assert unsafe["protected"] is False


def test_read_only_does_not_mutate_and_flags_failure() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="READ_ONLY", execution_provider=provider)
    result = engine.activate_trade_management_after_fill(
        trade_id="T-2",
        symbol="MSFT",
        side="LONG",
        filled_qty=5,
        avg_fill_price=200.0,
        strategy_id="S2",
    )
    assert result["success"] is False
    assert result["failure_reason"] == "READ_ONLY_MODE"
    trade = engine.get_trade("T-2")
    assert trade is not None
    assert trade.state == PositionLifecycleState.LIFECYCLE_FAILURE
    assert provider.stop_calls == []
    assert provider.target_calls == []


def test_trailing_only_activates_after_profit_protection_and_never_loosens() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-3",
        symbol="NVDA",
        side="LONG",
        filled_qty=2,
        avg_fill_price=100.0,
        strategy_id="S3",
    )
    blocked = engine.evaluate_trailing("T-3", current_price=102.0)
    assert blocked["updated"] is False
    assert blocked["reason"] == "profit_protection_not_reached"

    engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "TGT-1",
            "shares": 1,
            "price": 102.0,
            "time": "2026-04-15T10:00:01+00:00",
        }
    )

    assert len(provider.modify_calls) == 1
    assert provider.modify_calls[-1]["quantity"] == 1
    trade = engine.get_trade("T-3")
    assert trade is not None
    assert trade.stop is not None
    assert trade.stop.quantity == 1
    activated = engine.evaluate_trailing("T-3", current_price=102.0)
    assert activated["updated"] is True
    stop_after = float(activated["stop_price"])
    assert len(provider.modify_calls) == 2
    rejected = engine.evaluate_trailing("T-3", current_price=100.5)
    assert rejected["updated"] is False
    assert float(rejected["stop_price"]) == stop_after
    assert len(provider.modify_calls) == 2


def test_read_only_trailing_does_not_mutate_state_or_submit() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="READ_ONLY", execution_provider=provider)
    trade = _manual_trailing_trade(stop_price=99.0)
    engine._trades[trade.trade_id] = trade
    original_state = trade.state

    result = engine.evaluate_trailing(trade.trade_id, current_price=103.0)

    assert result["updated"] is False
    assert result["reason"] == "READ_ONLY_NO_ORDER_MUTATION"
    assert trade.stop is not None
    assert trade.stop.trigger_price == 99.0
    assert trade.state == original_state
    assert trade.trailing_active is False
    assert provider.modify_calls == []


def test_broker_modification_failure_preserves_old_stop() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-TRAIL-FAIL",
        symbol="NVDA",
        side="LONG",
        filled_qty=2,
        avg_fill_price=100.0,
        strategy_id="S3",
    )
    engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "TGT-1",
            "shares": 1,
            "price": 102.0,
            "time": "2026-04-15T10:00:01+00:00",
        }
    )
    trade = engine.get_trade("T-TRAIL-FAIL")
    assert trade is not None
    assert trade.stop is not None
    previous_stop = trade.stop.trigger_price
    previous_state = trade.state
    previous_high_water = trade.high_water_mark
    provider.fail_stop_modifications = True

    result = engine.evaluate_trailing("T-TRAIL-FAIL", current_price=103.0)

    assert result["updated"] is False
    assert result["reason"] == "TRAILING_STOP_MODIFY_FAILED"
    assert trade.stop.trigger_price == previous_stop
    assert trade.state == previous_state
    assert trade.high_water_mark == previous_high_water


def test_partial_target_fill_cannot_loosen_stop_and_resizes_remaining_quantity() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-PARTIAL-TIGHT",
        symbol="NVDA",
        side="LONG",
        filled_qty=2,
        avg_fill_price=100.0,
        strategy_id="S3",
    )
    trade = engine.get_trade("T-PARTIAL-TIGHT")
    assert trade is not None
    assert trade.stop is not None
    trade.stop.trigger_price = 101.0
    trade.stop.quantity = 2

    engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "TGT-1",
            "shares": 1,
            "price": 102.0,
            "time": "2026-04-15T10:00:01+00:00",
        }
    )

    assert trade.stop.trigger_price == 101.0
    assert trade.stop.quantity == 1
    assert provider.modify_calls[-1]["quantity"] == 1
    assert provider.modify_calls[-1]["new_stop_price"] == 101.0


def test_trailing_stop_fill_updates_lifecycle_using_broker_truth_only() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-TRAIL-FILL",
        symbol="NVDA",
        side="LONG",
        filled_qty=2,
        avg_fill_price=100.0,
        strategy_id="S3",
    )
    engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "TGT-1",
            "shares": 1,
            "price": 102.0,
            "time": "2026-04-15T10:00:01+00:00",
        }
    )
    engine.evaluate_trailing("T-TRAIL-FILL", current_price=103.0)

    callback_result = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-1",
            "shares": 1,
            "price": 101.25,
            "time": "2026-04-15T10:00:02+00:00",
        }
    )

    trade = engine.get_trade("T-TRAIL-FILL")
    assert callback_result["handled"] is True
    assert callback_result["exit_reason"] == "STOP_FILLED"
    assert trade is not None
    assert trade.state == PositionLifecycleState.EXITED
    assert trade.exit_fill_price == 101.25
    assert trade.exit_fill_time == "2026-04-15T10:00:02+00:00"
    assert trade.exit_order_id == "STOP-1"


def test_exit_is_driven_from_broker_callback() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-4",
        symbol="AMD",
        side="LONG",
        filled_qty=1,
        avg_fill_price=100.0,
        strategy_id="S4",
    )
    callback_result = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-1",
            "shares": 1,
            "price": 99.5,
            "time": "2026-04-15T10:00:01+00:00",
        }
    )
    assert callback_result["handled"] is True
    assert callback_result["exit_reason"] == "STOP_FILLED"
    assert callback_result["cancel_order_id"] == "TGT-1"
    assert provider.cancel_calls == [{"broker_order_id": "TGT-1"}]
    trade = engine.get_trade("T-4")
    assert trade is not None
    assert trade.state == PositionLifecycleState.EXITED
    assert trade.exit_fill_price == 99.5
    assert trade.exit_fill_time == "2026-04-15T10:00:01+00:00"
    assert trade.exit_order_id == "STOP-1"
    assert trade.realized_pnl == -0.5
    assert trade.target is not None
    assert trade.target.status == "CANCELLED"


def test_partial_exit_does_not_close_and_accumulates_realized_pnl() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-P1",
        symbol="AMD",
        side="LONG",
        filled_qty=10,
        avg_fill_price=100.0,
        strategy_id="S4",
    )

    callback_result = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-1",
            "shares": 4,
            "price": 102.0,
            "time": "2026-04-15T10:00:02+00:00",
        }
    )
    assert callback_result["handled"] is True
    assert callback_result["partial"] is True
    assert callback_result["cancel_order_id"] is None
    assert provider.cancel_calls == []

    trade = engine.get_trade("T-P1")
    assert trade is not None
    assert trade.state != PositionLifecycleState.EXITED
    assert trade.filled_qty == 6
    assert trade.exited_qty == 4
    assert trade.partial_exit_count == 1
    assert trade.realized_pnl == 8.0
    assert trade.exit_fill_price == 102.0
    assert trade.exit_fill_time == "2026-04-15T10:00:02+00:00"
    assert engine._active_position_qty_by_symbol["AMD"] == 6


def test_duplicate_exit_execution_is_idempotent_by_broker_execution_id() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-EXEC-DUP",
        symbol="AMD",
        side="LONG",
        filled_qty=10,
        avg_fill_price=10.0,
        strategy_id="RossMomentumStrategyV1",
    )
    callback = {
        "event_type": "execDetails",
        "order_id": "STOP-1",
        "exec_id": "IBKR-EXIT-1",
        "shares": 4,
        "price": 9.5,
        "time": "2026-04-15T10:00:02+00:00",
    }

    first = engine.handle_broker_callback(dict(callback))
    trade = engine.get_trade("T-EXEC-DUP")
    assert trade is not None
    first_state = (
        trade.filled_qty,
        trade.exited_qty,
        trade.partial_exit_count,
        trade.realized_pnl,
        dict(trade.realized_pnl_by_exit_reason),
    )
    duplicate = engine.handle_broker_callback(dict(callback))

    assert first["handled"] is True
    assert duplicate == {
        "handled": True,
        "trade_id": "T-EXEC-DUP",
        "exit_reason": "STOP_FILLED",
        "duplicate_execution": True,
    }
    assert (
        trade.filled_qty,
        trade.exited_qty,
        trade.partial_exit_count,
        trade.realized_pnl,
        dict(trade.realized_pnl_by_exit_reason),
    ) == first_state == (6, 4, 1, -2.0, {"STOP_LOSS": -2.0})


def test_conflicting_duplicate_execution_id_is_rejected_without_state_change() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-EXEC-CONFLICT",
        symbol="AMD",
        side="LONG",
        filled_qty=10,
        avg_fill_price=10.0,
        strategy_id="RossMomentumStrategyV1",
    )
    callback = {
        "event_type": "execDetails",
        "order_id": "STOP-1",
        "execId": "IBKR-EXIT-CONFLICT",
        "shares": 4,
        "price": 9.5,
        "time": "2026-04-15T10:00:02+00:00",
    }
    assert engine.handle_broker_callback(dict(callback))["handled"] is True
    trade = engine.get_trade("T-EXEC-CONFLICT")
    assert trade is not None
    first_state = trade.to_dict()

    for changed in (
        {"shares": 3},
        {"price": 9.4},
        {"time": "2026-04-15T10:00:03+00:00"},
        {"order_id": "TGT-1"},
    ):
        result = engine.handle_broker_callback(callback | changed)
        assert result == {
            "handled": False,
            "trade_id": "T-EXEC-CONFLICT",
            "error": "conflicting_execution_identity",
        }
        assert trade.to_dict() == first_state


def test_distinct_exit_execution_ids_accumulate_partial_fills() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-EXEC-PARTIALS",
        symbol="AMD",
        side="LONG",
        filled_qty=10,
        avg_fill_price=10.0,
        strategy_id="RossMomentumStrategyV1",
    )

    for execution_id, shares, price, stamp in (
        ("IBKR-EXIT-A", 4, 9.5, "2026-04-15T10:00:02+00:00"),
        ("IBKR-EXIT-B", 6, 9.75, "2026-04-15T10:00:03+00:00"),
    ):
        result = engine.handle_broker_callback(
            {
                "event_type": "execDetails",
                "order_id": "STOP-1",
                "execution_id": execution_id,
                "shares": shares,
                "price": price,
                "time": stamp,
            }
        )
        assert result["handled"] is True

    trade = engine.get_trade("T-EXEC-PARTIALS")
    assert trade is not None
    assert trade.state == PositionLifecycleState.EXITED
    assert trade.filled_qty == 0
    assert trade.exited_qty == 10
    assert trade.realized_pnl == -3.5
    assert set(trade.applied_exit_executions) == {"IBKR-EXIT-A", "IBKR-EXIT-B"}


def test_duplicate_target_execution_does_not_repeat_profit_or_stop_change() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-TARGET-EXEC-DUP",
        symbol="AMD",
        side="LONG",
        filled_qty=4,
        avg_fill_price=10.0,
        strategy_id="RossMomentumStrategyV1",
    )
    callback = {
        "event_type": "execDetails",
        "order_id": "TGT-1",
        "execution": {"execId": "IBKR-TARGET-1"},
        "shares": 2,
        "price": 10.2,
        "time": "2026-04-15T10:00:02+00:00",
    }

    assert engine.handle_broker_callback(dict(callback))["handled"] is True
    trade = engine.get_trade("T-TARGET-EXEC-DUP")
    assert trade is not None and trade.stop is not None
    first_state = trade.to_dict()
    modify_count = len(provider.modify_calls)
    duplicate = engine.handle_broker_callback(dict(callback))

    assert duplicate == {
        "handled": True,
        "trade_id": "T-TARGET-EXEC-DUP",
        "exit_reason": "TARGET_FILLED",
        "duplicate_execution": True,
    }
    assert trade.to_dict() == first_state
    assert len(provider.modify_calls) == modify_count


def test_present_but_missing_or_conflicting_execution_identity_fails_closed() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-EXEC-ID-INVALID",
        symbol="AMD",
        side="LONG",
        filled_qty=2,
        avg_fill_price=10.0,
        strategy_id="RossMomentumStrategyV1",
    )
    trade = engine.get_trade("T-EXEC-ID-INVALID")
    assert trade is not None
    original = trade.to_dict()

    for identity, expected in (
        ({"execution": {}}, "invalid_execution_identity"),
        ({"execId": ""}, "invalid_execution_identity"),
        ({"execId": "ONE", "exec_id": "TWO"}, "conflicting_execution_identity"),
    ):
        result = engine.handle_broker_callback(
            {
                "event_type": "execDetails",
                "order_id": "STOP-1",
                "shares": 1,
                "price": 9.5,
                "time": "2026-04-15T10:00:02+00:00",
                **identity,
            }
        )
        assert result["handled"] is False
        assert result["error"] == expected
        assert trade.to_dict() == original


def test_final_exit_after_partial_closes_and_removes_active_position() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-P2",
        symbol="AMD",
        side="LONG",
        filled_qty=10,
        avg_fill_price=100.0,
        strategy_id="S4",
    )
    engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-1",
            "shares": 4,
            "price": 102.0,
            "time": "2026-04-15T10:00:02+00:00",
        }
    )

    callback_result = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-1",
            "shares": 6,
            "price": 101.0,
            "time": "2026-04-15T10:00:03+00:00",
        }
    )
    assert callback_result["handled"] is True
    assert callback_result["partial"] is False
    assert callback_result["cancel_order_id"] == "TGT-1"
    assert provider.cancel_calls == [{"broker_order_id": "TGT-1"}]

    trade = engine.get_trade("T-P2")
    assert trade is not None
    assert trade.state == PositionLifecycleState.EXITED
    assert trade.filled_qty == 0
    assert trade.exited_qty == 10
    assert trade.realized_pnl == 14.0
    assert "AMD" not in engine._active_position_qty_by_symbol


def test_invalid_exit_fill_price_does_not_finalize_trade() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-P3",
        symbol="AMD",
        side="LONG",
        filled_qty=5,
        avg_fill_price=100.0,
        strategy_id="S4",
    )
    result = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-1",
            "shares": 5,
            "time": "2026-04-15T10:00:04+00:00",
        }
    )
    assert result["handled"] is False
    assert result["error"] == "missing_fill_truth"
    trade = engine.get_trade("T-P3")
    assert trade is not None
    assert trade.state != PositionLifecycleState.EXITED
    assert trade.filled_qty == 5


def test_orderstatus_filled_does_not_finalize_without_execdetails() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-P4",
        symbol="AMD",
        side="LONG",
        filled_qty=3,
        avg_fill_price=100.0,
        strategy_id="S4",
    )
    result = engine.handle_broker_callback(
        {"event_type": "orderStatus", "order_id": "STOP-1", "status": "Filled"}
    )
    assert result["handled"] is True
    assert result["leg"] == "STOP"
    trade = engine.get_trade("T-P4")
    assert trade is not None
    assert trade.state != PositionLifecycleState.EXITED


def test_exit_requires_execdetails() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-P4B",
        symbol="AMD",
        side="LONG",
        filled_qty=3,
        avg_fill_price=100.0,
        strategy_id="S4",
    )
    order_status_result = engine.handle_broker_callback(
        {"event_type": "orderStatus", "order_id": "STOP-1", "status": "Filled"}
    )
    assert order_status_result["handled"] is True

    trade = engine.get_trade("T-P4B")
    assert trade is not None
    assert trade.state != PositionLifecycleState.EXITED
    assert trade.exit_fill_price is None
    assert trade.exit_fill_time is None


def test_multiple_trades_same_symbol_not_confused() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-MULTI-1",
        symbol="AMD",
        side="LONG",
        filled_qty=2,
        avg_fill_price=100.0,
        strategy_id="S4",
    )
    engine.activate_trade_management_after_fill(
        trade_id="T-MULTI-2",
        symbol="AMD",
        side="LONG",
        filled_qty=3,
        avg_fill_price=101.0,
        strategy_id="S4",
    )
    open_trade_ids = set(engine._get_open_trades_for_symbol("AMD"))
    assert open_trade_ids == {"T-MULTI-1", "T-MULTI-2"}
    assert engine._active_position_qty_by_symbol["AMD"] == 5

    result = engine.record_exit_fill(
        trade_id="T-MULTI-1",
        fill_price=102.0,
        fill_time="2026-04-15T10:00:05+00:00",
        actual_qty=2,
        exit_order_id="STOP-1",
        reason="stop_fill_broker",
    )
    assert result["success"] is True
    assert result["partial"] is False
    assert set(engine._get_open_trades_for_symbol("AMD")) == {"T-MULTI-2"}
    assert engine._active_position_qty_by_symbol["AMD"] == 3


def test_startup_recovery_marks_protected_and_pending() -> None:
    engine = PostFillLifecycleEngine(run_mode="LIVE")
    positions = [
        SimpleNamespace(symbol="AMD", quantity=3, stop_loss_price=95.0, entry_price=100.0, direction="LONG"),
        SimpleNamespace(symbol="TSLA", quantity=4, stop_loss_price=None, entry_price=180.0, direction="LONG"),
    ]
    summary = engine.startup_safe_state(positions, broker_orders=[])
    assert summary["recovered"] == 1
    assert summary["recovery_pending"] == 1
    recovered = engine.get_trade("recovery:AMD")
    assert recovered is not None
    assert recovered.state == PositionLifecycleState.RECOVERED


def test_startup_recovery_restores_exit_execution_identity_before_replay() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    retained_facts = {
        "trade_id": "T-RECOVER-EXEC",
        "order_id": "STOP-RECOVERED",
        "leg": "STOP",
        "quantity": 4,
        "price": 9.5,
        "time": "20260415 10:00:02 UTC",
    }
    normalized_facts = dict(retained_facts, time="2026-04-15T10:00:02+00:00")
    lifecycle = SimpleNamespace(
        lifecycle_trade_id="T-RECOVER-EXEC",
        symbol="AMD",
        strategy_name="RossMomentumStrategyV1",
        entry_avg_price=10.0,
        stop_price=9.0,
        status="PROTECTED",
        applied_exit_executions={"IBKR-EXIT-RECOVERED": retained_facts},
    )
    position = SimpleNamespace(
        symbol="AMD",
        quantity=6,
        stop_loss_price=9.0,
        entry_price=10.0,
        direction="LONG",
        strategy_name="RossMomentumStrategyV1",
    )
    stop_order = {
        "orderId": "STOP-RECOVERED",
        "symbol": "AMD",
        "orderType": "STP",
        "status": "Submitted",
        "side": "SELL",
        "quantity": 6,
        "stop_price": 9.0,
        "trade_id": "T-RECOVER-EXEC",
    }
    summary = engine.startup_safe_state(
        [position], [stop_order], lifecycle_trades=[lifecycle])
    trade = engine.get_trade("T-RECOVER-EXEC")
    assert summary["recovered"] == 1
    assert trade is not None
    assert trade.applied_exit_executions == {
        "IBKR-EXIT-RECOVERED": normalized_facts,
    }
    retry = engine.startup_safe_state(
        [position], [stop_order], lifecycle_trades=[lifecycle])
    trade = engine.get_trade("T-RECOVER-EXEC")
    assert retry["recovered"] == 1
    assert trade is not None
    assert trade.applied_exit_executions == {
        "IBKR-EXIT-RECOVERED": normalized_facts,
    }
    before = trade.to_dict()

    duplicate = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-RECOVERED",
            "execId": "IBKR-EXIT-RECOVERED",
            "shares": 4,
            "price": 9.5,
            "time": "20260415 10:00:02 UTC",
        }
    )
    time_conflict = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-RECOVERED",
            "execId": "IBKR-EXIT-RECOVERED",
            "shares": 4,
            "price": 9.5,
            "time": "20260415 10:00:03 UTC",
        }
    )
    conflict = engine.handle_broker_callback(
        {
            "event_type": "execDetails",
            "order_id": "STOP-RECOVERED",
            "execId": "IBKR-EXIT-RECOVERED",
            "shares": 4,
            "price": 9.4,
            "time": "2026-04-15T10:00:02+00:00",
        }
    )

    assert duplicate["duplicate_execution"] is True
    assert time_conflict == {
        "handled": False,
        "trade_id": "T-RECOVER-EXEC",
        "error": "conflicting_execution_identity",
    }
    assert conflict["handled"] is False
    assert conflict["error"] == "conflicting_execution_identity"
    assert trade.to_dict() == before


def test_startup_recovery_retry_rejects_changed_or_cross_trade_execution_history() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    facts = {
        "trade_id": "T-RETRY-OWNER",
        "order_id": "STOP-RETRY-OWNER",
        "leg": "STOP",
        "quantity": 1,
        "price": 9.5,
        "time": "2026-04-15T10:00:02+00:00",
    }
    lifecycle = SimpleNamespace(
        lifecycle_trade_id="T-RETRY-OWNER",
        symbol="AMD",
        strategy_name="RossMomentumStrategyV1",
        entry_avg_price=10.0,
        stop_price=9.0,
        status="PROTECTED",
        applied_exit_executions={"IBKR-RETRY-EXIT": dict(facts)},
    )
    position = SimpleNamespace(
        symbol="AMD",
        quantity=1,
        stop_loss_price=9.0,
        entry_price=10.0,
        direction="LONG",
        strategy_name="RossMomentumStrategyV1",
    )
    stop_order = {
        "orderId": "STOP-RETRY-OWNER",
        "symbol": "AMD",
        "orderType": "STP",
        "status": "Submitted",
        "side": "SELL",
        "quantity": 1,
        "stop_price": 9.0,
        "trade_id": "T-RETRY-OWNER",
    }
    assert engine.startup_safe_state(
        [position], [stop_order], lifecycle_trades=[lifecycle])["recovered"] == 1

    dropped = SimpleNamespace(**{
        **vars(lifecycle),
        "applied_exit_executions": {},
    })
    with pytest.raises(ValueError, match="retained exit execution history changed"):
        engine.startup_safe_state(
            [position], [stop_order], lifecycle_trades=[dropped])

    changed = SimpleNamespace(**{
        **vars(lifecycle),
        "applied_exit_executions": {
            "IBKR-RETRY-EXIT": dict(facts, price=9.4),
        },
    })
    with pytest.raises(ValueError, match="retained exit execution history changed"):
        engine.startup_safe_state(
            [position], [stop_order], lifecycle_trades=[changed])

    cross_facts = dict(
        facts,
        trade_id="T-RETRY-CROSS",
        order_id="STOP-RETRY-CROSS",
    )
    cross = SimpleNamespace(
        lifecycle_trade_id="T-RETRY-CROSS",
        symbol="MSFT",
        strategy_name="RossMomentumStrategyV1",
        entry_avg_price=20.0,
        stop_price=19.0,
        status="PROTECTED",
        applied_exit_executions={"IBKR-RETRY-EXIT": cross_facts},
    )
    with pytest.raises(ValueError, match="duplicate retained exit execution identity"):
        engine.startup_safe_state([], [], lifecycle_trades=[cross])


def test_startup_recovery_retry_rejects_dropped_execution_tombstone() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    lifecycle = SimpleNamespace(
        lifecycle_trade_id="T-RETRY-TOMBSTONE",
        symbol="AMD",
        strategy_name="RossMomentumStrategyV1",
        entry_avg_price=10.0,
        stop_price=9.0,
        status="PROTECTED",
        applied_exit_executions={},
        retained_exit_execution_ids={"IBKR-AMBIGUOUS-EXIT"},
    )
    position = SimpleNamespace(
        symbol="AMD", quantity=1, stop_loss_price=9.0, entry_price=10.0,
        direction="LONG", strategy_name="RossMomentumStrategyV1",
    )
    stop_order = {
        "orderId": "STOP-RETRY-TOMBSTONE", "symbol": "AMD", "orderType": "STP",
        "status": "Submitted", "side": "SELL", "quantity": 1, "stop_price": 9.0,
        "trade_id": "T-RETRY-TOMBSTONE",
    }
    assert engine.startup_safe_state(
        [position], [stop_order], lifecycle_trades=[lifecycle])["recovered"] == 1

    dropped = SimpleNamespace(**{
        **vars(lifecycle),
        "retained_exit_execution_ids": set(),
    })
    with pytest.raises(ValueError, match="retained exit execution history changed"):
        engine.startup_safe_state(
            [position], [stop_order], lifecycle_trades=[dropped])


def test_startup_recovery_rejects_normalized_exit_execution_collision() -> None:
    facts = {
        "trade_id": "T-COLLISION",
        "order_id": "STOP-COLLISION",
        "leg": "STOP",
        "quantity": 1,
        "price": 9.5,
        "time": "2026-04-15T10:00:02+00:00",
    }
    lifecycle = SimpleNamespace(
        applied_exit_executions={
            "EXEC-COLLISION": dict(facts),
            " EXEC-COLLISION ": dict(facts),
        }
    )

    with pytest.raises(ValueError, match="invalid retained exit execution history"):
        PostFillLifecycleEngine._restore_exit_executions(
            lifecycle,
            trade_id="T-COLLISION",
        )


def test_managed_trade_snapshot_serializes_retained_execution_tombstones() -> None:
    trade = _manual_trailing_trade()
    trade.retained_exit_execution_ids.update({"EXEC-B", "EXEC-A"})

    payload = trade.to_dict()

    assert payload["retained_exit_execution_ids"] == ["EXEC-A", "EXEC-B"]
    assert json.loads(json.dumps(payload))["retained_exit_execution_ids"] == ["EXEC-A", "EXEC-B"]


def test_reconciliation_detects_missing_stop_and_repairs() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-5",
        symbol="AAPL",
        side="LONG",
        filled_qty=1,
        avg_fill_price=100.0,
        strategy_id="S5",
    )
    trade = engine.get_trade("T-5")
    assert trade is not None
    trade.stop.broker_order_id = "STOP-MISSING"
    trade.target.broker_order_id = "TGT-OPEN"
    summary = engine.reconcile_orders([{"orderId": "TGT-OPEN", "status": "Submitted"}], repair=True)
    assert any(f["issue"] == "MISSING_STOP" for f in summary["findings"])
    assert not any(f["issue"] == "STOP_REPAIR_FAILED" for f in summary["findings"])
    assert summary["repaired"] == 1
    assert summary["block_new_entries"] is False
    assert len(provider.stop_calls) == 2


def test_reconciliation_detects_missing_target_and_repairs() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-6",
        symbol="AAPL",
        side="LONG",
        filled_qty=1,
        avg_fill_price=100.0,
        strategy_id="S6",
    )
    trade = engine.get_trade("T-6")
    assert trade is not None
    trade.stop.broker_order_id = "STOP-OPEN"
    trade.target.broker_order_id = "TGT-MISSING"
    summary = engine.reconcile_orders([{"orderId": "STOP-OPEN", "status": "Submitted"}], repair=True)
    assert any(f["issue"] == "MISSING_TARGET" for f in summary["findings"])
    assert not any(f["issue"] == "TARGET_REPAIR_FAILED" for f in summary["findings"])
    assert summary["repaired"] == 1
    assert summary["block_new_entries"] is False
    assert len(provider.target_calls) == 2


def test_reconciliation_holds_stale_paper_selected_stop_without_amending() -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    result = engine.activate_trade_management_after_fill(
        trade_id="T-SELECTED-STOP",
        symbol="AAPL",
        side="LONG",
        filled_qty=1,
        avg_fill_price=100.0,
        strategy_id="RossMomentumStrategyV1",
        stop_loss_price=95.0,
        preserve_selected_protection=True,
    )
    assert result["success"]
    assert engine.assess_trade_stop_protection("T-SELECTED-STOP")["protected"]

    broker_stop = {"orderId": "STOP-1", "symbol": "AAPL", "orderType": "STP",
                   "status": "Submitted", "auxPrice": 94.0}
    for stop_price in (94.0, 94.0, 95.0):
        summary = engine.reconcile_orders([{**broker_stop, "auxPrice": stop_price}])
        assert summary["block_new_entries"]
        assert summary["repaired"] == 0
        assert not engine.assess_trade_stop_protection("T-SELECTED-STOP")["protected"]
    assert provider.modify_calls == provider.cancel_calls == []
    assert len(provider.stop_calls) == 1
    assert engine.get_trade("T-SELECTED-STOP").filled_qty == 1


def test_reconciliation_failed_stop_repair_triggers_hard_failsafe(capsys) -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-STOP-FAIL",
        symbol="AAPL",
        side="LONG",
        filled_qty=1,
        avg_fill_price=100.0,
        strategy_id="S7",
    )
    trade = engine.get_trade("T-STOP-FAIL")
    assert trade is not None
    provider.fail_stop_repairs = True
    trade.stop.broker_order_id = "STOP-MISSING"
    summary = engine.reconcile_orders([], repair=True)
    assert any(f["issue"] == "MISSING_STOP" for f in summary["findings"])
    assert any(f["issue"] == "STOP_REPAIR_FAILED" for f in summary["findings"])
    assert summary["block_new_entries"] is True
    assert trade.state == PositionLifecycleState.LIFECYCLE_FAILURE
    assert "[LIFECYCLE][ILLEGAL_TRANSITION]" not in capsys.readouterr().out


def test_reconciliation_failed_target_repair_degrades_and_blocks_without_exit(capsys) -> None:
    provider = _ProviderStub()
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
    engine.activate_trade_management_after_fill(
        trade_id="T-TARGET-FAIL",
        symbol="AAPL",
        side="LONG",
        filled_qty=1,
        avg_fill_price=100.0,
        strategy_id="S8",
    )
    trade = engine.get_trade("T-TARGET-FAIL")
    assert trade is not None
    provider.fail_target_repairs = True
    trade.stop.broker_order_id = "STOP-OPEN"
    trade.target.broker_order_id = "TGT-MISSING"
    summary = engine.reconcile_orders([{"orderId": "STOP-OPEN", "status": "Submitted"}], repair=True)
    assert any(f["issue"] == "MISSING_TARGET" for f in summary["findings"])
    assert any(f["issue"] == "TARGET_REPAIR_FAILED" for f in summary["findings"])
    assert summary["block_new_entries"] is True
    assert trade.state == PositionLifecycleState.LIFECYCLE_FAILURE
    assert trade.stop is not None
    assert trade.stop.broker_order_id == "STOP-OPEN"
    assert "[LIFECYCLE][ILLEGAL_TRANSITION]" not in capsys.readouterr().out


def test_lifecycle_payload_is_serializable_for_audit() -> None:
    trade = ManagedTradeLifecycle(
        trade_id="T-9",
        symbol="QQQ",
        strategy_id="S9",
        side="LONG",
        run_mode="PAPER",
        session_label="unit",
        intended_qty=1,
        filled_qty=1,
        avg_fill_price=10.0,
    )
    payload = trade.to_dict()
    assert payload["trade_id"] == "T-9"
    assert payload["state"] == PositionLifecycleState.ENTRY_SUBMITTED.value
    assert "last_update_ts" in payload


def test_no_duplicate_exit_requests() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-DUP-EXIT",
        symbol="AMD",
        side="LONG",
        filled_qty=10,
        avg_fill_price=100.0,
        strategy_id="S10",
    )
    first = engine.evaluate_trade_management(trade_id="T-DUP-EXIT", current_price=102.5)
    second = engine.evaluate_trade_management(trade_id="T-DUP-EXIT", current_price=103.0)
    assert len(first) == 1
    assert second == []
    assert "T-DUP-EXIT" in engine._pending_exit_requests
    assert engine.get_trade("T-DUP-EXIT").state == PositionLifecycleState.EXIT_PENDING


def test_exit_lock_cleared_on_fill() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-LOCK",
        symbol="AMD",
        side="LONG",
        filled_qty=4,
        avg_fill_price=100.0,
        strategy_id="S11",
    )
    intents = engine.evaluate_trade_management(trade_id="T-LOCK", current_price=102.5)
    assert len(intents) == 1
    assert "T-LOCK" in engine._pending_exit_requests
    fill_result = engine.record_exit_fill(
        trade_id="T-LOCK",
        fill_price=102.5,
        fill_time="2026-04-16T10:00:00+00:00",
        actual_qty=2,
        exit_order_id="EXIT-1",
        reason="target_fill_broker",
    )
    assert fill_result["success"] is True
    assert fill_result["partial"] is True
    assert "T-LOCK" not in engine._pending_exit_requests


def test_partial_exit_only_once() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-PARTIAL-ONCE",
        symbol="AMD",
        side="LONG",
        filled_qty=8,
        avg_fill_price=100.0,
        strategy_id="S12",
    )
    first = engine.evaluate_trade_management(trade_id="T-PARTIAL-ONCE", current_price=102.5)
    assert len(first) == 1
    engine.record_exit_fill(
        trade_id="T-PARTIAL-ONCE",
        fill_price=102.5,
        fill_time="2026-04-16T10:01:00+00:00",
        actual_qty=4,
        exit_order_id="EXIT-2",
        reason="target_fill_broker",
    )
    second = engine.evaluate_trade_management(trade_id="T-PARTIAL-ONCE", current_price=103.0)
    assert second == []


def test_exit_flow_full_path() -> None:
    engine = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=_ProviderStub())
    engine.activate_trade_management_after_fill(
        trade_id="T-FLOW",
        symbol="AMD",
        side="LONG",
        filled_qty=6,
        avg_fill_price=100.0,
        strategy_id="S13",
    )
    intents = engine.evaluate_trade_management(trade_id="T-FLOW", current_price=99.0)
    assert len(intents) == 1
    submitted = []

    def _submit(*, intents):
        submitted.extend(intents)
        return [{"status": "submitted", "intent_id": intents[0]["intent_id"]}]

    result = engine.execute_exit_intents(intents=intents, execute_intents_fn=_submit)
    assert len(result) == 1
    assert submitted[0]["trade_id"] == "T-FLOW"
    fill_result = engine.record_exit_fill(
        trade_id="T-FLOW",
        fill_price=99.0,
        fill_time="2026-04-16T10:02:00+00:00",
        actual_qty=6,
        exit_order_id="EXIT-3",
        reason="stop_fill_broker",
    )
    assert fill_result["success"] is True
    trade = engine.get_trade("T-FLOW")
    assert trade is not None
    assert trade.state == PositionLifecycleState.EXITED
    assert trade.filled_qty == 0
