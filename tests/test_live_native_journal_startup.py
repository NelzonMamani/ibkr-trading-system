from types import SimpleNamespace

import pytest

from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.core.active_trade_registry import ActiveTradeRegistry
from src.execution.execution_engine import ExecutionEngine
from src.execution.execution_providers import IbkrExecutionProvider
from src.storage.storage_engine import StorageEngine


@pytest.mark.parametrize(
    ("stored_mode", "orders", "blocked"),
    [
        ("LIVE", {"ross-entry": {"status": "DISPATCH_UNCERTAIN"}}, True),
        ("LIVE", {}, True),
        ("PAPER", {"paper-entry": {"status": "DISPATCH_UNCERTAIN"}}, False),
        (None, {}, False),
    ],
    ids=["uncertain-live", "retained-live", "paper-only", "no-journal"],
)
def test_live_startup_reads_retained_journal_before_broker_recovery(
    isolated_runtime_schema, stored_mode, orders, blocked,
):
    state = None if stored_mode is None else {"version": 1, "mode": stored_mode, "orders": orders}
    state_id = None if stored_mode is None else f"execution.native_orders.v1:{stored_mode}"
    set_config_overrides({
        "RUN_MODE": "LIVE",
        "RUN_MODE_EFFECTIVE": "LIVE",
        "EXECUTION_ENABLED": True,
        "PERSISTENCE_BACKEND": "sqlite",
        "PERSISTENCE_ENABLED": True,
        "PERSISTENCE_SQLITE_PATH": str(isolated_runtime_schema),
    })
    storage = None
    try:
        original = StorageEngine()
        try:
            if state_id:
                original.store_execution_order_state(state_id, state, expected=None)
        finally:
            original.shutdown()

        storage = StorageEngine()
        reads = []

        def read_positions():
            reads.append("positions")
            return []

        def read_orders():
            reads.append("open_orders")
            return []

        def mutation(*args, **kwargs):
            pytest.fail("Startup unexpectedly attempted a broker mutation")

        registry = ActiveTradeRegistry()
        broker = SimpleNamespace(positions=read_positions, open_orders=read_orders, place_order=mutation)
        provider = IbkrExecutionProvider(broker, registry, run_mode=RunMode.LIVE)
        engine = ExecutionEngine(provider=provider, trade_registry=registry, storage_engine=storage)

        assert engine._native_quarantined is blocked
        assert engine.startup_recovery_complete() is not blocked
        if blocked:
            assert reads == []
            assert engine._failsafe_block_new_entries
            assert engine.startup_recovery_block_reason() == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
            assert engine._native_orders == {}
            assert engine.post_fill_lifecycle.get_trade("ross-entry") is None
        else:
            assert "positions" in reads and "open_orders" in reads
        assert registry.snapshot() == []
        if state_id:
            assert storage.fetch_management_state(state_id) == state
    finally:
        if storage is not None:
            storage.shutdown()
        set_config_overrides(None)
