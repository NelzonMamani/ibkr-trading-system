from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1] / "src"))

from config.config_resolver import set_config_overrides  # noqa: E402
from core.active_trade_registry import ActiveTrade, ActiveTradeRegistry  # noqa: E402
from core.event_collector import EventCollector  # noqa: E402
from core.stop_controller import StopController  # noqa: E402
from execution.execution_engine import ExecutionEngine  # noqa: E402
from execution.execution_providers import OrderSnapshot, PositionSnapshot  # noqa: E402
from models.execution_result import ExecutionResult  # noqa: E402
from risk.risk_engine import RiskEngine  # noqa: E402
from strategies.strategy_contracts import (  # noqa: E402
    DecisionType,
    Direction,
    StrategyRiskPayload,
    TimeInForcePolicy,
    TradeIntent,
)


class _StartupRecoveryProvider:
    def __init__(self, positions: list[object], orders: list[object] | None = None):
        self._positions = positions
        self._orders = list(orders or [])

    def name(self) -> str:
        return "STARTUP_RECOVERY_PROVIDER"

    def is_live(self) -> bool:
        return True

    def place_order(self, request):
        raise RuntimeError("not used in this test")

    def cancel(self, order_id: str):
        raise RuntimeError("not used in this test")

    def get_positions(self) -> PositionSnapshot:
        return PositionSnapshot(positions=self._positions, as_of="2026-03-26T00:00:00+00:00")

    def get_open_orders(self) -> list:
        return list(self._orders)


def _decision_without_stop(symbol: str = "AAPL"):
    payload = StrategyRiskPayload(
        strategy_id="UnitTestStrategy",
        symbol=symbol,
        intents=[
            TradeIntent(
                intent_id="intent-stop-test",
                symbol=symbol,
                direction=Direction.LONG,
                entry_model="MKT",
                stop_model="STRUCTURE",
                target_model=None,
                time_in_force_policy=TimeInForcePolicy.DAY,
                invalidations=[],
                rationale_text="unit-test",
                risk_flags=[],
            )
        ],
        decision_type=DecisionType.EMIT_INTENT,
        confidence=0.9,
        rationale_text="unit-test",
        risk_flags=[],
    )
    decision = RiskEngine(stop_controller=StopController()).evaluate_strategy_payload(payload)
    decision.decision_id = "decision-stop-test"
    decision.stop_loss_price = None
    return decision


def test_startup_recovery_restores_protected_position_once() -> None:
    set_config_overrides({"RUN_MODE": "LIVE", "EXECUTION_ENABLED": True})
    try:
        registry = ActiveTradeRegistry()
        recovered = ActiveTrade(
            symbol="MSFT",
            trader_type="MOMENTUM",
            entry_tick=100,
            entry_price=412.25,
            direction="LONG",
            quantity=3,
            strategy_name="UnitTestStrategy",
            stop_loss_price=409.50,
        )
        provider = _StartupRecoveryProvider(
            [recovered],
            [
                OrderSnapshot(
                    order_id="STOP-MSFT",
                    symbol="MSFT",
                    status="Submitted",
                    order_type="STP",
                    metadata={"stop_price": 409.50, "quantity": 3, "trade_id": "recovery:MSFT"},
                )
            ],
        )
        _ = ExecutionEngine(
            provider=provider,
            trade_registry=registry,
            event_collector=EventCollector(),
        )
        assert registry.count_active() == 1
        assert registry.get_trade("MSFT", "MOMENTUM") is not None
    finally:
        set_config_overrides(None)


def test_startup_recovery_flags_unprotected_position_and_skips_restore(capsys) -> None:
    set_config_overrides({"RUN_MODE": "LIVE", "EXECUTION_ENABLED": True})
    try:
        registry = ActiveTradeRegistry()
        unprotected = SimpleNamespace(
            symbol="TSLA",
            trader_type="MOMENTUM",
            entry_tick=1,
            entry_price=180.0,
            direction="LONG",
            quantity=2,
            strategy_name="UnitTestStrategy",
            stop_loss_price=None,
        )
        provider = _StartupRecoveryProvider([unprotected])
        _ = ExecutionEngine(
            provider=provider,
            trade_registry=registry,
            event_collector=EventCollector(),
        )
        captured = capsys.readouterr().out
        assert "[CRITICAL][UNPROTECTED_POSITION]" in captured
        assert registry.count_active() == 0
    finally:
        set_config_overrides(None)


@pytest.mark.parametrize("retained", [False, True], ids=["empty-lifecycle", "other-symbol-retained"])
def test_native_live_startup_does_not_adopt_personal_position_with_manual_stop(retained):
    from copy import deepcopy

    from ibapi.contract import Contract
    from ibapi.order import Order
    from ibapi.order_state import OrderState

    from src.config.runtime_config import RunMode
    from src.core.active_trade_registry import ActiveTradeRegistry
    from src.execution.execution_providers import IbkrExecutionProvider
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from src.execution.startup_recovery_authority import StartupRecoveryAuthority

    contract = Contract()
    contract.symbol = "TSLA"
    contract.conId = 76792991
    contract.secType = "STK"
    contract.currency = "USD"
    position = SimpleNamespace(account="U_TEST", contract=contract, symbol=contract.symbol, position=2, avgCost=180.0)

    manual_stop = Order()
    manual_stop.account = position.account
    manual_stop.clientId = 0
    manual_stop.permId = 4001
    manual_stop.action = "SELL"
    manual_stop.orderType = "STP"
    manual_stop.totalQuantity = 2
    manual_stop.auxPrice = 175.0
    status = OrderState()
    status.status = "Submitted"
    order = SimpleNamespace(orderId=401, contract=contract, order=manual_stop, orderState=status)

    def mutation_forbidden(*args, **kwargs):
        pytest.fail("ordinary LIVE startup attempted to mutate an unowned position or order")

    positions, orders, durable = [position], [order], []
    if retained:
        owned_position = deepcopy(position)
        owned_position.symbol = owned_position.contract.symbol = "MSFT"
        owned_position.contract.conId = 272093
        owned_order = deepcopy(order)
        owned_order.orderId = 402
        owned_order.contract = owned_position.contract
        owned_order.order.clientId = 71
        owned_order.order.orderRef = "PROTECT|owned-1"
        positions.append(owned_position)
        orders.append(owned_order)
        durable.append(SimpleNamespace(symbol="MSFT", lifecycle_trade_id="owned-1", stop_price=175.0))

    registry = ActiveTradeRegistry()
    broker = SimpleNamespace(positions=lambda: positions, open_orders=lambda: orders,
                             place_order=mutation_forbidden, cancel_order=mutation_forbidden)
    provider = IbkrExecutionProvider(broker, registry, run_mode=RunMode.LIVE)
    provider.place_stop_order = mutation_forbidden
    provider.cancel = mutation_forbidden
    lifecycle = PostFillLifecycleEngine(run_mode="LIVE", execution_provider=provider)
    lifecycle_store = SimpleNamespace(recover_open_state=lambda: {"open_loaded": len(durable)},
                                      get_open_lifecycle_trades=lambda: durable)
    startup = StartupRecoveryAuthority(run_mode="LIVE", provider=provider,
                                       post_fill_lifecycle=lifecycle, trade_registry=registry,
                                       trade_lifecycle_engine=lifecycle_store)

    result = startup.run()

    assert lifecycle.get_trade("recovery:TSLA") is None
    assert lifecycle.get_trade("owned-1") is None
    assert registry.snapshot() == []
    assert result.stops_adopted == 0
    assert not result.complete
    assert result.reason == "LIVE_RECOVERY_POSITION_OWNERSHIP_UNVERIFIED"


@pytest.mark.parametrize("quantity", [Decimal("0.1"), Decimal("-0.25"), Decimal("1.1")])
def test_startup_recovery_does_not_adopt_or_repair_a_fractional_snapshot(quantity, monkeypatch):
    from src.core.active_trade_registry import ActiveTradeRegistry
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from src.execution.startup_recovery_authority import StartupRecoveryAuthority

    whole = SimpleNamespace(symbol="WHOLE", position=Decimal("2"), avgCost=10, stop_loss_price=9)
    fractional = SimpleNamespace(symbol="FRACTION", position=quantity, avgCost=10, stop_loss_price=9)
    provider = _StartupRecoveryProvider([whole, fractional])

    def forbid_order_recovery():
        pytest.fail("fractional snapshot must refuse before reading or repairing orders")

    monkeypatch.setattr(provider, "get_open_orders", forbid_order_recovery)
    registry = ActiveTradeRegistry()
    lifecycle = PostFillLifecycleEngine(run_mode="PAPER")
    authority = StartupRecoveryAuthority(
        run_mode="PAPER",
        provider=provider,
        post_fill_lifecycle=lifecycle,
        trade_registry=registry,
    )

    result = authority.run()

    assert result.reason == "BROKER_POSITION_QUANTITY_UNSUPPORTED"
    assert not result.complete and result.positions_count == 2
    assert registry.snapshot() == []
    assert lifecycle.get_trade("recovery:WHOLE") is None
    assert lifecycle.get_trade("recovery:FRACTION") is None


def test_real_cold_recovery_restores_native_stop_execution_identity(isolated_runtime_schema):
    from src.config.config_resolver import set_config_overrides as set_src_config_overrides
    from src.core.active_trade_registry import ActiveTradeRegistry as SrcActiveTradeRegistry
    from src.core.engines.trade_lifecycle_engine import LifecycleEvent, TradeLifecycleEngine
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from src.execution.startup_recovery_authority import StartupRecoveryAuthority
    from src.storage.storage_engine import StorageEngine

    set_src_config_overrides({
        "RUN_MODE": "PAPER",
        "RUN_MODE_EFFECTIVE": "PAPER",
        "PERSISTENCE_ENABLED": True,
        "PERSISTENCE_BACKEND": "sqlite",
        "PERSISTENCE_SQLITE_PATH": str(isolated_runtime_schema),
        "PERSIST_FLUSH_EACH_CYCLE": True,
    })
    original_storage = StorageEngine()
    prior_run = original_storage.run_id
    try:
        canonical = TradeLifecycleEngine(original_storage)
        entry_identity = {
            "root_order_id": "ROSS-COLD-STOP",
            "account": "DU_SYNTHETIC",
            "strategy_name": "RossMomentumStrategyV1",
            "native_order_id": "1001",
            "client_id": 71,
            "connection_epoch": 1,
            "con_id": 123456,
            "symbol": "AMD",
            "side": "LONG",
        }
        entry = LifecycleEvent(
            event_id="cold-entry",
            lifecycle_trade_id="ROSS-COLD-STOP",
            symbol="AMD",
            side="LONG",
            event_type="ENTRY_FILL",
            quantity=10,
            price=10.0,
            timestamp="2026-04-15T10:00:00+00:00",
            order_id="1001",
            execution_id="IBKR-ENTRY-COLD",
            source="native_cached_fill",
            metadata={"feedback_id": "cold-entry-feedback"},
        )
        canonical.apply_event(
            entry,
            strategy_name="RossMomentumStrategyV1",
            stop_price=9.0,
            strict=True,
            native_identity=entry_identity,
            expected_quantity=0,
        )
        canonical.complete_native_feedback("cold-entry-feedback")

        stop_identity = dict(entry_identity, native_order_id="2001")
        stop_exit = LifecycleEvent(
            event_id="cold-stop-partial",
            lifecycle_trade_id="ROSS-COLD-STOP",
            symbol="AMD",
            side="LONG",
            event_type="STOP_EXIT",
            quantity=4,
            price=9.5,
            timestamp="2026-04-15T10:00:02+00:00",
            order_id="2001",
            execution_id="IBKR-EXIT-COLD",
            source="native_cached_fill",
            metadata={"feedback_id": "cold-stop-feedback", "exit_leg": "STOP"},
        )
        canonical.apply_event(
            stop_exit,
            strategy_name="RossMomentumStrategyV1",
            strict=True,
            native_identity=stop_identity,
            expected_quantity=10,
        )
        canonical.complete_native_feedback("cold-stop-feedback")
        assert canonical.get_trade("ROSS-COLD-STOP").quantity_open == 6
        durable_before = original_storage.fetch_trade_lifecycle_events(run_id=prior_run)
    finally:
        original_storage.shutdown()

    cold_storage = StorageEngine()
    try:
        fresh_canonical = TradeLifecycleEngine(cold_storage)
        position = SimpleNamespace(
            symbol="AMD",
            quantity=6,
            entry_price=10.0,
            stop_loss_price=9.0,
            direction="LONG",
            trader_type="MOMENTUM",
            strategy_name="RossMomentumStrategyV1",
        )
        stop_order = OrderSnapshot(
            order_id="2001",
            symbol="AMD",
            status="Submitted",
            order_type="STP",
            metadata={
                "stop_price": 9.0,
                "quantity": 6,
                "side": "SELL",
                "trade_id": "ROSS-COLD-STOP",
            },
        )
        provider = _StartupRecoveryProvider([position], [stop_order])
        post_fill = PostFillLifecycleEngine(run_mode="PAPER", execution_provider=provider)
        authority = StartupRecoveryAuthority(
            run_mode="PAPER",
            provider=provider,
            post_fill_lifecycle=post_fill,
            trade_registry=SrcActiveTradeRegistry(),
            trade_lifecycle_engine=fresh_canonical,
        )

        result = authority.run()
        assert result.complete, result
        recovered = post_fill.get_trade("ROSS-COLD-STOP")
        assert recovered is not None and recovered.filled_qty == 6
        assert recovered.applied_exit_executions == {
            "IBKR-EXIT-COLD": {
                "trade_id": "ROSS-COLD-STOP",
                "order_id": "2001",
                "leg": "STOP",
                "quantity": 4,
                "price": 9.5,
                "time": "2026-04-15T10:00:02+00:00",
            }
        }
        before = recovered.to_dict()
        duplicate = post_fill.handle_broker_callback({
            "event_type": "execDetails",
            "order_id": "2001",
            "execId": "IBKR-EXIT-COLD",
            "shares": 4,
            "price": 9.5,
            "time": "2026-04-15T10:00:02+00:00",
        })
        conflict = post_fill.handle_broker_callback({
            "event_type": "execDetails",
            "order_id": "2001",
            "execId": "IBKR-EXIT-COLD",
            "shares": 4,
            "price": 9.4,
            "time": "2026-04-15T10:00:02+00:00",
        })
        assert duplicate.get("duplicate_execution") is True
        assert conflict == {
            "handled": False,
            "trade_id": "ROSS-COLD-STOP",
            "error": "conflicting_execution_identity",
        }
        assert recovered.to_dict() == before
        assert cold_storage.fetch_trade_lifecycle_events(run_id=prior_run) == durable_before
    finally:
        cold_storage.shutdown()
        set_src_config_overrides(None)


@pytest.mark.parametrize("order_type,target_order_id,expected_leg", [
    ("STP", None, "STOP"),
    ("LMT", "2001", "TARGET"),
    ("LMT", "OTHER", "OTHER"),
])
def test_native_feedback_records_explicit_exit_leg(order_type, target_order_id, expected_leg):
    from src.execution.execution_engine import ExecutionEngine as SrcExecutionEngine

    root = {
        "request": {
            "strategy_name": "RossMomentumStrategyV1",
            "symbol": "AMD",
            "stop_loss_price": 9.0,
        },
        "account": "DU_SYNTHETIC",
        "native_client_id": 71,
        "native_connection_epoch": 1,
        "security_id": 123456,
    }
    child = {
        "protection_parent_order_id": "ROOT",
        "broker_order_id": "2001",
        "notional": "0",
    }
    life = SimpleNamespace(
        filled_qty=1,
        target=(
            SimpleNamespace(broker_order_id=target_order_id)
            if target_order_id is not None else None
        ),
    )
    owner = SimpleNamespace(
        _native_orders={"ROOT": root},
        post_fill_lifecycle=SimpleNamespace(get_trade=lambda _trade_id: life),
        _native_feedback_orders=lambda: [],
        _trade_lifecycle_engine=None,
    )
    request = SimpleNamespace(direction="SELL", order_type=order_type)

    row = SrcExecutionEngine._prepare_native_feedback(
        owner,
        None,
        "CHILD",
        child,
        request,
        {"avgFillPrice": 9.5},
        0,
        1,
        None,
    )

    assert row["event_type"] == ("STOP_EXIT" if order_type == "STP" else "PARTIAL_EXIT")
    assert row["exit_leg"] == expected_leg


def test_execution_resolves_stop_loss_when_missing_in_paper_mode() -> None:
    set_config_overrides({"RUN_MODE": "PAPER", "EXECUTION_ENABLED": True})
    try:
        engine = ExecutionEngine(event_collector=EventCollector(), stop_controller=StopController())
        engine.current_tick = 7
        result: ExecutionResult = engine.execute_trade(_decision_without_stop())
        assert result.stop_loss_price is not None
        assert result.status in {"SIMULATED", "REJECTED", "EXPIRED", "BLOCKED", "PARTIAL", "FULL", "NOT_FILLED"}
    finally:
        set_config_overrides(None)


# This child deliberately imports the canonical src modules.  The older tests
# above also exercise legacy import aliases; none of their fixtures or patched
# startup/recovery outcomes cross this fresh interpreter boundary.
_NATIVE_CORE_COLD_START_CHILD = r'''
import copy
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import threading
import traceback
from datetime import datetime, timezone
from types import SimpleNamespace as NS

database_path, facts_path, report_path, fault = sys.argv[1:]
progress_path = Path(report_path).with_name('child-progress.json')
facts = json.loads(Path(facts_path).read_text(encoding='utf-8'))
observe_pristine_cycle = bool(facts.get('observe_pristine_readonly_cycle')
                              or facts.get('observe_pristine_paper_cycle'))
base_external_facts = {key: copy.deepcopy(value) for key, value in facts.items()
                       if key != 'cycle_scenarios'}
current_external_facts = copy.deepcopy(base_external_facts)
external_fault = fault
report = {'pid': os.getpid(), 'parent_pid': os.getppid(), 'fault': fault,
          'constructor_complete': False, 'constructor_count': 0,
          'cycle_attempted': False, 'scenarios': [],
          'sdk_attempts': [], 'wire_attempts': [], 'native_read_requests': [], 'network_attempts': [],
          'cached_order_status_reads': [], 'cycles': [], 'cleanup': {},
          'external_provider_calls': [], 'external_history_calls': [],
          'availability_witness_calls': [],
          'stage': 'BOOTSTRAP'}
def write_child_json(destination, payload):
    destination = Path(destination)
    staged = destination.with_suffix('.partial')
    staged.write_text(json.dumps(payload, sort_keys=True, default=str), encoding='utf-8')
    staged.replace(destination)

def record_phase(stage, *, progress_only=False):
    if not progress_only:
        report['stage'] = stage
    try:
        write_child_json(progress_path, {
            'pid': report['pid'], 'parent_pid': report['parent_pid'], 'stage': stage,
        })
    except OSError:
        # Progress is diagnostic. The same constructor, cleanup and evidence
        # assertions must run if the optional checkpoint cannot be saved.
        pass

# Publish a bounded checkpoint separately from the evidence that assertions use.
# If supervision interrupts the child, the last completed write stays readable.
write_child_json(report_path, report)
record_phase('BOOTSTRAP')
core = None
client = None
manager = None
first_sdk_source = None
first_sdk_patcher = None
native_scanner_loop = None

class SyntheticWriteBoundary(BaseException):
    pass

class ForbiddenExternalIO(BaseException):
    pass

def deny_network(operation):
    def forbidden(*args, **kwargs):
        report['network_attempts'].append({'operation': operation})
        raise ForbiddenExternalIO('COLD_CORE_REAL_NETWORK_FORBIDDEN:' + operation)
    return forbidden

no_network = deny_network('socket.connect')

def plain(value):
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [plain(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, 'value'):
        return plain(value.value)
    if hasattr(value, '__dict__'):
        return plain(vars(value))
    return value

def database_snapshot():
    # Read the real owner's committed rows through a separate read-only handle.
    connection = sqlite3.connect('file:' + database_path + '?mode=ro', uri=True)
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        result = {}
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            cursor = connection.execute('SELECT * FROM ' + quoted)
            columns = [column[0] for column in cursor.description]
            rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
            result[table] = sorted(rows, key=lambda row: json.dumps(row, sort_keys=True, default=str))
        return result
    finally:
        connection.close()

def exception_record(exc):
    return {'type': type(exc).__name__, 'message': str(exc),
            'traceback': traceback.format_exc()}

def native_namespace(snapshot):
    rows = snapshot.get('position_lifecycle_transitions', [])
    row = next((row for row in rows if row.get('transition_id') ==
                'execution.native_orders.v1:PAPER'), None)
    if row is None:
        return None
    try:
        return json.loads(row['reason'])
    except (ValueError, TypeError):
        return {'corrupt_retained_raw': row.get('reason')}

def engine_snapshot(engine):
    recovery = getattr(engine, 'startup_recovery_result', None)
    return plain({
        'startup_recovery_state': getattr(engine, 'startup_recovery_state', None),
        'startup_recovery_result': recovery,
        'native_loaded': getattr(engine, '_native_loaded', None),
        'native_quarantined': getattr(engine, '_native_quarantined', None),
        'failsafe_block_new_entries': getattr(engine, '_failsafe_block_new_entries', None),
        'native_state': getattr(engine, '_native_state', None),
        'native_orders': getattr(engine, '_native_orders', None),
        'position_records': getattr(engine, 'position_records', None),
        'post_fill': engine.post_fill_lifecycle.snapshot(),
        'capital_reserved': engine.capital_authority.total_reserved_capital,
        'capital_used': engine.capital_authority.total_used_exposure,
        'capital_recovery_failed': engine.capital_authority.recovery_failed,
        'capital_reservations': engine.capital_authority.active_reservations,
        'allocation_reservations': engine.strategy_allocation_authority.active_reservations,
        'allocation_used_by_strategy': engine.strategy_allocation_authority._used_exposure_by_strategy,
        'allocation_open_positions': engine.strategy_allocation_authority._open_positions_by_strategy,
        'daily_risk_state': engine.daily_risk_governor.state,
        'daily_risk_decision': engine.daily_risk_governor.last_decision,
        'capital_scope': engine.capital_authority.capital_scope,
        'capital_writer_present': engine.capital_authority._capital_writer is not None,
        'canonical_trades': {key: engine._trade_lifecycle_engine.get_trade(key)
            for key in engine._native_orders} if engine._trade_lifecycle_engine is not None else {},
        'protection': {key: engine.post_fill_lifecycle.assess_trade_stop_protection(key)
            for key in engine._native_orders if engine.post_fill_lifecycle.get_trade(key) is not None},
        'registry': engine.trade_registry.snapshot(),
        'managed_positions': (engine.relationship_manager.snapshot_positions()
            if getattr(engine, 'relationship_manager', None) is not None else {}),
        'seen_exec_ids': sorted(getattr(
            getattr(engine, 'relationship_manager', None), '_seen_exec_ids', set())),
    })

def native_shutdown_snapshot(core, provided_positions, provided_orders):
    """Observe retained ownership separately from local connection availability."""
    engine = core.execution_engine
    strategies = {row['request'].get('strategy_name') for row in engine._native_orders.values()}
    return plain(dict(engine=engine_snapshot(engine), database=database_snapshot(),
        allocation_used_by_strategy={name:engine.strategy_allocation_authority.strategy_used_exposure(name)
            for name in strategies if name},
        supplied_positions=provided_positions, supplied_open_orders=provided_orders,
        manager_has_original_client=manager.existing_client is client,
        client_stop_event_set=client._stop_event.is_set()))

def validate_pristine_native_ack_shutdown_ownership(*, before, parent, root_id, plan,
        provided_positions, provided_orders, callbacks, dispatches, cycles):
    """Observe the unfilled native request and its real reservation binding."""
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('NATIVE_GRACEFUL_SHUTDOWN_ACK_PRECONDITION:' + reason)
    request = parent['request']
    require(len(cycles) == 1 and [row['role'] for row in dispatches] == ['entry']
        and dispatches[0]['root_id'] == root_id
        and str(dispatches[0]['native_id']) == str(parent.get('broker_order_id'))
        and not callbacks and not provided_positions and len(provided_orders) == 1, 'ACK_ONLY')
    working = provided_orders[0]
    contract = getattr(working,'contract',None)
    order = getattr(working,'order',None)
    require(str(getattr(working,'orderId',None)) == str(parent.get('broker_order_id'))
        and getattr(contract,'conId',None) == plan['con_id'] and getattr(contract,'symbol',None) == plan['symbol']
        and getattr(contract,'currency',None) == plan['currency'] and getattr(contract,'exchange',None) == plan['exchange']
        and getattr(order,'orderType',None) == 'MKT' and getattr(order,'action',None) == 'BUY'
        and getattr(order,'totalQuantity',None) == 1 and getattr(order,'parentId',None) == 0
        and getattr(order,'orderRef',None) == root_id and getattr(order,'account',None) == plan['account']
        and getattr(order,'clientId',None) == plan['client_id']
        and getattr(getattr(working,'orderState',None),'status',None) == 'Submitted', 'WORKING_ENTRY')
    require(type(parent.get('requested')) is int and parent['requested'] == 1
        and type(parent.get('filled')) is int and parent['filled'] == 0
        and parent.get('terminal') is False and not parent.get('protection_confirmed')
        and not parent.get('cached_update_in_progress') and parent.get('notional') == 0
        and parent.get('mode') == 'PAPER' and parent.get('account') == plan['account']
        and parent.get('native_client_id') == plan['client_id']
        and parent.get('native_connection_epoch') == plan['epoch']
        and parent.get('symbol') == plan['symbol'] and parent.get('side') in {'LONG','BUY'}
        and isinstance(parent.get('decision_id'),str) and bool(parent['decision_id']), 'RETAINED_REQUEST')
    require(request.get('client_order_id') == root_id and request.get('symbol') == plan['symbol']
        and request.get('quantity') == 1 and request.get('direction') == parent['side']
        and request.get('setup_family_id') == 'PREMARKET_HIGH_BREAK'
        and request.get('stop_loss_price') == plan['stop_price']
        and request.get('invalidation_level') == plan['entry_price']
        and request.get('take_profit_price') is None and bool(request.get('target_model'))
        and bool(request.get('setup_metadata')) and not request.get('relationship_context'), 'NATIVE_CONTRACT')
    require(before['capital_used'] == 0 and before['capital_reserved'] == plan['entry_price']
        and not before['position_records'] and not before['registry'] and not before['managed_positions']
        and not before['post_fill'] and not before['protection']
        and before['canonical_trades'].get(root_id) is None
        and len(before['capital_reservations']) == len(before['allocation_reservations']) == 1,
        'UNFILLED_OWNERS')
    capital = next(iter(before['capital_reservations'].values()))
    allocation = next(iter(before['allocation_reservations'].values()))
    require(isinstance(capital.get('decision_id'),str) and bool(capital['decision_id'])
        and isinstance(allocation.get('decision_id'),str) and bool(allocation['decision_id'])
        and allocation.get('global_capital_decision_id') == capital['decision_id'], 'ALLOCATION_BINDING')
    for reservation in (capital,allocation):
        require(reservation.get('order_id') == root_id and reservation.get('symbol') == request['symbol']
            and reservation.get('side') == request['direction'].upper()
            and reservation.get('strategy_id','').upper() == request['strategy_name'].upper()
            and reservation.get('run_mode') == 'PAPER' and reservation.get('status') == 'ACTIVE'
            and type(reservation.get('quantity')) is int and reservation['quantity'] == 1
            and type(reservation.get('remaining_quantity')) is int and reservation['remaining_quantity'] == 1
            and reservation.get('filled_quantity') == 0 and reservation.get('exposure_notional') == 0
            and reservation.get('notional') == reservation.get('remaining_notional') == plan['entry_price'],
            'RESERVATION')

def observe_pristine_native_graceful_shutdown(core, provided_positions, provided_orders):
    """Call actual shutdown only after explicit ACK-only or protected PAPER facts.

    This observer never repairs a mutation, supplies a fill, clears ownership or
    interprets disconnection as flat. The parent test asserts the desired truth
    invariant; an actual legacy failure remains a failed reproduction.
    """
    probe = dict(attempted=False, verify_empty_calls=[])
    report['native_graceful_shutdown'] = probe
    if core is None:
        raise ForbiddenExternalIO('NATIVE_GRACEFUL_SHUTDOWN_NO_CORE')
    probe['before'] = native_shutdown_snapshot(core,provided_positions,provided_orders)
    engine = core.execution_engine
    before = probe['before']['engine']
    ack_only = facts.get('observe_pristine_native_ack_graceful_shutdown') is True
    roots = [(key,row) for key,row in before['native_orders'].items() if row.get('side') in {'LONG','BUY'}]
    if (os.environ.get('EXECUTION_ENV') != 'TEST' or core.run_mode.value != 'PAPER'
            or not facts.get('observe_pristine_paper_cycle') or not engine.provider.is_live() or len(roots) != 1
            or report.get('native_before') is not None or report['after_constructor']['native_state'] is not None
            or not report.get('cycles') or any(row.get('result') is not True or row.get('exception')
                for row in report['cycles'])
            or [row['role'] for row in report['synthetic_memory_dispatches']] != (['entry'] if ack_only else ['entry','stop'])
            or before['capital_scope'] is not None or before['capital_writer_present']
            or before['native_quarantined'] or before['startup_recovery_state'] != 'RECOVERY_COMPLETE'):
        raise ForbiddenExternalIO('NATIVE_GRACEFUL_SHUTDOWN_PROTECTED_PRECONDITION')
    root_id,parent = roots[0]
    plan = facts['paper_memory_plan']
    life = before['post_fill'].get(root_id)
    canonical = before['canonical_trades'].get(root_id)
    if ack_only:
        validate_pristine_native_ack_shutdown_ownership(before=before,parent=parent,root_id=root_id,plan=plan,
            provided_positions=provided_positions,provided_orders=provided_orders,
            callbacks=report['paper_execution_callbacks'],dispatches=report['synthetic_memory_dispatches'],
            cycles=report['cycles'])
    elif (not parent.get('terminal') or parent.get('filled') != 1 or not parent.get('protection_confirmed')
            or parent.get('cached_update_in_progress') or parent['request'].get('setup_family_id') != 'PREMARKET_HIGH_BREAK'
            or parent['request'].get('relationship_context')
            or life is None or life['filled_qty'] != 1 or not before['protection'][root_id]['protected']
            or canonical is None or canonical['quantity_open'] != 1 or canonical['quantity_closed'] != 0
            or before['capital_used'] != plan['fill_price']
            or before['capital_reserved'] != 0 or before['capital_reservations'] or before['allocation_reservations']
            or len(before['registry']) != 1 or len(provided_positions) != 1 or provided_positions[0].position != 1
            or provided_positions[0].symbol != plan['symbol'] or provided_positions[0].con_id != plan['con_id']
            or provided_positions[0].account != plan['account'] or provided_positions[0].avgCost != plan['fill_price']
            or len(provided_orders) != 1 or provided_orders[0].order.orderType != 'STP'
            or provided_orders[0].contract.conId != plan['con_id'] or provided_orders[0].contract.symbol != plan['symbol']
            or provided_orders[0].order.action != 'SELL' or provided_orders[0].order.totalQuantity != 1
            or provided_orders[0].order.auxPrice != plan['stop_price']
            or str(provided_orders[0].orderId) != str(life['stop']['broker_order_id'])
            or str(provided_orders[0].order.parentId) != str(parent['broker_order_id'])
            or provided_orders[0].order.orderRef != 'PROTECT|' + root_id
            or any(row.get('leg') != 'entry' for row in report['paper_execution_callbacks'])):
        raise ForbiddenExternalIO('NATIVE_GRACEFUL_SHUTDOWN_OWNERSHIP_PRECONDITION')
    actual_verify_empty = core.trade_registry.verify_empty
    def observed_shutdown_verify_empty(*args,**kwargs):
        result = actual_verify_empty(*args,**kwargs)
        probe['verify_empty_calls'].append(dict(result=result,registry=plain(core.trade_registry.snapshot())))
        return result
    core.trade_registry.verify_empty = observed_shutdown_verify_empty
    events_before = len(core.event_collector.snapshot_all())
    probe['mutation_attempts_before'] = mutation_snapshot()
    probe['attempted'] = True
    try:
        from src.core.stop_controller import StopMode
        core._shutdown(StopMode.GRACEFUL)
    except BaseException as exc:
        probe['exception'] = exception_record(exc)
    finally:
        core.trade_registry.verify_empty = actual_verify_empty
        probe['after'] = native_shutdown_snapshot(core,provided_positions,provided_orders)
        proof = getattr(core,'shutdown_evidence',None)
        probe['shutdown_evidence'] = plain(proof.payload()) if proof is not None else None
        probe['events'] = plain(core.event_collector.snapshot_all()[events_before:])
        probe['mutation_attempts_after'] = mutation_snapshot()

def pristine_paper_quantity(plan):
    """Default one; the bounded partial-accounting proof may enroll two."""
    quantity = plan.get('quantity',1)
    if type(quantity) is not int or quantity not in {1,2}:
        raise ForbiddenExternalIO('PRISTINE_PAPER_QUANTITY_CERTIFICATE:SIZE')
    if quantity == 2:
        from src.config.config_resolver import get_config, get_ross_synthetic_requested_base_size
        supplied = globals().get('facts',{})
        try:
            enrolled = (supplied.get('observe_pristine_paper_cycle') is True
                and supplied.get('observe_pristine_paper_partial_accounting') is True
                and os.environ.get('EXECUTION_ENV') == 'TEST'
                and get_ross_synthetic_requested_base_size() == 8
                and type(get_config('RISK_MAX_POSITION_SIZE')) is int
                and get_config('RISK_MAX_POSITION_SIZE') == 2)
        except Exception:
            enrolled = False
        if not enrolled:
            raise ForbiddenExternalIO('PRISTINE_PAPER_QUANTITY_CERTIFICATE:ENROLLMENT')
    return quantity

def validate_pristine_paper_memory_write(*, actual_client, expected_client, core,
        plan, dispatches, native_id, contract, native, committed, risk_rows, now, max_scope_age):
    """Observe actual owners before an exclusively in-memory external ACK.

    This is a fixture boundary, not execution permission. The ordinary submit
    owner and its final read-only guard have already run before this function.
    No SDK encoder or underlying transport is called by the memory boundary.
    """
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_PAPER_MEMORY_CERTIFICATE:' + reason)
    quantity = pristine_paper_quantity(plan)
    require(actual_client is expected_client and core is not None, 'CLIENT')
    engine = core.execution_engine
    scope = engine._native_scope
    require(core.run_mode.value == engine.run_mode.value == 'PAPER'
        and os.environ.get('EXECUTION_ENV') == 'TEST', 'MODE')
    require(scope is not None and scope[0] == plan['account'] and scope[1] is expected_client
        and 0 <= (now-scope[2]).total_seconds() <= max_scope_age
        and expected_client.client_id == plan['client_id']
        and expected_client._position_connection_epoch == plan['epoch']
        and expected_client.isConnected() and not expected_client.readonly_enabled, 'SCOPE')
    require(engine.capital_authority.capital_scope is None
        and engine.capital_authority._capital_writer is None
        and not engine._native_quarantined and engine.startup_recovery_complete(), 'OWNER')
    require(committed == engine._native_state
        and committed == dict(version=1, mode='PAPER', orders=engine._native_orders), 'DURABLE')
    require(len(engine._native_orders) == 1 and type(native_id) is int and native_id > 0
        and native_id not in [row['native_id'] for row in dispatches], 'UNIQUE')
    root_id, parent = next(iter(engine._native_orders.items()))
    request = parent['request']
    require(parent['account'] == plan['account'] and parent['native_client_id'] == plan['client_id']
        and parent['native_connection_epoch'] == plan['epoch']
        and request['client_order_id'] == root_id and request['symbol'] == plan['symbol']
        and request['quantity'] == parent['requested'] == quantity
        and request['setup_family_id'] == plan.get('setup_family', 'PREMARKET_HIGH_BREAK')
        and not request['relationship_context'] and request['setup_metadata']
        and request['stop_loss_price'] == plan['stop_price']
        and request['invalidation_level'] == plan.get('invalidation_price', plan['entry_price'])
        and request['take_profit_price'] is None and request['target_model'], 'REQUEST')
    matched = [row for row in risk_rows if row['decision']['decision_id'] == parent['decision_id']]
    require(len(matched) == 1 and matched[0]['decision']['allowed'] is True
        and matched[0]['decision']['max_position_size'] == quantity
        and matched[0]['intent']['entry_price'] == plan['entry_price']
        and matched[0]['intent']['setup_metadata'] == request['setup_metadata']
        and matched[0]['intent']['target_model'] == request['target_model'], 'RISK')
    if quantity == 2:
        require(type(matched[0]['intent'].get('quantity')) is int
            and quantity <= matched[0]['intent']['quantity'] <= 8, 'PRODUCER_REQUEST')
    require(contract.symbol == plan['symbol'] and contract.secType == 'STK'
        and contract.currency == plan['currency'] and contract.exchange == plan['exchange']
        and contract.conId in (0, plan['con_id'])
        and not isinstance(native.totalQuantity, bool) and native.totalQuantity == quantity, 'SECURITY_SIZE')
    if not dispatches:
        scoped_entry = matched[0]['decision'].get('evaluated_limits', {}).get(
            'capital_source') == 'IBKR_ACCOUNT_CAPITAL'
        order_identity = ((native.account, native.orderRef) == (plan['account'], root_id)
            if scoped_entry else not native.orderRef)
        entry_type = plan.get('entry_order_type', 'MKT')
        require(native.action == 'BUY' and native.orderType == request['order_type'] == entry_type
            and (entry_type != 'LMT' or native.lmtPrice == request['limit_price'] == plan['entry_price'])
            and native.parentId == 0 and order_identity
            and parent['status'] == 'DISPATCH_UNCERTAIN' and parent['broker_order_id'] is None
            and parent['filled'] == 0 and not parent['terminal'], 'ENTRY')
        reservations = list(engine.capital_authority.active_reservations.values())
        allocations = list(engine.strategy_allocation_authority.active_reservations.values())
        require(len(reservations) == len(allocations) == 1, 'RESERVATION_COUNT')
        capital, allocation = reservations[0], allocations[0]
        # Risk, capital and strategy allocation issue different decisions. The
        # existing order binding and allocation's global-capital link join them;
        # the retained native parent carries only the original Risk decision.
        require(isinstance(capital.decision_id,str) and capital.decision_id
            and isinstance(allocation.decision_id,str) and allocation.decision_id
            and allocation.global_capital_decision_id == capital.decision_id, 'RESERVATION_LINK')
        bounded_spend = plan.get('entry_spend', quantity * plan['entry_price'])
        for reservation in (capital,allocation):
            require(reservation.order_id == root_id and reservation.symbol == request['symbol']
                and reservation.side == request['direction'].upper()
                and reservation.strategy_id.upper() == request['strategy_name'].upper()
                and reservation.run_mode == 'PAPER' and reservation.status == 'ACTIVE'
                and type(reservation.quantity) is int and reservation.quantity == quantity
                and type(reservation.remaining_quantity) is int and reservation.remaining_quantity == quantity
                and reservation.filled_quantity == 0 and reservation.exposure_notional == 0
                and reservation.notional == reservation.remaining_notional == bounded_spend, 'RESERVATION_BINDING')
        require(engine.capital_authority.total_reserved_capital == bounded_spend
            and engine.capital_authority.total_used_exposure == 0
            and not engine.position_records and not engine.trade_registry.snapshot(), 'RESERVATION')
        role = 'entry'
    else:
        require(len(dispatches) == 1 and dispatches[0]['role'] == 'entry'
            and native.action == 'SELL' and native.orderType == 'STP'
            and native.auxPrice == plan['stop_price']
            and native.parentId == dispatches[0]['native_id']
            and native.orderRef == 'PROTECT|' + root_id
            and parent['broker_order_id'] == str(dispatches[0]['native_id'])
            and parent.get('cached_update_in_progress') == dict(filled=quantity, remaining=0,
                status='FILLED', average_price=plan['fill_price']), 'STOP')
        # Initial protection is installed within factual accounting, before
        # canonical completion/terminal native progress. Observe that ordering;
        # do not manufacture terminal-accounted state to satisfy this boundary.
        position = engine.position_records.get(root_id, {})
        life = engine.post_fill_lifecycle.get_trade(root_id)
        require(position.get('filled_qty') == quantity and position.get('entry_price') == plan['fill_price']
            and engine.capital_authority.total_used_exposure == quantity*plan['fill_price']
            and engine.capital_authority.total_reserved_capital == 0
            and life is not None and life.filled_qty == quantity
            and life.avg_fill_price == plan['fill_price']
            and life.selected_stop_price == plan['stop_price'] and life.stop.status == 'PENDING_SUBMIT', 'ACCOUNTING')
        executions = expected_client.cached_native_executions(dispatches[0]['native_id'])
        require(len(executions) == 1, 'EXECUTION_COVERAGE')
        execution = executions[0]
        require(execution['orderId'] == dispatches[0]['native_id']
            and execution['account'] == plan['account'] and execution['clientId'] == plan['client_id']
            and execution['connection_epoch'] == plan['epoch'] and execution['conId'] == plan['con_id']
            and execution['symbol'] == plan['symbol'] and execution['side'] == 'BOT'
            and execution['shares'] == execution['cumQty'] == quantity
            and float(execution['price']) == float(execution['avgPrice']) == plan['fill_price']
            and execution['timestamp_utc'] <= now, 'EXECUTION_BINDING')
        positions = expected_client.positions()
        require(len(positions) == 1 and positions[0].symbol == plan['symbol']
            and positions[0].position == quantity
            and getattr(positions[0], 'con_id', getattr(getattr(positions[0], 'contract', None),
                'conId', None)) == plan['con_id']
            and positions[0].account == plan['account'] and positions[0].avgCost == plan['fill_price'], 'POSITION_FACT')
        role = 'stop'
    return root_id, role

def validate_pristine_paper_market_fact(*, plan, quote, now, max_age):
    """Accept raw quote facts only; actual source callbacks still build quotes."""
    import math
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_PAPER_MARKET_CERTIFICATE:' + reason)
    require(isinstance(quote,dict) and set(quote) == {
        'symbol','con_id','bid','ask','last_price','quote_timestamp_utc'}, 'FIELDS')
    require(quote['symbol'] == plan['symbol'] and type(quote['con_id']) is int
        and quote['con_id'] == plan['con_id'], 'SECURITY')
    require(all(type(quote[key]) in (int,float) and math.isfinite(quote[key])
        and quote[key] > 0 for key in ('bid','ask','last_price')), 'PRICE')
    require(quote['bid'] <= quote['last_price'] <= quote['ask'], 'SPREAD')
    stamp = datetime.fromisoformat(quote['quote_timestamp_utc'])
    require(stamp.tzinfo is not None and 0 <= (now-stamp).total_seconds() <= max_age, 'TIME')
    return {key:value for key,value in quote.items() if key not in {'symbol','con_id'}}

def validate_pristine_paper_execution_fact(*, actual_client, expected_client, core,
        plan, dispatches, raw, now):
    """Bind supplied financial callbacks to the already dispatched native leg."""
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_PAPER_EXECUTION_CERTIFICATE:' + reason)
    quantity = pristine_paper_quantity(plan)
    require(actual_client is expected_client and core is not None
        and os.environ.get('EXECUTION_ENV') == 'TEST', 'CLIENT')
    engine = core.execution_engine
    require(core.run_mode.value == engine.run_mode.value == 'PAPER'
        and engine._native_callback_client() is expected_client
        and expected_client.isConnected() and expected_client.client_id == plan['client_id']
        and expected_client._position_connection_epoch == plan['epoch'], 'SCOPE')
    require(isinstance(raw,dict) and set(raw) == {'leg','contract','execution','status'}, 'FIELDS')
    matches = [row for row in dispatches if row['role'] == raw['leg']]
    require(len(matches) == 1 and raw['leg'] in {'entry','stop'}, 'LEG')
    bound = matches[0]
    entries = [row for row in dispatches if row['role'] == 'entry']
    require(len(entries) == 1 and bound['root_id'] == entries[0]['root_id']
        and bound['root_id'] in engine._native_orders, 'ROOT')
    contract = raw['contract']; execution = raw['execution']; status = raw['status']
    require(contract == dict(symbol=plan['symbol'],conId=plan['con_id'],exchange=plan['exchange'],
        currency=plan['currency'],secType='STK'), 'SECURITY')
    require(set(execution) - {'permId'} == {'execId','acctNumber','clientId','side','shares','cumQty',
        'price','avgPrice','time'} and isinstance(execution['execId'],str) and execution['execId']
        and execution['acctNumber'] == plan['account'] and type(execution['clientId']) is int
        and execution['clientId'] == plan['client_id']
        and ('permId' not in execution or type(execution['permId']) is int and execution['permId'] > 0), 'IDENTITY')
    require(type(execution['shares']) is int and type(execution['cumQty']) is int
        and 1 <= execution['shares'] == execution['cumQty'] <= quantity
        and (raw['leg'] == 'stop' or execution['cumQty'] == quantity), 'QUANTITY')
    remaining = quantity-execution['cumQty']
    expected_price = plan['fill_price'] if raw['leg'] == 'entry' else plan.get('stop_fill_price')
    require(type(execution['price']) in (int,float) and type(execution['avgPrice']) in (int,float)
        and execution['price'] == execution['avgPrice'] == expected_price
        and type(status.get('filled')) is int and type(status.get('remaining')) is int
        and status == dict(status='Submitted' if remaining else 'Filled',filled=execution['cumQty'],
            remaining=remaining,avgFillPrice=expected_price), 'FILL')
    stamp = datetime.fromisoformat(execution['time'])
    require(stamp.tzinfo is not None and stamp <= now, 'TIME')
    native = bound['order']
    if quantity == 2:
        require(native.get('totalQuantity') == quantity
            and entries[0]['order'].get('totalQuantity') == quantity, 'DISPATCH_QUANTITY')
    if raw['leg'] == 'entry':
        require(execution['side'] == 'BOT' and native['action'] == 'BUY'
            and native['orderType'] == plan.get('entry_order_type', 'MKT')
            and (native['orderType'] != 'LMT' or native['lmtPrice'] == plan['entry_price'])
            and native['parentId'] == 0, 'ENTRY')
    else:
        require(execution['side'] == 'SLD' and native['action'] == 'SELL'
            and native['orderType'] == 'STP' and native['auxPrice'] == plan['stop_price']
            and native['parentId'] == entries[0]['native_id']
            and native['orderRef'] == 'PROTECT|' + bound['root_id']
            and expected_price <= plan['stop_price'], 'STOP')
        trade = engine._trade_lifecycle_engine.get_trade(bound['root_id'])
        require(trade is not None and trade.entry_avg_price == plan['fill_price']
            and trade.stop_price == plan['stop_price'] and trade.target_price is None
            and datetime.fromisoformat(trade.opened_at) <= stamp, 'ACCOUNTED_ENTRY')
    return bound

def observed_pristine_paper_exposure_release(actual_release, owner, label, *args, **kwargs):
    """Observe and forward the actual instance method exactly once, unmodified."""
    def exposure():
        return (owner.total_used_exposure if label == 'capital'
                else owner.strategy_used_exposure(kwargs['strategy_id']))
    row = dict(authority=label,cycle=active_cycle[0],args=plain(args),kwargs=plain(kwargs),
        exposure_before=exposure())
    report['exposure_release_calls'].append(row)
    try:
        result = actual_release(*args, **kwargs)
    except BaseException as exc:
        row['exception'] = exception_record(exc)
        raise
    else:
        row['result'] = plain(result)
        return result
    finally:
        row['exposure_after'] = exposure()

def validate_pristine_paper_fee_fact(*, actual_client, expected_client, core,
        plan, dispatches, raw, delivered, now, first_sdk_source=None):
    """Bind supplied commission facts to actual cached fills and source."""
    import math
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_PAPER_FEE_CERTIFICATE:' + reason)
    require(actual_client is expected_client and core is not None
        and os.environ.get('EXECUTION_ENV') == 'TEST', 'CLIENT')
    engine = core.execution_engine
    require(type(plan['client_id']) is int and type(plan['epoch']) is int and plan['epoch'] >= 0
        and core.run_mode.value == engine.run_mode.value == 'PAPER'
        and engine._native_callback_client() is expected_client
        and expected_client.isConnected() and not expected_client._stop_event.is_set()
        and expected_client._position_transport_available is True
        and type(expected_client.client_id) is int and expected_client.client_id == plan['client_id']
        and type(expected_client._position_connection_epoch) is int
        and expected_client._position_connection_epoch == plan['epoch']
        and tuple(expected_client._managed_accounts) == (plan['account'],), 'SCOPE')
    require(isinstance(raw,dict) and set(raw) == {'leg','execId','commission','currency'}, 'FIELDS')
    require(raw['leg'] in {'entry','stop'} and isinstance(raw['execId'],str) and raw['execId'], 'LEG')
    matches = [row for row in dispatches if row['role'] == raw['leg']]
    require(len(matches) == 1, 'DISPATCH')
    bound = matches[0]
    entries = [row for row in dispatches if row['role']=='entry']
    require(len(entries)==1 and bound['root_id']==entries[0]['root_id']
        and type(bound['native_id']) is int and bound['native_id'] > 0
        and bound['order']['parentId'] == (0 if raw['leg']=='entry' else entries[0]['native_id']), 'LEG_BINDING')
    parent = engine._native_orders.get(bound['root_id'])
    require(parent is not None and parent['account'] == plan['account']
        and parent['native_client_id'] == plan['client_id']
        and parent['native_connection_epoch'] == plan['epoch']
        and parent['request']['client_order_id'] == bound['root_id']
        and parent['request']['symbol'] == plan['symbol']
        and parent['request']['quantity'] == 1 and parent['request']['take_profit_price'] is None, 'ROOT')
    if first_sdk_source is None:
        require(type(raw['commission']) in (int,float) and math.isfinite(raw['commission'])
            and raw['commission'] == {'entry':.01,'stop':.02}[raw['leg']]
            and raw['currency'] == plan['currency'] == 'USD', 'SUPPLIED_POSITIVE_AMOUNT')
    else:
        validate_pristine_first_sdk_scope(expected_client,first_sdk_source)
        require(raw['currency'] == plan['currency'] == 'USD'
            and ((raw['leg']=='entry' and type(raw['commission']) is str
                    and raw['commission'] in {'0','0.0','0.00'})
                or (raw['leg']=='stop' and type(raw['commission']) is float and raw['commission']==.02)),
            'SUPPLIED_FIRST_SDK_AMOUNT')
    require(raw['execId'] not in delivered, 'REPEAT')
    rows = expected_client.cached_native_executions(bound['native_id'])
    require(len(rows) == 1 and rows[0]['execId'] == raw['execId'], 'EXECUTION')
    execution = rows[0]
    require(all(type(execution[key]) is int for key in ('orderId','clientId','connection_epoch','conId'))
        and execution['orderId'] == bound['native_id']
        and execution['account'] == plan['account'] and execution['clientId'] == plan['client_id']
        and execution['connection_epoch'] == plan['epoch'] and execution['conId'] == plan['con_id']
        and execution['symbol'] == plan['symbol'] and execution['secType'] == 'STK'
        and execution['side'] == ('BOT' if raw['leg']=='entry' else 'SLD')
        and not isinstance(execution['shares'],bool) and not isinstance(execution['cumQty'],bool)
        and execution['shares'] == execution['cumQty'] == 1
        and float(execution['price']) == float(execution['avgPrice'])
        == (plan['fill_price'] if raw['leg']=='entry' else plan['stop_fill_price'])
        and isinstance(execution['timestamp_utc'],datetime) and execution['timestamp_utc'].tzinfo is not None
        and execution['timestamp_utc'] <= now, 'EXECUTION_BINDING')
    fee_rows = expected_client.cached_native_execution_fees(bound['native_id'])
    require(len(fee_rows) == 1 and fee_rows[0]['execution']['execId'] == raw['execId']
        and fee_rows[0]['execution_currency'] == plan['currency'], 'EXECUTION_CURRENCY')
    return bound, execution

def deliver_pristine_paper_fee_fact(*, client, core, plan, dispatches, raw, delivered, now,
        first_sdk_source=None):
    """Supply the public callback; never construct financial owner results."""
    bound,execution = validate_pristine_paper_fee_fact(actual_client=client,
        expected_client=client,core=core,plan=plan,dispatches=dispatches,
        raw=raw,delivered=delivered,now=now,first_sdk_source=first_sdk_source)
    if first_sdk_source is None:
        from src.ibkr.sdk_profile import LEGACY_SDK_VERSION, require_supported_sdk

        if require_supported_sdk() == LEGACY_SDK_VERSION:
            from ibapi.commission_report import CommissionReport

            report = CommissionReport()
            report.commission = raw['commission']
            callback = client.commissionReport
        else:
            from ibapi.commission_and_fees_report import CommissionAndFeesReport

            report = CommissionAndFeesReport()
            report.commissionAndFees = raw['commission']
            callback = client.commissionAndFeesReport
        report.execId = raw['execId']
        report.currency = raw['currency']
        delivered.add(raw['execId'])
        callback(report)
    else:
        delivered.add(raw['execId'])
        first_sdk_source.deliver_commission_frame(raw['execId'],raw['commission'],raw['currency'])
    return dict(leg=raw['leg'],native_id=bound['native_id'],exec_id=execution['execId'],
        amount=raw['commission'],currency=raw['currency'],received_at=now.isoformat())

def validate_pristine_first_sdk_opt_in(facts):
    """The new first-SDK path is an explicit bounded PAPER-only fixture."""
    def require(value,reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_FIRST_SDK_OPT_IN:' + reason)
    require(facts.get('observe_pristine_paper_first_sdk_zero_fee_feedback') is True
        and facts.get('observe_pristine_paper_cycle') is True
        and facts.get('observe_pristine_paper_positive_fee_feedback') is True
        and facts.get('observe_pristine_paper_loss_feedback') is True
        and not facts.get('observe_pristine_readonly_cycle')
        and facts.get('cycle_scenarios') is None, 'SCOPE')
    config = facts.get('config',{})
    require(config.get('RUN_MODE') == config.get('RUN_MODE_EFFECTIVE') == 'PAPER'
        and config.get('EXECUTION_ENABLED') is True, 'MODE')
    require(type(facts.get('client_id')) is int and facts['client_id'] >= 0
        and type(facts.get('epoch',0)) is int and facts.get('epoch',0) == 0
        and isinstance(facts.get('account'),str) and facts['account']
        and facts['account'] == facts['account'].strip() and ',' not in facts['account']
        and 'next_order_id' not in facts and facts.get('connected',True) is True, 'FIRST_SCOPE')
    require(isinstance(facts.get('paper_cycle_steps'),list) and len(facts['paper_cycle_steps']) == 5,
        'FIVE_STEPS')

def validate_pristine_first_sdk_packet(payload, *, client_id, seen):
    """Only the original SDK's three memory-bootstrap writes are supplied."""
    from ibapi import comm
    def require(value,reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_FIRST_SDK_PACKET:' + reason)
    require(type(client_id) is int and client_id >= 0 and type(payload) is bytes, 'TYPE')
    if not seen:
        sdk = _FIRST_SDK_CONNECT.__globals__
        version = 'v%d..%d' % (sdk['MIN_CLIENT_VER'],sdk['MAX_CLIENT_VER'])
        frame_initial = getattr(comm, 'make_initial_msg', comm.make_msg)
        require(payload == b'API\0' + frame_initial(version), 'NEGOTIATION')
        opcode = 'API'
    else:
        size,body,rest = comm.read_msg(payload)
        require(body and not rest and size == len(body), 'FRAME')
        fields = comm.read_fields(body)
        if len(seen) == 1:
            require(fields == (b'71',b'2',str(client_id).encode('ascii'),b''), 'START_API')
            opcode = '71'
        else:
            require(len(seen) == 2 and fields == (b'59',b'1',b'1'), 'MARKET_DATA_TYPE')
            opcode = '59'
    seen.append(dict(opcode=opcode,payload_hex=payload.hex()))
    return opcode

def validate_pristine_first_sdk_scope(client, source):
    """Read the existing native first-owner predicate; mint no SDK witness."""
    def require(value,reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_FIRST_SDK_SCOPE:' + reason)
    require(source is not None and source.closed is False and source.initial_client is client, 'SOURCE')
    proxy = getattr(client,'_commission_decoder_proxy',None)
    # Let the existing owner observe/latch source loss before local detail
    # checks could short-circuit it. Restoring a value cannot rearm that owner.
    require(proxy is not None and client._commission_decoder_current(proxy) is True, 'CURRENT_FIRST_OWNER')
    require(type(client.client_id) is int and client.client_id == source.initial_client_id
        and type(client.clientId) is int and client.clientId == source.initial_client_id
        and type(client._position_connection_epoch) is int
        and client._position_connection_epoch == source.initial_epoch == 0
        and type(client._commission_connection_attempts) is int and client._commission_connection_attempts == 1
        and tuple(client._managed_accounts) == (source.initial_account,)
        and client.isConnected() and not client._stop_event.is_set()
        and client._position_transport_available is True, 'NATIVE')
    require(client.conn is source.initial_connection and source.connection is source.initial_connection
        and client.reader is source.initial_reader and source.reader is source.initial_reader
        and client.decoder is source.initial_decoder and source.decoder is source.initial_decoder
        and client.msg_queue is source.initial_queue and client.msg_queue is client._commission_constructor_queue
        and client.reader.conn is client.conn and client.reader.msg_queue is client.msg_queue
        and client._thread is source.initial_worker and source.initial_reader.is_alive()
        and source.initial_worker.is_alive() and client.serverVersion() == client.decoder.serverVersion == 151, 'SDK')
    return 151

def bootstrap_pristine_first_sdk(client, patcher, *, account, clock=None):
    """Reuse the accepted memory fixture behind exclusive, temporary guards.

    This function is not wired into a Core cycle. Its only callers are the
    dedicated pure memory tests until a future independently reviewed opt-in.
    """
    from ibapi.client import EClient
    from ibapi.connection import Connection
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    def require(value,reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_FIRST_SDK_BOOTSTRAP:' + reason)
    require(sys.flags.optimize == 0, 'OPTIMIZED_FIXTURE_UNSUPPORTED')
    require(type(client) is IbkrClient and isinstance(account,str) and account
        and account == account.strip() and ',' not in account, 'CLIENT')
    require(_FIRST_SDK_CONNECT.__code__ is _FIRST_SDK_CONNECT_CODE
        and _FIRST_NATIVE_CONNECT.__code__ is _FIRST_NATIVE_CONNECT_CODE
        and _FIRST_SDK_INITIALIZER.__globals__.get('_NATIVE_SDK_CONNECT') is _FIRST_SDK_CONNECT
        and _FIRST_SDK_INITIALIZER.__globals__.get('_NATIVE_SOURCE_CONNECT') is _FIRST_NATIVE_CONNECT, 'ORIGINAL_OWNERS')
    require(type(client.client_id) is int and client.client_id >= 0
        and type(client._position_connection_epoch) is int and client._position_connection_epoch == 0
        and type(client._commission_connection_attempts) is int and client._commission_connection_attempts == 0
        and client._commission_zero_disabled is False and client._thread is None
        and client.conn is None and client.reader is None and client.decoder is None
        and client.clientId is None and client.serverVersion() is None
        and not client.isConnected() and client._managed_accounts == []
        and client._position_transport_available is False
        and client.msg_queue is client._commission_constructor_queue and client.msg_queue.empty()
        and not any(name in vars(client) for name in ('isConnected','serverVersion'))
        and ('connectionOptions' in vars(client) or 'connectOptions' in vars(client))
        and not getattr(client, 'connectionOptions', None)
        and not getattr(client, 'connectOptions', None) and not client.optCapab
        and client.market_data_type == 'LIVE', 'PRISTINE')
    owner_thread = threading.get_ident()
    original_queue = client.msg_queue
    previous_sdk,previous_connection = EClient.connect,Connection.connect
    captured = dict(reader=None,worker=None,decoder=None,connection=None,socket=None)
    seen = []
    state = dict(sdk_entered=False,sdk_active=False,connection_entered=False,active=True)
    source = None
    source_close = None
    def remember():
        for key,attribute in (('reader','reader'),('worker','_thread'),('decoder','decoder')):
            observed = getattr(client,attribute,None)
            if observed is not None:
                require(captured[key] is None or captured[key] is observed, 'REPLACED_' + key.upper())
                captured[key] = observed
    def guarded_sdk_connect(actual_client,host,port,client_id):
        require(state['active'] and not state['sdk_entered'] and threading.get_ident() == owner_thread
            and actual_client is client and host == client.host and port == client.port
            and type(client_id) is int and client_id == client.client_id
            and client._commission_connection_attempts == 1, 'EXCLUSIVE_SDK_CONNECT')
        state['sdk_entered'] = True  # Before delegation; no uncertain retry.
        state['sdk_active'] = True
        try:
            return _FIRST_SDK_CONNECT(actual_client,host,port,client_id)
        finally:
            remember()
            state['sdk_active'] = False
    class ExclusivePatch:
        def setattr(self,obj,name,value):
            if obj is EClient and name == 'connect':
                require(value is _FIRST_SDK_CONNECT, 'SDK_REPLACEMENT')
                scoped.setattr(obj,name,guarded_sdk_connect)
            elif obj is Connection and name == 'connect':
                def guarded_connection(connection):
                    require(state['active'] and state['sdk_active'] and not state['connection_entered']
                        and threading.get_ident() == owner_thread and connection is client.conn
                        and connection.host == client.host and connection.port == client.port
                        and connection.socket is None and client.clientId == client.client_id, 'EXCLUSIVE_CONNECTION')
                    state['connection_entered'] = True
                    captured['connection'] = connection
                    value(connection)  # Accepted MemorySocket body, never a socket connect.
                    socket = connection.socket
                    captured['socket'] = socket
                    original_send = socket.send
                    def observed_send(payload):
                        require(state['active'] and threading.get_ident() == owner_thread
                            and client.conn is connection and connection.socket is socket, 'BOOTSTRAP_SOCKET')
                        remember()  # Capture reader BEFORE START_API can fail/reset.
                        opcode = validate_pristine_first_sdk_packet(payload,client_id=client.client_id,seen=seen)
                        if opcode == '71':
                            require(captured['reader'] is not None and captured['decoder'] is not None, 'READER_BEFORE_START')
                        if opcode == '59':
                            require(captured['worker'] is not None, 'WORKER_BEFORE_TYPE')
                        return original_send(payload)
                    socket.send = observed_send
                scoped.setattr(obj,name,guarded_connection)
            else:
                patcher.setattr(obj,name,value)
    def close_retained():
        failure = None
        def cleanup(action):
            nonlocal failure
            try:
                action()
            except BaseException as exc:
                if failure is None:
                    failure = exc
        # Release the retained memory source before any joins, even if an SDK
        # reset erased client.conn or the source factory never returned.
        client._stop_event.set()
        if captured['socket'] is not None:
            cleanup(captured['socket'].close)
        if captured['connection'] is not None:
            cleanup(captured['connection'].disconnect)
        try:
            if source is not None:
                cleanup(source_close or source.close)
            else:
                cleanup(client.disconnect)
        finally:
            for key in ('reader','worker'):
                owned = captured[key]
                if owned is not None:
                    def finish(owned=owned,key=key):
                        if owned.ident is not None and owned is not threading.current_thread():
                            owned.join(2)
                        require(not owned.is_alive(), 'LEAKED_' + key.upper())
                    cleanup(finish)
        if failure is not None:
            raise failure
    try:
        with patcher.context() as scoped:
            source = _FIRST_SDK_INITIALIZER(client,ExclusivePatch(),account=account,clock=clock,
                constructor_frames=([59,1,'constructor.unowned',0,'USD','','',0],))
        require(EClient.connect is previous_sdk and Connection.connect is previous_connection, 'DENY_RESTORATION')
        require(state['sdk_entered'] and state['connection_entered']
            and [row['opcode'] for row in seen] == ['API','71','59']
            and source.constructor_queued.is_set(), 'COMPLETED_BOOTSTRAP')
        remember()
        source_close = source.close
        source.initial_client,source.initial_client_id,source.initial_account = client,client.client_id,account
        source.initial_epoch = client._position_connection_epoch
        source.initial_connection,source.initial_reader = captured['connection'],captured['reader']
        source.initial_decoder,source.initial_worker = captured['decoder'],captured['worker']
        source.initial_queue = original_queue
        source.bootstrap_packets = seen
        source.close = close_retained
        validate_pristine_first_sdk_scope(client,source)
        return source
    except BaseException:
        close_retained()
        raise
    finally:
        state['active'] = False

def validate_pristine_paper_currency_read(*, actual_client, expected_client, core,
        plan, fields, owned_reads, response, now, monotonic_now, max_scope_age, first_sdk_source=None):
    """Certify only this complete native root's real SDK ledger read/cleanup."""
    import math
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_PAPER_CURRENCY_CERTIFICATE:' + reason)
    require(actual_client is expected_client and core is not None
        and os.environ.get('EXECUTION_ENV') == 'TEST', 'CLIENT')
    engine = core.execution_engine
    scope = engine._native_scope
    require(type(plan['client_id']) is int and type(plan['epoch']) is int and plan['epoch'] >= 0
        and isinstance(now,datetime) and now.tzinfo is not None
        and type(max_scope_age) in (int,float) and math.isfinite(max_scope_age) and max_scope_age >= 0
        and core.run_mode.value == engine.run_mode.value == 'PAPER'
        and engine._native_callback_client() is expected_client
        and core.connection_manager.get_ibkr_client(ensure_connected=False) is expected_client
        and scope is not None and scope[0] == plan['account'] and scope[1] is expected_client
        and isinstance(scope[2],datetime) and scope[2].tzinfo is not None
        and 0 <= (now-scope[2]).total_seconds() <= max_scope_age
        and type(expected_client.client_id) is int and expected_client.client_id == plan['client_id']
        and type(expected_client._position_connection_epoch) is int
        and expected_client._position_connection_epoch == plan['epoch']
        and expected_client.isConnected() and not expected_client._stop_event.is_set()
        and expected_client._position_transport_available is True
        and tuple(expected_client._managed_accounts) == (plan['account'],), 'SCOPE')
    require(not engine._native_quarantined and engine.startup_recovery_complete()
        and engine.capital_authority.capital_scope is None
        and engine.capital_authority._capital_writer is None, 'OWNER')
    truth = core._latest_position_truth_snapshot
    require(truth is not None and truth.snapshot_status == 'HEALTHY'
        and getattr(truth.broker_positions.get(plan['symbol']),'quantity',0) == 0
        and getattr(truth.system_positions.get(plan['symbol']),'quantity',0) == 0, 'FLAT_TRUTH')
    candidates = engine.native_roundtrip_fee_candidates()
    require(len(candidates) == 1, 'COMPLETE_CANDIDATE')
    root, candidate = next(iter(candidates.items()))
    parent = engine._native_orders.get(root)
    require(parent is not None and candidate['root_order_id'] == root
        and candidate['source_client'] is expected_client and candidate['account'] == plan['account']
        and candidate['entry_terminal'] is True and candidate['entry_status'] == 'FILLED'
        and type(candidate['entry_requested_quantity']) is int
        and type(candidate['entry_filled_quantity']) is int
        and candidate['entry_requested_quantity'] == candidate['entry_filled_quantity'] == 1
        and candidate['decision_id'] == parent['decision_id']
        and parent['request']['symbol'] == plan['symbol'], 'CANDIDATE_BINDING')
    require(isinstance(response,dict) and set(response) == {'account','rows','end_received'}
        and response['account'] == plan['account'] and response['end_received'] is True
        and isinstance(response['rows'],list) and len(response['rows']) == 2, 'SUPPLIED_RESPONSE')
    require(response['rows'] == [dict(tag='CashBalance',value='123.45',currency=plan['currency']),
        dict(tag='AccruedCash',value='0',currency=plan['currency'])]
        and plan['currency'] == 'USD', 'SUPPLIED_CURRENCY')
    server_version = (180 if first_sdk_source is None else validate_pristine_first_sdk_scope(expected_client,first_sdk_source))
    require(expected_client.serverVersion() == server_version and len(fields) in (4,6)
        and fields[0] in {'62','63'} and fields[1] == '1'
        and fields[-1] == '' and fields[2].isdigit(), 'PACKET')
    request_id = int(fields[2])
    require(request_id > 0 and fields[2] == str(request_id)
        and not expected_client._request_id_conflicted(request_id), 'REQUEST_ID')
    context = expected_client._request_context_by_req_id.get(request_id)
    require(isinstance(context,dict) and context.get('request_type') == 'ACCOUNT_CURRENCY_STRICT', 'CONTEXT')
    if fields[0] == '62':
        require(fields == ['62','1',str(request_id),'All','$LEDGER','']
            and request_id not in owned_reads
            and expected_client._request_type_by_req_id.get(request_id) == 'ACCOUNT_CURRENCY_STRICT', 'REQUEST_PACKET')
        query = context.get('account_currency_query')
        require(isinstance(query,dict) and query.get('status') == 'PARTIAL'
            and query.get('account') == plan['account'] and type(query.get('client_id')) is int
            and query['client_id'] == plan['client_id'] and type(query.get('epoch')) is int
            and query['epoch'] == plan['epoch'] and query.get('completed_at') is None
            and query.get('currency') is None and type(query.get('tags')) is set and not query['tags']
            and type(query.get('deadline')) in (int,float) and math.isfinite(query['deadline'])
            and not query['event'].is_set() and monotonic_now < query['deadline'], 'QUERY')
        return request_id, 'REQUEST', context, query
    require(fields == ['63','1',str(request_id),''] and request_id in owned_reads, 'CANCEL_PACKET')
    previous = owned_reads[request_id]
    query = previous['query']
    require(previous['context'] is context and previous['client'] is expected_client
        and previous['epoch'] == plan['epoch'] and previous['account'] == plan['account']
        and not previous['cancelled'] and previous['end_observed'] is True
        and context.get('account_currency_query') is None
        and request_id not in expected_client._request_type_by_req_id, 'RETIREMENT')
    require(query['status'] == 'COMPLETE' and query['currency'] == plan['currency']
        and query['account'] == plan['account'] and type(query['client_id']) is int
        and query['client_id'] == plan['client_id'] and type(query['epoch']) is int
        and query['epoch'] == plan['epoch']
        and query['tags'] == {'CashBalance','AccruedCash'} and query['event'].is_set()
        and isinstance(query['completed_at'],datetime) and query['completed_at'].tzinfo is not None
        and 0 <= (now-query['completed_at']).total_seconds() <= max_scope_age, 'END_COMPLETION')
    return request_id, 'CANCEL', context, query

def validate_pristine_paper_history_read(*, actual_client, expected_client, core,
        plan, fields, owned_reads, timeframe_request, source_response, supplied_bars,
        now, monotonic_now, max_scope_age, first_sdk_source=None):
    """One supplied native history response; no management/result substitution."""
    def require(value, reason):
        if not value:
            raise ForbiddenExternalIO('PRISTINE_PAPER_HISTORY_CERTIFICATE:' + reason)
    quantity = pristine_paper_quantity(plan)
    require(actual_client is expected_client and core is not None
        and os.environ.get('EXECUTION_ENV') == 'TEST', 'CLIENT')
    engine = core.execution_engine
    scope = engine._native_scope
    require(core.run_mode.value == engine.run_mode.value == 'PAPER'
        and engine._native_callback_client() is expected_client
        and scope is not None and scope[0] == plan['account'] and scope[1] is expected_client
        and 0 <= (now-scope[2]).total_seconds() <= max_scope_age
        and expected_client.client_id == plan['client_id']
        and expected_client._position_connection_epoch == plan['epoch']
        and expected_client.isConnected() and not engine._native_quarantined, 'SCOPE')
    parents = [(key,row) for key,row in engine._native_orders.items()
        if row.get('side') in {'LONG','BUY'} and row.get('symbol') == plan['symbol']]
    require(len(parents) == 1, 'ROOT_COUNT')
    root_id,parent = parents[0]
    request = parent['request']
    stream = (request.get('setup_metadata') or {}).get('execution_stream') or {}
    require(parent.get('terminal') and parent.get('filled') == parent.get('requested') == quantity
        and parent.get('protection_confirmed') and not parent.get('cached_update_in_progress')
        and parent.get('account') == plan['account'] and parent.get('native_client_id') == plan['client_id']
        and parent.get('native_connection_epoch') == plan['epoch'] and parent.get('security_id') == plan['con_id']
        and request.get('setup_family_id') == plan.get('setup_family', 'PREMARKET_HIGH_BREAK')
        and not request.get('relationship_context')
        and request.get('symbol') == plan['symbol'] and request.get('client_order_id') == root_id
        and request.get('stop_loss_price') == plan['stop_price']
        and request.get('invalidation_level') == plan.get('invalidation_price', plan['entry_price'])
        and request.get('take_profit_price') is None
        and stream.get('execution_trigger_timeframe') == timeframe_request.logical_timeframe == '10s', 'ROOT')
    if quantity == 2:
        life = engine.post_fill_lifecycle.get_trade(root_id)
        canonical = engine._trade_lifecycle_engine.get_trade(root_id)
        current_positions = expected_client.positions()
        require(request.get('quantity') == quantity and life is not None
            and life.filled_qty in {1,2} and life.selected_stop_price == plan['stop_price']
            and engine.post_fill_lifecycle.assess_trade_stop_protection(root_id).get('protected') is True
            and canonical is not None and canonical.quantity_open == life.filled_qty
            and len(current_positions) == 1 and current_positions[0].position == life.filled_qty
            and current_positions[0].symbol == plan['symbol']
            and getattr(current_positions[0], 'con_id', getattr(getattr(current_positions[0], 'contract', None),
                'conId', None)) == plan['con_id']
            and current_positions[0].account == plan['account'], 'CURRENT_OWNERSHIP')
    # SDK server151 and180 omit the historical VERSION field. Use the actual
    # read encoder layout, distinct from quote requests' reqId at fields[2].
    server_version = (180 if first_sdk_source is None else validate_pristine_first_sdk_scope(expected_client,first_sdk_source))
    require(expected_client.serverVersion() == server_version and len(fields) == 24
        and fields[0] == '20' and fields[-1] == '', 'PACKET')
    require(fields[1].isdigit(), 'REQUEST_ID')
    request_id = int(fields[1])
    context = expected_client._request_context_by_req_id.get(request_id,{})
    state = expected_client._historical_states.get(request_id)
    require(request_id not in owned_reads
        and expected_client._request_type_by_req_id.get(request_id) == 'HISTORICAL_DATA'
        and context.get('request_type') == 'HISTORICAL_DATA'
        and context.get('symbol') == plan['symbol'] and context.get('con_id') == plan['con_id']
        and state is not None and state.get('status') == 'PENDING' and state.get('sent') is True
        and state.get('end_received') is False and state.get('streaming') is False
        and monotonic_now <= state['deadline']
        and not expected_client._request_id_conflicted(request_id), 'REQUEST_OWNER')
    require(fields[2] == str(plan['con_id']) and fields[3] == plan['symbol'] and fields[4] == 'STK'
        and fields[9] == plan['exchange'] and fields[11] == plan['currency']
        and fields[12] in {'',plan['symbol']} and fields[14] == '0'
        and fields[15] == '' and fields[16] == timeframe_request.bar_size_setting
        and fields[17] == str(timeframe_request.duration_seconds) + ' S'
        and fields[18:23] == ['0','TRADES','1','0',''], 'PARAMETERS')
    require(source_response.get('status') == 'COMPLETE_BARS'
        and source_response.get('end_received') is True and supplied_bars, 'SUPPLIED_COMPLETION')
    return request_id

try:
    # This check runs before application imports/cache setup/constructor. The
    # startup guard also blocks native curl transfers, which socket patches do
    # not observe. Missing guard inheritance must fail before any acquisition.
    record_phase('OFFLINE_GUARD')
    startup_guard = sys.modules.get('sitecustomize')
    guard_path = Path(getattr(startup_guard, '__file__', '')).resolve()
    if str(guard_path) != os.environ.get('COLD_CORE_EXPECTED_OFFLINE_GUARD'):
        raise ForbiddenExternalIO('COLD_CORE_OFFLINE_STARTUP_GUARD_MISSING')
    report['offline_guard'] = dict(path=str(guard_path), native_curl_checked=False)
    if facts.get('observe_pristine_native_scanner'):
        # Windows asyncio creates its private self-pipe with the stdlib TCP
        # socketpair. Bootstrap this owned resource under the inherited hard
        # audit guard before installing the stricter method-level denies below.
        # The audit guard admits only the actual stdlib listener/client pair;
        # this is not a general loopback or broker connection exception.
        import asyncio
        if facts.get('force_stdlib_socketpair'):
            socket.socketpair = socket._fallback_socketpair
        native_scanner_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(native_scanner_loop)
        report['native_scanner_loop'] = dict(created=True,
            stdlib_fallback_forced=bool(facts.get('force_stdlib_socketpair')))
    socket.socket.connect = no_network
    socket.socket.connect_ex = deny_network('socket.connect_ex')
    socket.socket.sendto = deny_network('socket.sendto')
    for operation in ('create_connection', 'getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
        setattr(socket, operation, deny_network('socket.' + operation))
    if hasattr(socket.socket, 'sendmsg'):
        socket.socket.sendmsg = deny_network('socket.sendmsg')
    report['native_curl_denials'] = []
    # Observe the existing deny function without replacing either transfer entry
    # point or its identity. The profile is owned by this bounded child only.
    native_deny_code = getattr(getattr(startup_guard, '_deny_native_transfer', None), '__code__', None)
    previous_profile = sys.getprofile()
    previous_thread_profile = threading.getprofile()
    recovery_returns = []
    def observe_native_denial(frame, event, arg):
        # Keep only source locations, never account data or exception text.
        if (event == 'return' and frame.f_globals.get('__name__') == 'src.execution.execution_engine'
                and (frame.f_code.co_name.startswith('_paper_native_restart')
                     or frame.f_code.co_name == 'finalize_native_startup_recovery')):
            recovery_returns.append((frame.f_code.co_name, frame.f_lineno))
        if event == 'call' and frame.f_code is native_deny_code:
            report['native_curl_denials'].append(dict(thread_id=threading.get_ident()))
        if previous_profile is not None:
            previous_profile(frame, event, arg)
    sys.setprofile(observe_native_denial)
    threading.setprofile(observe_native_denial)
    if 'curl_cffi' in sys.modules:
        from curl_cffi import Curl, AsyncCurl
        if (Curl.perform is not startup_guard._deny_native_transfer
                or AsyncCurl.add_handle is not startup_guard._deny_native_transfer):
            raise ForbiddenExternalIO('COLD_CORE_NATIVE_CURL_GUARD_MISSING')
        report['offline_guard']['native_curl_checked'] = True
    record_phase('APPLICATION_IMPORTS')
    from ibapi.client import EClient
    from ibapi.contract import Contract, ContractDetails
    from ibapi.order import Order
    from ibapi.message import OUT
    from src.config.config_resolver import set_config_overrides
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
    from src.adapters.brokers.ibkr import ibkr_connection_manager as connection_module
    from src.core.managers import connection_manager as core_connection_module
    from src.brokers import ibkr_live_broker as broker_module
    from src.core import orchestrator as core_module, paper_release
    from src.execution import execution_engine as execution_module
    from src.execution import position_truth, post_fill_lifecycle_engine
    from src.ibkr.position_snapshot import BrokerPositionResult
    from src.ibkr.mutation_audit import snapshot as mutation_snapshot
    from src.scanner import scanner_runner
    from src.scanner.providers import factory as scanner_factory
    from src.scanner.providers.base import QuoteData, IntradayStats
    from src.strategies.common.candles.candle_types import Candle
    from src.strategies.ross_momentum.patterns import pattern_trace

    record_phase('FIXTURE_PREPARATION')
    overrides = dict(RUN_MODE='PAPER', RUN_MODE_EFFECTIVE='PAPER',
        EXECUTION_ENABLED=True, RISK_PROFILE='SMALL',
        IBKR_READONLY_ENABLED=False, IBKR_ORDER_SUBMISSION_ENABLED=True,
        IBKR_ORDER_TRANSLATION_ENABLED=True, IBKR_API_WRITE_ALLOWED=True,
        IBKR_KILL_SWITCH=False, IBKR_FALLBACK_ENABLED=False,
        FORCE_CLEAN_START=False, LEARNING_ENABLED=False,
        MANUAL_FOCUS_ENABLED=False, SELECTED_STRATEGY='ross_momentum',
        ROSS_MOMENTUM_STRATEGY_ENABLED=True, PERSISTENCE_SQLITE_PATH=database_path)
    overrides.update(facts.get('config', {}))
    scenarios = facts.get('cycle_scenarios')
    if scenarios is not None:
        if not isinstance(scenarios, list) or not 1 <= len(scenarios) <= 12:
            raise ValueError('COLD_CORE_SCENARIOS_MUST_BE_A_LIST_OF_ONE_TO_TWELVE')
        if any(not isinstance(row, dict) or not row.get('name') for row in scenarios):
            raise ValueError('COLD_CORE_SCENARIOS_REQUIRE_NAMED_RAW_EXTERNAL_BUNDLES')
    base_overrides = copy.deepcopy(overrides)
    set_config_overrides(overrides)
    if facts.get('now') or facts.get('cycle_scenarios') is not None:
        observed = (datetime.fromisoformat(facts['now']) if facts.get('now')
                    else datetime.now(timezone.utc))
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(observed.timestamp(), tz=tz)
        # The clock is an external fact, not an admission/recovery outcome.
        for module in (core_module, execution_module, position_truth,
                       post_fill_lifecycle_engine, broker_module, paper_release, scanner_runner,
                       pattern_trace):
            module.datetime = Clock
        if facts.get('inspect_committed_accounting') or facts.get('recovered_stop_steps'):
            # Narrow economic-day input for the real constructor's governor
            # recovery; no global wall/monotonic clock or result is replaced.
            from src.core import daily_risk_governor as daily_risk_module
            daily_risk_module.datetime = Clock
    else:
        observed = datetime.now(timezone.utc)
    base_observed = observed
    if observe_pristine_cycle:
        # Existing joined fixtures treat this UTC clock and canonical cache as
        # external inputs. Classification, maintenance and Focus remain real.
        from src.news import evidence_store, news_intelligence_service, standalone_lookup, maintenance, batch_rss_adapter, news_fetcher
        from src.strategies.ross_momentum.policy import catalyst_policy
        from src.domain import quote_freshness
        from src.market_data import float_provider, reference_resolver, market_data_snapshot_manager
        from src.ibkr import market_data_client as source_quote_module
        from src.adapters.brokers.ibkr import ibkr_client as native_callback_module
        from src.adapters.brokers.ibkr import ibkr_order_submitter as native_submitter_module
        from src.config import system_config as risk_calendar_module
        from src.utils import time_utils as risk_utc_module
        from src.risk import risk_engine as risk_module
        from src.core import capital_management_authority, paper_release
        import time as real_elapsed_time
        class ExternalUtcClock:
            @staticmethod
            def time():
                return observed.timestamp()
            def __getattr__(self,name):
                return getattr(real_elapsed_time,name)
        utc_clock = ExternalUtcClock()
        # UTC facts are local module dependencies. Do not patch shared time.time
        # or the real monotonic scheduling/timeout clocks.
        for module in (scanner_runner,catalyst_policy,news_fetcher,batch_rss_adapter):
            module.time = utc_clock
        for module in (evidence_store, news_intelligence_service, standalone_lookup, quote_freshness,
                       float_provider,reference_resolver,market_data_snapshot_manager,source_quote_module,native_callback_module,
                       maintenance,batch_rss_adapter,news_fetcher,risk_calendar_module,risk_utc_module,
                       native_submitter_module,capital_management_authority,paper_release):
            module.datetime = Clock
        risk_module.utc_now = lambda: Clock.now(timezone.utc)
        report['external_clock'] = dict(utc=observed.isoformat(),
            monotonic_unchanged=utc_clock.monotonic is real_elapsed_time.monotonic)
        # Supplied numeric fundamentals enter through their actual cache writer,
        # never by replacing symbol enrichment or its float gate.
        float_store = float_provider.FloatProvider()
        report['supplied_float_observations'] = []
        for symbol, row in facts.get('candidate_observations', {}).items():
            value = row.get('float_shares')
            if type(value) is int and value > 0:
                float_store.record_discovery(symbol, value, 'SUPPLIED_SYNTHETIC_OBSERVATION')
                report['supplied_float_observations'].append(dict(symbol=symbol, value=value,
                    source='SUPPLIED_SYNTHETIC_OBSERVATION'))
        from src.news.evidence_store import CanonicalNewsEvidenceStore, evidence_from_mapping
        news_request = scanner_runner._ross_news_request()
        source_evidence = facts.get('news_evidence', {})
        news_items = {symbol: tuple(evidence_from_mapping(row, request=news_request)
            for row in rows) for symbol, rows in source_evidence.items()}
        if any(item is None for rows in news_items.values() for item in rows):
            raise ValueError('SUPPLIED_CANONICAL_NEWS_EVIDENCE_INVALID')
        report['news_cache_seed_receipt'] = plain(CanonicalNewsEvidenceStore(
            Path(os.environ['NEWS_CACHE_FILE'])).write(news_items, news_request,
            retrieval_by_symbol=facts.get('news_last_retrieval', {})))
        if report['news_cache_seed_receipt'].get('cache_write_failed'):
            raise ValueError('SUPPLIED_CANONICAL_NEWS_CACHE_WRITE_FAILED')
        # Neither proof enrolls atomic/operational capital. PAPER reuses the
        # existing unenrolled process-local owners, not restart authority.
        from src.storage.storage_engine import StorageEngine
        from src.storage.sqlite_store import SQLiteStore
        report['capital_enrollment_attempts'] = []
        def forbid_capital_enrollment(*args, **kwargs):
            report['capital_enrollment_attempts'].append('initialize_synthetic_capital_scope')
            raise ForbiddenExternalIO('PRISTINE_READONLY_CAPITAL_ENROLLMENT_FORBIDDEN')
        StorageEngine.initialize_synthetic_capital_scope = forbid_capital_enrollment
        SQLiteStore.initialize_synthetic_capital_scope = forbid_capital_enrollment

    account = facts.get('account', 'SYNTHETIC_TEST')
    client_id = int(facts.get('client_id', 999))
    client = IbkrClient('offline.invalid', 7497, client_id, 1, 'LIVE', False)
    # This fresh interpreter cannot inherit pytest's in-process monkeypatches.
    # Its historical reads are a supplied, memory-only exchange fixture and do
    # not certify pacing; keep that policy with the dedicated real-pacing tests.
    client._reserve_historical_pacing = lambda _contract, **_kwargs: None
    client._historical_pacing_owner.acquire_active = lambda _token, **_kwargs: None
    client._historical_pacing_owner.release_active = lambda *_tokens: True
    connected = [True]
    if facts.get('observe_pristine_paper_first_sdk_zero_fee_feedback'):
        validate_pristine_first_sdk_opt_in(facts)
        # Capture the accepted fixture's real SDK owners BEFORE installing the
        # global denies. Only its exclusive adapter may enter MemorySocket.
        sys.path.insert(0,str(guard_path.parent.parent))
        from test_ibkr_cached_client_access import (
            native_commission_decoder_source as _FIRST_SDK_INITIALIZER,
            _NATIVE_SDK_CONNECT as _FIRST_SDK_CONNECT,
            _NATIVE_SOURCE_CONNECT as _FIRST_NATIVE_CONNECT)
        from ibapi.connection import Connection
        from pytest import MonkeyPatch
        _FIRST_SDK_CONNECT_CODE = _FIRST_SDK_CONNECT.__code__
        _FIRST_NATIVE_CONNECT_CODE = _FIRST_NATIVE_CONNECT.__code__
        EClient.connect = no_network
        Connection.connect = no_network
        first_sdk_patcher = MonkeyPatch()
        first_sdk_source = bootstrap_pristine_first_sdk(client,first_sdk_patcher,account=account,clock=Clock)
        report['first_sdk_bootstrap'] = dict(server_version=client.serverVersion(),client_id=client.clientId,
            account=tuple(client._managed_accounts),epoch=client._position_connection_epoch,
            attempts=client._commission_connection_attempts,packets=copy.deepcopy(first_sdk_source.bootstrap_packets),
            reader_alive=first_sdk_source.initial_reader.is_alive(),worker_alive=first_sdk_source.initial_worker.is_alive(),
            global_denies_restored=EClient.connect is no_network and Connection.connect is no_network)
    else:
        client.isConnected = lambda: connected[0]
        client.serverVersion_ = 180
        client._position_connection_epoch = int(facts.get('epoch', 0))
        client._managed_accounts = [account]
        client._managed_accounts_event.set()
        client.nextValidId(int(facts.get('next_order_id', 1000)))
    if os.environ.get('ROSS_PAPER_RELEASE_ENABLED') == '1':
        from decimal import Decimal
        from ibapi.client import OUT
        from ibapi.order_state import OrderState
        from src.adapters.brokers.ibkr import open_order_observer

        client.host = '127.0.0.1'
        if observe_pristine_cycle or facts.get('now'):
            # Client 72 must timestamp its independent result on the same tape clock as PaperRelease.
            open_order_observer.datetime = Clock
        report['account_order_reads'] = []

        def connect_observer(observer):
            if (observer.host, observer.port, observer.client_id, observer.readonly_enabled) != ('127.0.0.1', 7497, 72, True):
                raise ForbiddenExternalIO('UNSUPPLIED_DEDICATED_OBSERVER')
            observer.setConnState(EClient.CONNECTED)
            observer.conn = NS(isConnected=lambda: True)
            observer.clientId, observer.serverVersion_ = observer.client_id, 180
            observer._thread = NS(is_alive=lambda: True)
            observer._position_transport_available = True
            observer.managedAccounts(account)

            def reply(code, *args):
                if isinstance(code, str):
                    code = int(code.split('\0', 1)[0])
                if code != OUT.REQ_ALL_OPEN_ORDERS:
                    raise ForbiddenExternalIO('UNSUPPLIED_DEDICATED_ORDER_REQUEST')
                report['account_order_reads'].append(int(code))
                for raw in facts.get('open_orders', []):
                    contract = Contract()
                    for key, value in raw.get('contract', {}).items():
                        setattr(contract, key, value)
                    order = Order()
                    for key, value in raw.get('order', {}).items():
                        setattr(order, key, value)
                    state = OrderState()
                    for key, value in raw.get('orderState', {}).items():
                        setattr(state, key, value)
                    observer.openOrder(raw['orderId'], contract, order, state)
                if len(report['account_order_reads']) == facts.get('foreign_order_on_read'):
                    contract = Contract()
                    contract.symbol, contract.conId, contract.secType = 'TESTA', 71001, 'STK'
                    order = Order()
                    order.account, order.clientId, order.permId = account, 18, 91009
                    order.action, order.orderType, order.totalQuantity = 'BUY', 'LMT', Decimal('1')
                    state = OrderState()
                    state.status = 'Submitted'
                    observer.openOrder(19, contract, order, state)
                observer.openOrderEnd()

            observer.sendMsg = reply

        open_order_observer.AccountOpenOrderObserver.connect = connect_observer
        open_order_observer.AccountOpenOrderObserver.disconnect = lambda observer: observer.reset()
    positions = [NS(**row) for row in facts.get('positions', [])]
    # The restart tape supplies a flat position. Mirror positionMulti's
    # Contract from the position itself, never from the retained stop.
    if facts.get('restart_connect_on_demand'):
        for position in positions:
            if hasattr(position, 'con_id') and not hasattr(position, 'contract'):
                position.contract = Contract()
                position.contract.conId = position.con_id
                position.contract.symbol = position.symbol
                position.contract.secType = getattr(position, 'secType', '')
                position.contract.currency = getattr(position, 'currency', '')
    def native_inventory(rows):
        result = []
        for row in rows:
            contract = Contract()
            for key, value in row.get('contract', {}).items():
                setattr(contract, key, value)
            order = Order()
            for key, value in row.get('order', {}).items():
                setattr(order, key, value)
            result.append(NS(orderId=row['orderId'], contract=contract, order=order,
                             orderState=NS(**row.get('orderState', {}))))
        return result
    orders = native_inventory(facts.get('open_orders', []))
    client._open_orders_snapshot = {row.orderId: row for row in orders}

    def position_rows(*args, **kwargs):
        if external_fault in {'positions_missing', 'positions_incomplete'}:
            raise RuntimeError('SYNTHETIC_POSITION_INVENTORY_UNAVAILABLE')
        return copy.deepcopy(positions)

    def open_orders(*args, **kwargs):
        if external_fault in {'orders_missing', 'orders_incomplete'}:
            raise RuntimeError('SYNTHETIC_OPEN_ORDER_INVENTORY_UNAVAILABLE')
        return copy.deepcopy(orders)

    if not facts.get('observe_pristine_paper_cycle'):
        client.positions = position_rows
        client.position_snapshot = lambda **kw: BrokerPositionResult(
            tuple(position_rows()), current_external_facts.get('position_status', 'COMPLETE'),
            account, observed, client.account_capital_scope(account))
    if not facts.get('observe_pristine_native_scanner'):
        client.openOrders = open_orders
    active_cycle = [None]
    active_scenario = [None]
    cached_order_status = client.cached_order_status
    def observe_cached_order_status(order_id, *args, **kwargs):
        report['cached_order_status_reads'].append({
            'native_id': order_id, 'cycle': active_cycle[0], 'scenario': active_scenario[0]})
        return cached_order_status(order_id, *args, **kwargs)
    client.cached_order_status = observe_cached_order_status

    # Supply discovery through its external provider protocol, never through a
    # prepared scanner payload, Focus row, pattern result or admission decision.
    raw_fields = frozenset(('symbol', 'company_name', 'long_name', 'aliases', 'con_id', 'exchange',
        'primary_exchange', 'trading_class', 'local_symbol', 'currency',
        'instrument_type', 'last_price', 'bid', 'ask', 'open', 'high', 'low',
        'close', 'prev_close', 'ref_close_rth', 'volume', 'float_shares',
        'current_intraday_volume', 'average_daily_volume_20d',
        'average_daily_volume_window_days', 'historical_outcome', 'historical_end_received',
        'volume_velocity_5m',
        'volume_velocity_15m', 'quote_timestamp_utc', 'quote_timestamp_source',
        'requested_market_data_type', 'returned_market_data_type',
        'market_data_type_confirmed', 'received_at_utc',
        'market_data_type_received_at_utc', 'request_id', 'snapshot_complete',
        'volume_evidence', 'adv20_volume_basis'))
    def candidate_inventory(rows):
        return {str(symbol).upper(): {key: copy.deepcopy(value)
            for key, value in row.items() if key in raw_fields}
            for symbol, row in rows.items()}
    def historical_inventory(streams):
        # This opt-in source clock is a datetime subclass. Preserve original
        # external timestamps while satisfying its ordinary datetime type checks;
        # retained-state cases keep their previous parser and clock behavior.
        parse_timestamp = (Clock.fromisoformat if observe_pristine_cycle
                           else datetime.fromisoformat)
        return {timeframe: [Candle(
            open=row['open'], high=row['high'], low=row['low'], close=row['close'],
            volume=row['volume'], timestamp=(parse_timestamp(row['timestamp'])
                if row.get('timestamp') else None)) for row in rows]
            for timeframe, rows in streams.items()}
    candidates = candidate_inventory(facts.get('candidate_observations', {}))
    source_bars = historical_inventory(facts.get('source_timeframe_bars', {}))
    availability_phase = [False]
    def external_call(kind, method, **details):
        entry = dict(method=method, cycle=active_cycle[0],
                     scenario=active_scenario[0], **details)
        key = ('availability_witness_calls' if availability_phase[0] else
               'external_provider_calls' if kind == 'provider' else 'external_history_calls')
        report[key].append(dict(kind=kind, **entry))

    class ExternalScannerFacts:
        source_name = 'IBKR'
        market_data_client = None
        last_scan_details = {'symbol_details': {symbol: dict(
            conId=row.get('con_id'), exchange=row.get('exchange'),
            primaryExchange=row.get('primary_exchange'),
            tradingClass=row.get('trading_class'), localSymbol=row.get('local_symbol'),
            currency=row.get('currency'), secType=row.get('instrument_type'),
            longName=row.get('long_name',row.get('company_name')),company_name=row.get('company_name'),
            aliases=row.get('aliases',())) for symbol, row in candidates.items()}}

        def connect(self):
            external_call('provider', 'connect')

        def disconnect(self):
            external_call('provider', 'disconnect')

        def get_top_gainers(self, limit, request=None):
            external_call('provider', 'get_top_gainers', limit=limit)
            return list(candidates)[:limit]

        def get_quote(self, symbol):
            external_call('provider', 'get_quote', symbol=symbol)
            row = candidates[symbol]
            volume_fields = {}
            if (facts.get('observe_pristine_paper_cycle')
                    and facts.get('paper_rvol20d_wire_bars')
                    and not availability_phase[0]):
                volume_fields['volume_evidence'] = client.get_market_snapshot(symbol).volume_evidence
            elif isinstance(row.get('volume_evidence'), dict):
                volume_fields['volume_evidence'] = copy.deepcopy(row['volume_evidence'])
            return QuoteData(symbol=symbol, bid=row.get('bid'), ask=row.get('ask'),
                last=row.get('last_price'), vwap=None, open=row.get('open'),
                high=row.get('high'), low=row.get('low'),
                close=row.get('close', row.get('prev_close')), change_percent=None,
                volume=row.get('volume'), timestamp_utc=row.get('quote_timestamp_utc'),
                timestamp_source=row.get('quote_timestamp_source', 'UNKNOWN'),
                data_quality_flags=(), **{key: row[key] for key in (
                    'requested_market_data_type', 'returned_market_data_type',
                    'market_data_type_confirmed', 'received_at_utc',
                    'market_data_type_received_at_utc', 'request_id', 'snapshot_complete')
                    if key in row}, **volume_fields)

        def get_prev_close(self, symbol):
            external_call('provider', 'get_prev_close', symbol=symbol)
            return candidates[symbol].get('prev_close')

        def get_intraday_stats(self, symbol):
            external_call('provider', 'get_intraday_stats', symbol=symbol)
            row = candidates[symbol]
            adv20_basis = copy.deepcopy(row.get('adv20_volume_basis'))
            if (isinstance(adv20_basis, dict)
                    and isinstance(adv20_basis.get('selected_dates'), list)):
                # JSON is the fixture process boundary; the real history owner
                # publishes an immutable ordered tuple after selecting sessions.
                adv20_basis['selected_dates'] = tuple(adv20_basis['selected_dates'])
            return IntradayStats(
                current_intraday_volume=row.get('current_intraday_volume', row.get('volume')),
                current_volume_source_label='SUPPLIED_SYNTHETIC_OBSERVATION',
                average_daily_volume_20d=row.get('average_daily_volume_20d'),
                average_daily_volume_window_days=row.get('average_daily_volume_window_days'),
                relative_volume=None, relative_volume_category=None,
                volume_velocity_5m=row.get('volume_velocity_5m'),
                volume_velocity_15m=row.get('volume_velocity_15m'),
                volume_data_quality_flag=None,
                historical_outcome=row.get('historical_outcome'),
                historical_end_received=row.get('historical_end_received'),
                adv20_volume_basis=adv20_basis)

        def get_float(self, symbol):
            external_call('provider', 'get_float', symbol=symbol)
            return candidates[symbol].get('float_shares')

        def get_previous_rth_close(self, identity):
            symbol = getattr(identity, 'symbol', identity)
            external_call('provider', 'get_previous_rth_close', symbol=symbol)
            return candidates[symbol].get('ref_close_rth')

        def get_average_daily_volume(self, identity, window):
            symbol = getattr(identity, 'symbol', identity)
            external_call('provider', 'get_average_daily_volume', symbol=symbol, window=window)
            row = candidates[symbol]
            return row.get('average_daily_volume_20d'), row.get('average_daily_volume_window_days')

        def get_daily_bars(self, identity, lookback_days, **kwargs):
            external_call('provider', 'get_daily_bars',
                symbol=getattr(identity, 'symbol', identity), lookback_days=lookback_days)
            return []  # No daily-history completion was supplied by these facts.

    scanner_facts = ExternalScannerFacts()
    def scanner_contract_details(symbol, row):
        detail = ContractDetails()
        detail.longName = row['company_name']
        for name, value in dict(
            symbol=symbol, conId=row['con_id'], exchange=row['exchange'],
            primaryExchange=row.get('primary_exchange') or 'NYSE',
            tradingClass=row.get('trading_class') or symbol,
            localSymbol=row['local_symbol'], currency=row['currency'],
            secType=row['instrument_type'],
        ).items():
            setattr(detail.contract, name, value)
        return detail

    def external_provider_factory(*, market_data_client=None, connection_manager=None):
        external_call('provider', 'build_provider')
        scanner_facts.market_data_client = market_data_client
        if facts.get('observe_pristine_native_scanner'):
            from src.scanner.providers.ibkr_provider import IbkrScannerProvider
            native_provider = IbkrScannerProvider(
                market_data_client=market_data_client, connection_manager=manager)
            def native_discovery(*args, **kwargs):
                symbols = native_provider.get_top_gainers(*args, **kwargs)
                scanner_facts.last_scan_details = native_provider.last_scan_details
                return symbols
            scanner_facts.get_top_gainers = native_discovery
            scanner_facts.get_quote = native_provider.get_quote
            scanner_facts.refresh_quote = native_provider.refresh_quote
            if facts.get('paper_rvol20d_wire_bars'):
                # Preserve the real provider's Ross-only horizon capability
                # through this fixture wrapper. The separate 20 D calibration
                # request must not become the Focus ADV20 denominator.
                scanner_facts.set_adv20_lookback_days = native_provider.set_adv20_lookback_days
                scanner_facts.get_intraday_stats = native_provider.get_intraday_stats
        return scanner_facts
    scanner_runner.build_provider = external_provider_factory
    scanner_factory.build_provider = external_provider_factory
    def external_history(*, symbol, timeframe='1m', limit=50, **kwargs):
        external_call('history', 'get_intraday_bars', symbol=symbol,
                      timeframe=timeframe, limit=limit)
        bars = list(source_bars.get(timeframe, []))[-limit:] if symbol in candidates else []
        response = facts.get('historical_source_responses', {}).get(timeframe)
        if response is not None:
            from src.ibkr.market_data_client import HistoricalDataResult
            from src.market_data.candidate_identity import CandidateIdentity
            return HistoricalDataResult(response['status'],tuple(bars),response['end_received'],
                contract_identity=CandidateIdentity(**response['contract_identity']))
        return bars
    pattern_trace.get_intraday_bars = external_history
    pattern_trace.historical_data_provider.get_intraday_bars = external_history
    # This availability witness tests only the external fixture boundary.  Its
    # calls cannot be mistaken for discovery/history reads by an actual cycle.
    def external_availability_witness():
        availability_phase[0] = True
        try:
            return {
                'scope': 'RAW_EXTERNAL_FACTS_ONLY_NO_ELIGIBILITY_PROOF',
                'raw_candidate_fields': sorted(raw_fields), 'candidates': copy.deepcopy(candidates),
                'quotes': {symbol: plain(scanner_facts.get_quote(symbol)) for symbol in candidates},
                'bar_counts': {symbol: {timeframe: len(external_history(
                    symbol=symbol, timeframe=timeframe, limit=len(bars)))
                    for timeframe, bars in source_bars.items()} for symbol in candidates},
                'provider_boundary_installed': True, 'history_boundary_installed': True}
        finally:
            availability_phase[0] = False
    report['external_fact_availability'] = external_availability_witness()
    # Feed callback facts through the real callback owner and real cache reader.
    def apply_callback_frames(bundle):
        frames = bundle.get('callback_frames', [bundle.get('callbacks', {})])
        for frame in frames:
            for order_id, update in frame.items():
                client.orderStatus(int(order_id), update.get('status', 'Submitted'),
                    update.get('filled', 0), update.get('remaining', 0),
                    update.get('avgFillPrice', 0), update.get('permId', 0),
                    update.get('parentId', 0), update.get('lastFillPrice', 0),
                    update.get('clientId', client_id), update.get('whyHeld', ''), 0)
        return copy.deepcopy(frames)
    apply_callback_frames(facts)

    manager = connection_module.IbkrConnectionManager(connection_module.IbkrConnectionConfig(
        'offline.invalid', 7497, client_id, 1, 'LIVE', False, 'PAPER'))
    manager._client = client
    manager._connected_client_id = client_id
    manager._connection_generation = int(facts.get('epoch', 0))
    report['restart_connection_bootstrap_calls'] = 0
    if facts.get('restart_connect_on_demand') is True:
        manager._client = None
        manager._connected_client_id = None
        report['restart_connection_checks'] = 0
        def ensure_restart_connection():
            report['restart_connection_checks'] += 1
            # Broker snapshot reads also ensure connectivity. Only a disconnected
            # manager can bootstrap, and a second disconnect must stay visible.
            if manager._client is not None or manager._connected_client_id is not None:
                if manager._client is not client or manager._connected_client_id != client_id:
                    raise ForbiddenExternalIO('RESTART_CLIENT_REPLACED')
                return client
            report['restart_connection_bootstrap_calls'] += 1
            manager._client = client
            manager._connected_client_id = client_id
            return client
        manager.ensure_connected = ensure_restart_connection
    report['initial_external_scope'] = plain(dict(account=client._managed_accounts[0],
        client_id=client.client_id, epoch=client._position_connection_epoch))
    def shared_manager(**kwargs):
        if fault == 'constructor_failure':
            raise RuntimeError('SYNTHETIC_EXTERNAL_MANAGER_FACTORY_FAILURE')
        return manager
    for module in (connection_module, core_connection_module, broker_module):
        module.get_shared_ibkr_connection_manager = shared_manager
    connection_module._default_manager = manager

    def apply_external_scenario(scenario):
        # Independent fact variants share this already constructed Core.  Reset
        # external observations to the original bundle, then apply the variant;
        # no application latch, ledger, reservation or owner is reset here.
        global observed, account, client_id, positions, orders, candidates
        global source_bars, current_external_facts, external_fault
        if first_sdk_source is not None:
            raise ForbiddenExternalIO('PRISTINE_FIRST_SDK_SCENARIO_REBIND_FORBIDDEN')
        current_external_facts = copy.deepcopy(base_external_facts)
        current_external_facts.update({key: copy.deepcopy(value)
            for key, value in scenario.items() if key != 'name'})
        observed = (datetime.fromisoformat(current_external_facts['now'])
                    if current_external_facts.get('now') else base_observed)
        account = current_external_facts.get('account', 'SYNTHETIC_TEST')
        client_id = int(current_external_facts.get('client_id', 999))
        external_fault = current_external_facts.get('fault', fault)
        connected[0] = bool(current_external_facts.get('connected', True))
        client.client_id = client_id
        client.clientId = client_id
        client._position_connection_epoch = int(current_external_facts.get('epoch', 0))
        client._managed_accounts = [account]
        manager._connected_client_id = client_id
        manager._connection_generation = int(current_external_facts.get('epoch', 0))
        positions = [NS(**row) for row in current_external_facts.get('positions', [])]
        orders = native_inventory(current_external_facts.get('open_orders', []))
        client._open_orders_snapshot = {row.orderId: row for row in orders}
        candidates = candidate_inventory(current_external_facts.get('candidate_observations', {}))
        source_bars = historical_inventory(current_external_facts.get('source_timeframe_bars', {}))
        scanner_facts.last_scan_details = {'symbol_details': {symbol: dict(
            conId=row.get('con_id'), exchange=row.get('exchange'),
            primaryExchange=row.get('primary_exchange'),
            tradingClass=row.get('trading_class'), localSymbol=row.get('local_symbol'),
            currency=row.get('currency'), secType=row.get('instrument_type'),
            longName=row.get('company_name')) for symbol, row in candidates.items()}}
        scenario_overrides = copy.deepcopy(base_overrides)
        scenario_overrides.update(current_external_facts.get('config', {}))
        set_config_overrides(scenario_overrides)
        frames = apply_callback_frames(current_external_facts)
        return plain(dict(name=scenario['name'], now=observed, account=account, client_id=client_id,
            epoch=client._position_connection_epoch, connected=connected[0],
            position_status=current_external_facts.get('position_status', 'COMPLETE'),
            positions=copy.deepcopy(current_external_facts.get('positions', [])),
            open_orders=copy.deepcopy(current_external_facts.get('open_orders', [])),
            callback_frames=frames, config=scenario_overrides, fault=external_fault,
            candidate_observations=copy.deepcopy(candidates),
            source_timeframe_bars=copy.deepcopy(source_bars)))

    # Keep the audited SDK methods/encoder.  Observe before forwarding, then
    # stop at the synthetic sendMsg boundary before any real transport exists.
    for method_name in ('placeOrder', 'cancelOrder', 'reqGlobalCancel'):
        sdk_method = getattr(EClient, method_name)
        def observed_sdk(self, *args, _name=method_name, _method=sdk_method, **kwargs):
            row = {'method': _name, 'native_id': args[0] if args else None,
                   'scenario': active_scenario[0], 'cycle': active_cycle[0]}
            if _name == 'placeOrder':
                contract, native = args[1:3]
                row.update(symbol=contract.symbol, con_id=contract.conId,
                    quantity=native.totalQuantity, order_type=native.orderType,
                    stop_price=native.auxPrice, parent_id=native.parentId,
                    order_ref=native.orderRef)
            report['sdk_attempts'].append(row)
            return _method(self, *args, **kwargs)
        setattr(EClient, method_name, observed_sdk)

    owned_quote_reads = set()
    owned_history_reads = set()
    owned_currency_reads = {}
    owned_capital_reads = set()
    owned_scanner_reads = set()
    owned_position_reads = set()
    capital_owner_read = [False]
    pending_shutdown_history = []
    if facts.get('paper_test_reprice_after_prepare'):
        from src.core.paper_release import PaperRelease
        actual_release_authorize = PaperRelease.authorize

        def reprice_after_release_prepare(release, request, observed_client, contract, order, now, engine):
            consume = actual_release_authorize(
                release, request, observed_client, contract, order, now, engine)
            # Exercise the later native commit check, not the release fingerprint
            # recheck that deliberately owns mutations during account reads.
            order.lmtPrice += 0.01
            return consume

        PaperRelease.authorize = reprice_after_release_prepare

    def send_message(message):
        fields = str(message).split('\0')
        opcode = fields[0]
        report['wire_attempts'].append({'opcode': opcode,
            'mutation': opcode in {str(OUT.PLACE_ORDER), str(OUT.CANCEL_ORDER), str(OUT.REQ_GLOBAL_CANCEL)}})
        if report['wire_attempts'][-1]['mutation']:
            raise SyntheticWriteBoundary('COLD_CORE_SYNTHETIC_NATIVE_WRITE_ATTEMPT')
        if observe_pristine_cycle:
            if facts.get('paper_pending_shutdown') and opcode == str(OUT.REQ_EXECUTIONS):
                request_id = int(fields[2])
                context = client._request_context_by_req_id.get(request_id, {})
                query = context.get('execution_query')
                shutdown = report['pending_shutdown']
                if (not query or query['order_id'] != shutdown['entry_id']
                        or query['account'] != account or query['con_id'] != facts['paper_memory_plan']['con_id']):
                    raise ForbiddenExternalIO('UNBOUND_SYNTHETIC_SHUTDOWN_EXECUTIONS_QUERY')
                shutdown['execution_queries'].append(len(pending_shutdown_history))
                for contract, execution in pending_shutdown_history:
                    client.execDetails(request_id, contract, execution)
                client.execDetailsEnd(request_id)
                return
            # Only this supplied security's real read encoders reach a memory
            # transport. The actual Native callbacks retain request ownership.
            if (capital_owner_read[0] and opcode in {str(OUT.REQ_ACCOUNT_UPDATES_MULTI),
                    str(OUT.CANCEL_ACCOUNT_UPDATES_MULTI)}):
                request_id = int(fields[2])
                report['wire_attempts'][-1]['purpose'] = 'ENTRY_SETTLED_CASH'
                if opcode == str(OUT.CANCEL_ACCOUNT_UPDATES_MULTI):
                    if request_id not in owned_capital_reads:
                        raise ForbiddenExternalIO('UNOWNED_SYNTHETIC_SETTLED_CASH_CANCEL')
                    owned_capital_reads.remove(request_id)
                    return
                query = client._request_context_by_req_id.get(request_id, {}).get('account_currency_query')
                if (not query or not query.get('settled_usd') or fields[3:6] != [account, '', '0']
                        or 'paper_settled_cash_rows' not in facts):
                    raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_SETTLED_CASH_REQUEST')
                owned_capital_reads.add(request_id)
                for row in facts['paper_settled_cash_rows']:
                    client.accountUpdateMulti(request_id, row.get('account', account), '',
                        row['tag'], row['value'], row['currency'])
                client.accountUpdateMultiEnd(request_id)
                report['native_read_requests'].append(dict(opcode=opcode, request_id=request_id,
                    request_type='USD_SECURITIES_SETTLED_CASH', status=query['status']))
                return
            if (facts.get('observe_pristine_paper_cycle') and capital_owner_read[0]
                    and opcode in {str(OUT.REQ_ACCOUNT_SUMMARY), str(OUT.CANCEL_ACCOUNT_SUMMARY)}):
                report['wire_attempts'][-1]['purpose'] = 'ENTRY_CAPITAL'
                request_id = int(fields[2])
                if opcode == str(OUT.CANCEL_ACCOUNT_SUMMARY):
                    if request_id not in owned_capital_reads:
                        raise ForbiddenExternalIO('UNOWNED_SYNTHETIC_CAPITAL_CANCEL')
                    owned_capital_reads.remove(request_id)
                    return
                query = client._request_context_by_req_id.get(request_id, {}).get('account_currency_query')
                tags = set(fields[4].split(','))
                if (not query or fields[3] != 'All' or query['account'] != account
                        or tags not in ({'$LEDGER'}, {'NetLiquidation', 'AvailableFunds', 'BuyingPower'})):
                    raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_CAPITAL_REQUEST')
                owned_capital_reads.add(request_id)
                currency_rows = [dict(tag='CashBalance', value='10000', currency='USD'),
                    dict(tag='AccruedCash', value='0', currency='USD')]
                capital_rows = [dict(tag=tag, value='10000', currency='USD')
                    for tag in ('NetLiquidation', 'AvailableFunds', 'BuyingPower')]
                response = facts.get('paper_capital_response', {})
                currency_read = tags == {'$LEDGER'}
                rows = (response.get('currency_rows', currency_rows) if currency_read
                    else response.get('capital_rows', capital_rows))
                for row in rows:
                    client.accountSummary(request_id, response.get('account', account),
                        row['tag'], row['value'], row['currency'])
                client.accountSummaryEnd(request_id)
                report['native_read_requests'].append(dict(opcode=opcode, request_id=request_id,
                    request_type='ACCOUNT_CAPITAL_CURRENCY' if currency_read else 'ACCOUNT_CAPITAL',
                    status=query['status']))
                return
            if (facts.get('observe_pristine_paper_positive_fee_feedback')
                    and facts.get('observe_pristine_paper_cycle') and opcode in {'62','63'}):
                from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
                request_id,role,context,query = validate_pristine_paper_currency_read(
                    actual_client=client,expected_client=client,core=core,
                    plan=facts['paper_memory_plan'],fields=fields,owned_reads=owned_currency_reads,
                    response=facts['paper_currency_response'],now=observed,
                    monotonic_now=real_elapsed_time.monotonic(),
                    max_scope_age=get_ibkr_snapshot_max_age_seconds(),
                    **({'first_sdk_source':first_sdk_source} if facts.get('observe_pristine_paper_first_sdk_zero_fee_feedback') else {}))
                if role == 'REQUEST':
                    record = dict(context=context,query=query,client=client,
                        account=query['account'],epoch=query['epoch'],cancelled=False,end_observed=False)
                    owned_currency_reads[request_id] = record
                    response = facts['paper_currency_response']
                    for row in response['rows']:
                        client.accountSummary(request_id,response['account'],row['tag'],row['value'],row['currency'])
                    client.accountSummaryEnd(request_id)
                    record['end_observed'] = (query['status']=='COMPLETE' and query['event'].is_set()
                        and query['currency']==facts['paper_memory_plan']['currency']
                        and query['tags']=={'CashBalance','AccruedCash'})
                    report['native_read_requests'].append(dict(opcode=opcode,request_id=request_id,
                        request_type='ACCOUNT_CURRENCY_STRICT',account=query['account'],
                        epoch=query['epoch'],currency=query['currency'],status=query['status'],
                        completed_at=plain(query['completed_at']),end_observed=record['end_observed']))
                else:
                    owned_currency_reads[request_id]['cancelled'] = True
                    report['native_read_requests'].append(dict(opcode=opcode,request_id=request_id,
                        request_type='OWNED_ACCOUNT_CURRENCY_CANCEL',account=query['account'],
                        epoch=query['epoch'],currency=query['currency'],status=query['status'],
                        active_type_absent=request_id not in client._request_type_by_req_id,
                        query_retired=context.get('account_currency_query') is None))
                return  # Synthetic read cleanup, never an order cancellation.
            if facts.get('observe_pristine_paper_cycle'):
                if opcode == str(OUT.REQ_POSITIONS_MULTI):
                    request_id = int(fields[2])
                    if (client._request_type_by_req_id.get(request_id) != 'POSITIONS_MULTI'
                            or fields[3] != account or fields[4]):
                        raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_POSITION_REQUEST')
                    owned_position_reads.add(request_id)
                    for row in positions:
                        contract = scanner_contract_details(row.symbol, candidates[row.symbol]).contract
                        client.positionMulti(request_id, row.account, '', contract, row.position, row.avgCost)
                    client.positionMultiEnd(request_id)
                    report['native_read_requests'].append(dict(opcode=opcode, request_id=request_id,
                        request_type='POSITIONS_MULTI', rows=len(positions)))
                    return
                if opcode == str(OUT.CANCEL_POSITIONS_MULTI) and int(fields[2]) in owned_position_reads:
                    owned_position_reads.remove(int(fields[2]))
                    return
            if facts.get('observe_pristine_native_scanner'):
                if opcode == str(OUT.REQ_OPEN_ORDERS):
                    for row in orders:
                        client.openOrder(row.orderId, row.contract, row.order, row.orderState)
                    client.openOrderEnd()
                    report['native_read_requests'].append(dict(opcode=opcode,
                        request_type='CURRENT_CLIENT_OPEN_ORDERS', rows=len(orders)))
                    return
                if opcode == str(OUT.REQ_SCANNER_SUBSCRIPTION):
                    request_id = int(fields[1])  # SDK omits version on this server.
                    if (client._request_type_by_req_id.get(request_id) != 'SCANNER_DATA'
                            or fields[3] != 'STK' or fields[5] != 'TOP_PERC_GAIN'):
                        raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_SCANNER_REQUEST')
                    owned_scanner_reads.add(request_id)
                    for rank, (symbol, row) in enumerate(candidates.items()):
                        client.scannerData(request_id, rank, scanner_contract_details(symbol, row),
                            '', '', '', '')
                    client.scannerDataEnd(request_id)
                    report['native_read_requests'].append(dict(opcode=opcode, request_id=request_id,
                        request_type='SCANNER_DATA', rows=len(candidates)))
                    return
                if opcode == str(OUT.CANCEL_SCANNER_SUBSCRIPTION) and int(fields[2]) in owned_scanner_reads:
                    owned_scanner_reads.remove(int(fields[2]))
                    return
            if opcode in {str(OUT.REQ_CONTRACT_DATA),str(OUT.REQ_MKT_DATA)}:
                request_id = int(fields[2])
                context = client._request_context_by_req_id.get(request_id,{})
                symbol = context.get('symbol')
                row = candidates.get(symbol)
                expected = ('CONTRACT_DETAILS' if opcode==str(OUT.REQ_CONTRACT_DATA) else 'MARKET_DATA')
                if row is None or context.get('request_type')!=expected or context.get('con_id') not in (0,row['con_id']):
                    raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_READ_SCOPE:'+opcode)
                report['native_read_requests'].append(dict(opcode=opcode,request_id=request_id,
                    symbol=symbol,request_type=expected,con_id=row['con_id']))
                if expected=='CONTRACT_DETAILS':
                    detail=scanner_contract_details(symbol,row)
                    client.contractDetails(request_id,detail)
                    client.contractDetailsEnd(request_id)
                else:
                    owned_quote_reads.add(request_id)
                    client.marketDataType(request_id,{'LIVE':1,'FROZEN':2,'DELAYED':3,'DELAYED_FROZEN':4}[row['returned_market_data_type']])
                    for kind,value in ((1,row['bid']),(2,row['ask']),(4,row['last_price']),(9,row['prev_close'])):
                        client.tickPrice(request_id,kind,value,None)
                    client.tickSize(request_id,8,row['volume'])
                    stamp=datetime.fromisoformat(row['quote_timestamp_utc'])
                    client.tickString(request_id,45,str(int(stamp.timestamp())))
                    if row['snapshot_complete'] is True:
                        client.tickSnapshotEnd(request_id)
                return
            if opcode==str(OUT.REQ_MARKET_DATA_TYPE):
                # Actual quote owner selects its request mode before reqMktData.
                if int(fields[2])!=client._requested_market_data_type_code or not candidates:
                    raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_READ_MODE')
                report['native_read_requests'].append(dict(opcode=opcode,request_type='MARKET_DATA_MODE',mode=int(fields[2])))
                return
            if opcode==str(OUT.CANCEL_MKT_DATA) and int(fields[2]) in owned_quote_reads:
                report['native_read_requests'].append(dict(opcode=opcode,request_type='OWNED_MARKET_DATA_CANCEL',request_id=int(fields[2])))
                return  # Read subscription cleanup, never an order cancellation.
            if (facts.get('paper_rvol20d_wire_bars') and opcode == str(OUT.REQ_HISTORICAL_DATA)
                    and len(fields) == 24 and fields[16] == '1 day'
                    and fields[17] in {'20 D', '35 D'}
                    and fields[18:23] == ['1', 'TRADES', '1', '0', '']):
                from ibapi.common import BarData
                request_id = int(fields[1])
                plan = facts['paper_memory_plan']
                state = client._historical_states.get(request_id)
                if (fields[2:5] != [str(plan['con_id']), plan['symbol'], 'STK']
                        or fields[9] != plan['exchange'] or fields[11] != plan['currency']
                        or fields[15] != '' or state is None or state['status'] != 'PENDING'
                        or not state['sent'] or request_id in owned_history_reads
                        or client._request_type_by_req_id.get(request_id) != 'HISTORICAL_DATA'
                        or client._request_id_conflicted(request_id)):
                    raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_ADV20_SCOPE')
                owned_history_reads.add(request_id)
                supplied_bars = (facts['paper_rvol20d_wire_bars'] if fields[17] == '35 D'
                    else facts.get('paper_adv20_wire_bars'))
                if supplied_bars is None:
                    raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_ADV20_DURATION')
                for supplied in supplied_bars:
                    bar = BarData()
                    for key, value in supplied.items():
                        setattr(bar, key, value)
                    client.historicalData(request_id, bar)
                client.historicalDataEnd(request_id, '', '')
                report['native_read_requests'].append(dict(opcode=opcode, request_id=request_id,
                    symbol=plan['symbol'], request_type='HISTORICAL_DATA', timeframe='1 day',
                    duration=fields[17], con_id=plan['con_id'], source_count=len(supplied_bars)))
                return
            if facts.get('observe_pristine_paper_cycle') and opcode==str(OUT.REQ_HISTORICAL_DATA):
                from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
                from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
                from ibapi.common import BarData
                request = resolve_intraday_timeframe_request(timeframe='10s',requested_bars=10)
                bars = source_bars.get('10s',[])
                request_id = validate_pristine_paper_history_read(actual_client=client,expected_client=client,
                    core=core,plan=facts['paper_memory_plan'],fields=fields,owned_reads=owned_history_reads,
                    timeframe_request=request,source_response=facts.get('historical_source_responses',{}).get('10s',{}),
                    supplied_bars=bars,now=observed,monotonic_now=real_elapsed_time.monotonic(),
                    max_scope_age=get_ibkr_snapshot_max_age_seconds(),
                    **({'first_sdk_source':first_sdk_source} if facts.get('observe_pristine_paper_first_sdk_zero_fee_feedback') else {}))
                owned_history_reads.add(request_id)
                report['native_read_requests'].append(dict(opcode=opcode,request_type='HISTORICAL_DATA',
                    request_id=request_id,symbol=facts['paper_memory_plan']['symbol'],timeframe='10s',
                    source_dates=[bar.timestamp.isoformat() for bar in bars],source_count=len(bars)))
                for supplied in bars:
                    bar = BarData()
                    # Existing callback date field carries the ORIGINAL supplied
                    # aware ISO time. This is no broker date-wire normalization
                    # certificate and never retimes a pre-fill completed bar.
                    bar.date = supplied.timestamp.isoformat()
                    for name in ('open','high','low','close','volume'):
                        setattr(bar,name,getattr(supplied,name))
                    client.historicalData(request_id,bar)
                client.historicalDataEnd(request_id,bars[0].timestamp.isoformat(),bars[-1].timestamp.isoformat())
                return  # Normal End-complete nonstreaming reads need no opcode25.
        raise ForbiddenExternalIO('UNSUPPLIED_SYNTHETIC_PROVIDER_REQUEST:' + opcode)
    client.sendMsg = send_message
    EClient.connect = no_network
    if facts.get('observe_pristine_paper_cycle'):
        from types import MethodType
        from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
        paper_plan = facts['paper_memory_plan']
        actual_capital_snapshot = client.account_capital_snapshot
        def observe_capital_snapshot(**kwargs):
            capital_owner_read[0] = True
            try:
                return actual_capital_snapshot(**kwargs)
            finally:
                capital_owner_read[0] = False
        client.account_capital_snapshot = observe_capital_snapshot
        symbol = paper_plan['symbol']
        initial_sample = client.get_market_snapshot(symbol).volume_evidence
        if facts.get('paper_volume_comparison'):
            from src.ibkr.volume_calibration import prepare_paper_volume_calibration
            from src.domain.volume_evidence import verified_volume_shares
            volume_contract = client.resolve_contract(symbol).contract
            native_history = client.reqHistoricalData(volume_contract, durationStr='20 D')
            probe = Path.cwd() / 'volume-probe.json'
            comparison = Path.cwd() / 'volume-comparison.json'
            witness = Path.cwd() / 'volume-witness.json'
            probe.write_text(json.dumps({'watchlist': initial_sample,
                'history': {**native_history.volume_basis,
                            'bars': [[row['date'], row['volume']] for row in native_history.raw_source_bars]}}))
            comparison.write_text(json.dumps(facts['paper_volume_comparison']))
            prepare_paper_volume_calibration(probe, comparison, witness, now=Clock.now(timezone.utc))
            os.environ['ROSS_TWS_VOLUME_COMPARATOR_PATH'] = str(witness)
            report['verified_native_volume_source'] = (
                verified_volume_shares(client.get_market_snapshot(symbol).volume_evidence) is not None)
        else:
            reference = facts.get('paper_volume_reference_shares', 2_000_000)
            report['verified_native_volume_source'] = client.verify_us_stock_share_volume(
                initial_sample, reference_shares=reference, observed_at=Clock.now(timezone.utc),
                con_id=paper_plan['con_id'], send_us_stock_market_data_in_lots=False)
        report['synthetic_memory_dispatches'] = []
        report['paper_external_steps'] = []
        delivered_fee_executions = set()
        if facts.get('observe_pristine_paper_positive_fee_feedback'):
            report['positive_fee_callbacks'] = []
        if first_sdk_source is not None:
            report['first_sdk_fee_callbacks'] = []
        report['trade_exit_shutdown_calls'] = []
        from src.execution.trade_exit_engine import TradeExitEngine
        actual_trade_exit_shutdown = TradeExitEngine.shutdown
        def observed_trade_exit_shutdown(actual_engine, *args, **kwargs):
            report['trade_exit_shutdown_calls'].append(dict(cycle=active_cycle[0],
                core_owned=core is not None and actual_engine is core.trade_exit_engine))
            return actual_trade_exit_shutdown(actual_engine, *args, **kwargs)
        TradeExitEngine.shutdown = observed_trade_exit_shutdown
        def memory_place_order(actual_client, native_id, contract, native):
            committed = native_namespace(database_snapshot())
            root_id, role = validate_pristine_paper_memory_write(
                actual_client=actual_client, expected_client=client, core=core, plan=paper_plan,
                dispatches=report['synthetic_memory_dispatches'], native_id=native_id,
                contract=contract, native=native, committed=committed,
                risk_rows=report.get('risk_evaluations', []), now=observed,
                max_scope_age=get_ibkr_snapshot_max_age_seconds())
            # No SDK encoder/sendMsg call: this single instance has a provided
            # memory-only external exchange. Global mutation barriers remain.
            report['synthetic_memory_dispatches'].append(dict(role=role, native_id=native_id,
                root_id=root_id, contract=plain(contract), order=plain(native),
                committed_before_ack=copy.deepcopy(committed), cycle=active_cycle[0]))
            supplied_contract = Contract()
            for name,value in dict(symbol=paper_plan['symbol'], conId=paper_plan['con_id'],
                    exchange=paper_plan['exchange'], currency=paper_plan['currency'], secType='STK').items():
                setattr(supplied_contract,name,value)
            supplied_order = copy.deepcopy(native)
            supplied_order.account = paper_plan['account']
            supplied_order.clientId = paper_plan['client_id']
            if role == 'stop':
                stop_observation = facts.get('paper_initial_stop_observation', 'working')
                if 'paper_initial_stop_perm_id' in facts:
                    supplied_order.permId = facts['paper_initial_stop_perm_id']
                if stop_observation == 'missing':
                    return
                if stop_observation == 'rejected':
                    client.orderStatus(native_id, 'Inactive', 0, native.totalQuantity,
                        0., 0, native.parentId, 0., paper_plan['client_id'], '', 0.)
                    return
                if stop_observation == 'wrong-price':
                    supplied_order.auxPrice += 0.01
                if stop_observation == 'foreign-account':
                    supplied_order.account = 'DU10002'
                if stop_observation in {'foreign-client', 'wrong-client'}:
                    supplied_order.clientId += 1
                if stop_observation in {'foreign-contract', 'wrong-contract'}:
                    supplied_contract.conId += 1
            row = NS(orderId=native_id, contract=supplied_contract, order=supplied_order,
                orderState=NS(status='Submitted'))
            orders.append(row)
            client.openOrder(native_id, supplied_contract, supplied_order, row.orderState)
            client.orderStatus(native_id, 'Submitted', 0, native.totalQuantity, 0., 0, native.parentId,
                0., paper_plan['client_id'], '', 0.)
        client.placeOrder = MethodType(memory_place_order,client)

    report['database_before'] = database_snapshot()
    report['native_before'] = native_namespace(report['database_before'])
    if fault == 'timeout':
        # Supervision-only adversity at a controlled external setup boundary.
        # No startup/recovery/admission owner or constructor outcome is replaced.
        record_phase('SUPERVISION_TIMEOUT_BEFORE_CORE_CONSTRUCTION')
        write_child_json(report_path, plain(report))
        threading.Event().wait(30)
    record_phase('CORE_CONSTRUCTION')
    # Invoke the ordinary constructor, including every actual startup owner.
    # If construction fails, process exit closes otherwise unreachable handles.
    if facts.get('force_native_restart_late_failure') is True:
        original_feedback_gate = execution_module.ExecutionEngine._native_feedback_blocks_new_entries
        original_restart_finalize = execution_module.ExecutionEngine.finalize_native_startup_recovery
        def force_restart_feedback_block(owner):
            result = original_feedback_gate(owner)
            return True if owner.startup_recovery_complete() else result
        def capture_restart_financial_baseline(owner, trade_management_engine):
            report['native_restart_financial_baseline'] = plain(dict(
                daily_risk_state=owner.daily_risk_governor.state,
                daily_risk_decision=owner.daily_risk_governor.last_decision,
            ))
            return original_restart_finalize(owner, trade_management_engine)
        execution_module.ExecutionEngine._native_feedback_blocks_new_entries = force_restart_feedback_block
        execution_module.ExecutionEngine.finalize_native_startup_recovery = capture_restart_financial_baseline
    if facts.get('seed_unrelated_restart_exec_id') is True:
        from src.execution.trade_management_engine import TradeManagementEngine
        original_restore_relationship_state = TradeManagementEngine.restore_relationship_state
        def restore_with_unrelated_execution(owner):
            original_restore_relationship_state(owner)
            owner._seen_exec_ids.add('unrelated-restart-execution')
        TradeManagementEngine.restore_relationship_state = restore_with_unrelated_execution
    try:
        report['constructor_count'] += 1
        core = core_module.CoreOrchestrator()
        report['constructor_complete'] = True
    except BaseException as exc:
        report['constructor_exception'] = exception_record(exc)
    engine = getattr(core, 'execution_engine', None)
    if engine is not None:
        report['after_constructor'] = engine_snapshot(engine)
        if facts.get('inspect_committed_accounting'):
            if (not engine._native_quarantined or engine._native_orders
                    or facts.get('observe_pristine_paper_cycle') or facts.get('paper_cycle_steps')):
                raise ForbiddenExternalIO('COLD_ACCOUNTING_INSPECTION_REQUIRES_UNADOPTED_NATIVE_QUARANTINE')
            report['daily_risk_after_constructor'] = plain(core.daily_risk_governor.state)
            report['committed_accounting'] = plain(core.trade_lifecycle_engine.committed_accounting_snapshot(
                run_mode=core.run_mode.value,trading_day_for=core.daily_risk_governor.trading_day_for))
            report['runtime_accounting_fences'] = plain(dict(
                native_feedback=core.trade_lifecycle_engine._native_feedback,
                committed_event_ids=core.trade_lifecycle_engine._native_committed_event_ids,
                fees=core.trade_lifecycle_engine._native_roundtrip_fees,
                valuations=core.trade_lifecycle_engine._native_valuations))
            report['cold_accounting_daily_decision'] = core.daily_risk_governor.evaluate(
                run_mode=core.run_mode.value,now=observed,recovery_complete=engine.startup_recovery_complete(),
                audit_payload=dict(source='COLD_ACCOUNTING_READ_ONLY_INSPECTION')).to_dict()
        report['types'] = {'core': type(core).__module__ + '.' + type(core).__name__,
            'engine': type(engine).__module__ + '.' + type(engine).__name__,
            'provider': type(engine.provider).__module__ + '.' + type(engine.provider).__name__,
            'broker': type(engine.broker).__module__ + '.' + type(engine.broker).__name__,
            'manager': type(manager).__module__ + '.' + type(manager).__name__,
            'client': type(client).__module__ + '.' + type(client).__name__}
    report['database_after_constructor'] = database_snapshot()
    report['native_after_constructor'] = native_namespace(report['database_after_constructor'])
    if report['constructor_complete'] and observe_pristine_cycle:
        report['registry_evaluations'] = []
        report['decision_artifacts'] = []
        report['risk_evaluations'] = []
        report['focus_selections'] = []
        for strategy in core.strategy_runner.strategies:
            registry = getattr(strategy, '_pattern_registry', None)
            if registry is None:
                continue
            actual_registry_run = registry.run
            def observed_registry(inputs, _actual=actual_registry_run, **kwargs):
                result = _actual(inputs, **kwargs)
                report['registry_evaluations'].append(plain(dict(
                    result_count=len(result), results=result, source=inputs)))
                return result
            registry.run = observed_registry
        actual_artifact_builder = core_module.build_decision_artifact
        def observed_artifact(**kwargs):
            artifact = actual_artifact_builder(**kwargs)
            report['decision_artifacts'].append(plain(artifact))
            return artifact
        core_module.build_decision_artifact = observed_artifact
        actual_risk = core.risk_engine.evaluate_trade_intent
        def observed_risk(intent, *args, **kwargs):
            decision = actual_risk(intent, *args, **kwargs)
            decision_view = {name: value for name, value in vars(decision).items()
                if name != 'paper_entry_capital'}
            report['risk_evaluations'].append(dict(intent=plain(intent), decision=plain(decision_view)))
            return decision
        core.risk_engine.evaluate_trade_intent = observed_risk
        actual_focus = scanner_runner._select_ross_focus_contexts
        def observed_focus(contexts, news, thresholds, **kwargs):
            result = actual_focus(contexts, news, thresholds, **kwargs)
            report['focus_selections'].append(dict(contexts=plain(contexts), news=plain(news),
                selected=plain(result)))
            return result
        scanner_runner._select_ross_focus_contexts = observed_focus
        if facts.get('observe_pristine_paper_cycle'):
            report['execution_results'] = []
            if facts.get('observe_pristine_paper_loss_feedback'):
                report['exposure_release_calls'] = []
                for label,owner in (('capital',core.execution_engine.capital_authority),
                        ('allocation',core.execution_engine.strategy_allocation_authority)):
                    actual_release = owner.release_exposure
                    def observed_release(*args,_actual=actual_release,_owner=owner,_label=label,**kwargs):
                        return observed_pristine_paper_exposure_release(_actual,_owner,_label,*args,**kwargs)
                    owner.release_exposure = observed_release
            actual_execute = core.execution_engine.execute_trade
            def observed_execute(decision):
                result = actual_execute(decision)
                report['execution_results'].append(plain(result))
                return result
            core.execution_engine.execute_trade = observed_execute
            report['selected_failure_evaluations'] = []
            actual_selected_failure = core.trade_management_engine.evaluate_selected_completed_failure
            def observed_selected_failure(order,bars,**kwargs):
                result = actual_selected_failure(order,bars,**kwargs)
                report['selected_failure_evaluations'].append(dict(root_id=order['request']['client_order_id'],
                    bars=plain(bars),result=plain(result),observed_at=plain(kwargs['observed_at'])))
                return result
            core.trade_management_engine.evaluate_selected_completed_failure = observed_selected_failure
    if report['constructor_complete']:
        def run_actual_cycle(scenario_name=None, scenario_cycle=None):
            index = len(report['cycles']) + 1
            if index > 26:
                raise ValueError('COLD_CORE_TOTAL_CYCLE_LIMIT_IS_TWENTY_SIX')
            active_cycle[0] = index
            record_phase('CORE_CYCLE_' + str(index))
            cycle = {'index': index, 'scenario': scenario_name,
                     'scenario_cycle': scenario_cycle,
                     'cached_reads_before': len(report['cached_order_status_reads'])}
            events_before = len(core.event_collector.snapshot_all())
            try:
                report['cycle_attempted'] = True
                cycle['result'] = core.run_once()
                report['cycle_result'] = cycle['result']
            except BaseException as exc:
                cycle['exception'] = exception_record(exc)
                report['cycle_exception'] = cycle['exception']
            cycle['engine'] = engine_snapshot(core.execution_engine)
            governor = core.daily_risk_governor
            cycle['daily_risk'] = dict(state=plain(governor.state),
                decision=(governor.last_decision.to_dict() if governor.last_decision is not None else None))
            if facts.get('observe_pristine_paper_positive_fee_feedback'):
                from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
                cycle['fee_feedback'] = plain(core.trade_lifecycle_engine.native_fee_feedback_snapshot(
                    now=observed,max_age_seconds=get_ibkr_snapshot_max_age_seconds()))
                cycle['fee_source_observations'] = plain(tuple({key:
                    (dict(value) if key in {'execution','first_report','latest_report'} and value is not None else value)
                    for key,value in row.items()}
                    for dispatch in report['synthetic_memory_dispatches']
                    for row in client.cached_native_execution_fees(dispatch['native_id'])))
            if facts.get('observe_pristine_paper_loss_feedback'):
                cycle['exposure_release_calls_after'] = len(report['exposure_release_calls'])
            cycle['database'] = database_snapshot()
            cycle['native'] = native_namespace(cycle['database'])
            cycle['cached_reads_after'] = len(report['cached_order_status_reads'])
            cycle['sdk_attempts_after'] = len(report['sdk_attempts'])
            cycle['events'] = plain(core.event_collector.snapshot_all()[events_before:])
            cycle['fault_events'] = [event for event in cycle['events']
                if event.get('event_type') in {'FAULT_DETECTED', 'FAULT_ACTION_TAKEN'}]
            cycle['external_provider_calls_after'] = len(report['external_provider_calls'])
            cycle['external_history_calls_after'] = len(report['external_history_calls'])
            report['cycles'].append(cycle)
            report['after_cycle'] = cycle['engine']
            return index
        paper_steps = facts.get('paper_cycle_steps')
        if paper_steps is not None:
            if (not facts.get('observe_pristine_paper_cycle') or scenarios is not None
                    or not isinstance(paper_steps,list) or not 1 <= len(paper_steps) <= 5):
                raise ValueError('PRISTINE_PAPER_STEPS_INVALID')
            from decimal import Decimal
            from ibapi.execution import Execution
            report['paper_execution_callbacks'] = []
            for step in paper_steps:
                observed = datetime.fromisoformat(step['now'])
                if 'market_quote' in step:
                    from src.config.runtime_config import get_ibkr_snapshot_max_age_seconds
                    update = validate_pristine_paper_market_fact(plan=facts['paper_memory_plan'],
                        quote=step['market_quote'],now=observed,max_age=get_ibkr_snapshot_max_age_seconds())
                    candidates[facts['paper_memory_plan']['symbol']].update(update)
                positions = [NS(**row) for row in step['positions']]
                supplied_orders = []
                for raw in step['open_orders']:
                    matches = [row for row in report['synthetic_memory_dispatches'] if row['role']==raw['leg']]
                    if len(matches)!=1:
                        raise ForbiddenExternalIO('UNBOUND_PAPER_INVENTORY_LEG')
                    bound = matches[0]
                    value = copy.deepcopy(raw)
                    value['orderId'] = bound['native_id']
                    if value['order'].get('orderRef') == '$RETAINED_ROOT':
                        value['order']['orderRef'] = bound['root_id']
                    if value['order'].get('orderRef') == 'PROTECT|$RETAINED_ROOT':
                        value['order']['orderRef'] = 'PROTECT|' + bound['root_id']
                    if value['order'].get('parentId') == '$ENTRY_NATIVE_ID':
                        value['order']['parentId'] = next(row['native_id'] for row in
                            report['synthetic_memory_dispatches'] if row['role']=='entry')
                    supplied_orders.extend(native_inventory([value]))
                orders = supplied_orders
                client._open_orders_snapshot = {row.orderId:row for row in orders}
                for row in orders:
                    client.openOrder(row.orderId,row.contract,row.order,row.orderState)
                for raw in step.get('executions', []):
                    bound = validate_pristine_paper_execution_fact(actual_client=client,expected_client=client,
                        core=core,plan=facts['paper_memory_plan'],dispatches=report['synthetic_memory_dispatches'],
                        raw=raw,now=observed)
                    contract = Contract()
                    for name,value in raw['contract'].items():
                        setattr(contract,name,value)
                    execution = Execution()
                    for name,value in raw['execution'].items():
                        setattr(execution,name,Decimal(str(value)) if name in {'shares','cumQty'} else value)
                    execution.orderId = bound['native_id']
                    if not (facts.get('paper_stop_status_first') and raw['leg']=='stop'
                            and step['name']=='LATER_PROTECTIVE_FILL'):
                        client.execDetails(-1,contract,execution)
                    status = raw['status']
                    first_stop_status = raw['leg']=='stop' and step['name']=='LATER_PROTECTIVE_FILL'
                    status_perm_id = facts.get('paper_first_stop_fill_status_perm_id', 0) if first_stop_status else 0
                    status_parent_id = bound['order']['parentId']
                    status_client_id = raw['execution']['clientId']
                    if first_stop_status:
                        status_parent_id = facts.get('paper_first_stop_fill_status_parent_id', status_parent_id)
                        status_client_id = facts.get('paper_first_stop_fill_status_client_id', status_client_id)
                    client.orderStatus(bound['native_id'],status['status'],status['filled'],
                        status['remaining'],status['avgFillPrice'],status_perm_id,status_parent_id,
                        status['avgFillPrice'],status_client_id,'',0.)
                    report['paper_execution_callbacks'].append(dict(leg=raw['leg'],native_id=bound['native_id'],
                        root_id=bound['root_id'],parent_id=bound['order']['parentId'],execution=plain(execution)))
                for raw_fee in step.get('commissions',[]):
                    if not facts.get('observe_pristine_paper_positive_fee_feedback'):
                        raise ForbiddenExternalIO('UNSUPPLIED_PRISTINE_PAPER_FEE_CALLBACK')
                    destination = 'positive_fee_callbacks' if first_sdk_source is None else 'first_sdk_fee_callbacks'
                    report[destination].append(deliver_pristine_paper_fee_fact(
                        client=client,core=core,plan=facts['paper_memory_plan'],
                        dispatches=report['synthetic_memory_dispatches'],raw=raw_fee,
                        delivered=delivered_fee_executions,now=observed,
                        **({'first_sdk_source':first_sdk_source} if facts.get('observe_pristine_paper_first_sdk_zero_fee_feedback') else {})))
                report['paper_external_steps'].append(plain(step))
                run_actual_cycle(step['name'],1)
        elif scenarios is None:
            cycle_count = int(facts.get('cycles', 2))
            if not 0 <= cycle_count <= 5:
                raise ValueError('COLD_CORE_CYCLE_COUNT_MUST_BE_BETWEEN_ZERO_AND_FIVE')
            for _ in range(cycle_count):
                run_actual_cycle()
        else:
            report['scenario_scope'] = 'EXTERNAL_ADVERSITY_AFTER_ONE_FRESH_CONSTRUCTOR'
            for scenario in scenarios:
                active_scenario[0] = scenario['name']
                scenario_report = {'name': scenario['name'], 'cycle_indices': [],
                    'applied_external_facts': apply_external_scenario(scenario),
                    'external_fact_availability': external_availability_witness()}
                report['scenarios'].append(scenario_report)
                for index in (1, 2):
                    scenario_report['cycle_indices'].append(run_actual_cycle(scenario['name'], index))
            active_scenario[0] = None
        active_cycle[0] = None
        report['events'] = plain(core.event_collector.snapshot_all())
        report['registry'] = plain(core.trade_registry.snapshot())
    if report['constructor_complete'] and facts.get('recovered_stop_steps') is not None:
        steps = facts['recovered_stop_steps']
        engine = core.execution_engine
        roots = [(key,row) for key,row in engine._native_orders.items()
                 if row.get('protection_parent_order_id') is None]
        report['recovered_stop_precondition'] = dict(
            observe_pristine_cycle=observe_pristine_cycle,
            run_mode=core.run_mode.value,
            root_count=len(roots),
            steps_list=isinstance(steps,list),
            step_count=(len(steps) if isinstance(steps,list) else None),
            native_quarantined=engine._native_quarantined,
            startup_recovery_complete=engine.startup_recovery_complete(),
            native_order_ids=sorted(engine._native_orders),
        )
        if (observe_pristine_cycle or core.run_mode.value != 'PAPER'
                or len(roots) != 1 or not isinstance(steps,list) or len(steps) != 2
                or engine._native_quarantined or not engine.startup_recovery_complete()):
            raise ForbiddenExternalIO(
                'RECOVERED_STOP_REPLAY_PRECONDITION:' + repr(recovery_returns[-6:])
                + json.dumps(report['recovered_stop_precondition'], sort_keys=True))
        root_id, root = roots[0]
        children = [(key,row) for key,row in engine._native_orders.items()
                    if row.get('protection_parent_order_id') == root_id]
        if len(children) != 1:
            raise ForbiddenExternalIO('RECOVERED_STOP_REPLAY_CHILD')
        child_id, child = children[0]
        entry_native = int(root['broker_order_id'])
        stop_native = int(child['broker_order_id'])
        before_events = database_snapshot().get('trade_lifecycle_events', [])
        report['recovered_stop_cycles'] = []
        from decimal import Decimal
        from ibapi.contract import Contract
        from ibapi.execution import Execution
        for index, step in enumerate(steps):
            executions = step.get('executions', [])
            if (len(executions) != 1 or executions[0].get('leg') != 'stop'
                    or step.get('positions') or step.get('open_orders')):
                raise ForbiddenExternalIO('RECOVERED_STOP_REPLAY_FACTS')
            raw = executions[0]
            observed = datetime.fromisoformat(step['now'])
            if (observed.tzinfo is None or raw['contract'].get('conId') != root['security_id']
                    or raw['contract'].get('symbol') != root['symbol']
                    or raw['execution'].get('clientId') != root['native_client_id']
                    or Decimal(str(raw['execution'].get('shares'))) != Decimal(1)
                    or Decimal(str(raw['execution'].get('cumQty'))) != Decimal(1)):
                raise ForbiddenExternalIO('RECOVERED_STOP_REPLAY_IDENTITY')
            positions = []
            orders = []
            client._open_orders_snapshot = {}
            contract = Contract()
            for name,value in raw['contract'].items():
                setattr(contract,name,value)
            execution = Execution()
            for name,value in raw['execution'].items():
                setattr(execution,name,Decimal(str(value)) if name in {'shares','cumQty'} else value)
            execution.orderId = stop_native
            client.execDetails(-1,contract,execution)
            status = raw['status']
            client.orderStatus(stop_native,status['status'],status['filled'],
                status['remaining'],status['avgFillPrice'],status['permId'],entry_native,
                status['avgFillPrice'],raw['execution']['clientId'],'',0.)
            engine.collect_relationship_updates(
                result_processor=lambda result:
                    core._apply_execution_results_to_trade_management([result]))
            snapshot = database_snapshot()
            report['recovered_stop_cycles'].append(dict(
                index=index, engine=engine_snapshot(engine), database=snapshot))
        final_events = report['recovered_stop_cycles'][-1]['database'].get(
            'trade_lifecycle_events', [])
        exits = [row for row in final_events if row['event_type'] == 'STOP_EXIT']
        if (len(before_events) != 1 or before_events[0]['event_type'] != 'ENTRY_FILL'
                or before_events[0] not in final_events or len(final_events) != 2
                or report['recovered_stop_cycles'][0]['database']['trade_lifecycle_events'] != final_events
                or len(exits) != 1 or exits[0]['lifecycle_trade_id'] != root_id
                or exits[0]['symbol'] != root['symbol'] or exits[0]['quantity'] != 1
                or exits[0]['run_id'] != before_events[0]['run_id']
                or str(exits[0]['order_id']) != str(stop_native)
                or exits[0]['execution_id'] != steps[0]['executions'][0]['execution']['execId']):
            raise ForbiddenExternalIO('RECOVERED_STOP_REPLAY_NOT_IDEMPOTENT')
        report['events'] = plain(core.event_collector.snapshot_all())
        report['registry'] = plain(core.trade_registry.snapshot())
    report['database_after_cycle'] = database_snapshot()
    report['native_after_cycle'] = native_namespace(report['database_after_cycle'])
    if facts.get('observe_pristine_paper_cycle'):
        report['native_history_pending_ids'] = sorted(client._historical_states)
    report['mutation_attempts'] = mutation_snapshot()
    if facts.get('paper_pending_shutdown'):
        from src.core.stop_controller import StopMode
        from decimal import Decimal
        from ibapi.execution import Execution

        record_phase('CONTROLLED_PENDING_ENTRY_SHUTDOWN')
        case = facts['paper_pending_shutdown']
        entry, = report['synthetic_memory_dispatches']
        entry_id = entry['native_id']
        root = entry['root_id']
        shutdown = dict(entry_id=entry_id, cancel_calls=[], holds=[], execution_queries=[])
        report['pending_shutdown'] = shutdown
        raw = facts['paper_shutdown_fill']
        observed = datetime.fromisoformat(raw['execution']['time'])
        validate_pristine_paper_execution_fact(actual_client=client,expected_client=client,
            core=core,plan=facts['paper_memory_plan'],dispatches=[entry],raw=raw,now=observed)
        execution = Execution()
        for name, value in raw['execution'].items():
            setattr(execution,name,Decimal(str(value)) if name in {'shares','cumQty'} else value)
        execution.orderId = entry_id
        fill_contract = scanner_contract_details(raw['contract']['symbol'],
            candidates[raw['contract']['symbol']]).contract

        def cancelled(*, callback_client_id=client_id):
            orders.clear()
            client.orderStatus(entry_id, 'Cancelled', 0, 1, 0., entry_id, 0, 0., callback_client_id, '', 0.)

        def entry_fill_status(avg_price):
            client.orderStatus(entry_id, 'Filled', 1, 0, avg_price,
                entry_id, 0, raw['execution']['price'], client_id, '', 0.)

        def deliver_fill(*, fill_status):
            orders.clear()
            positions[:] = [NS(symbol=raw['contract']['symbol'],position=1,
                con_id=raw['contract']['conId'],avgCost=raw['execution']['price'],account=account)]
            client.execDetails(-1,fill_contract,execution)
            if fill_status:
                entry_fill_status(raw['execution']['price'])

        def memory_cancel(order_id):
            if (order_id != entry_id or shutdown['cancel_calls']
                    or not native_namespace(database_snapshot())['orders'][root]['shutdown_cancel_sent']):
                raise ForbiddenExternalIO('UNOWNED_OR_REPEATED_SYNTHETIC_SHUTDOWN_CANCEL')
            shutdown['cancel_calls'].append(order_id)
            if case in {'fill_during_cancel', 'amended_stop_at_disconnect', 'stop_remaining_conflict',
                        'entry_fill_status_changed_at_disconnect'}:
                deliver_fill(fill_status=True)
            elif case == 'wrong_client_cancel':
                cancelled(callback_client_id=client_id + 1)
            elif case != 'missing_terminal':
                cancelled()
                if case == 'late_fill':
                    # Independent query evidence leads the still-in-flight
                    # unsolicited callback and broker position observation.
                    pending_shutdown_history.append((fill_contract,execution))

        client.cancelOrder = memory_cancel
        if case == 'stop_remaining_conflict':
            actual_inventory = core.execution_engine._pmh_complete_inventory
            shutdown['stop_remaining_callbacks'] = []

            def working_stop_status(remaining):
                working_stop, = orders
                assert working_stop.order.parentId == entry_id and working_stop.order.orderType == 'STP'
                shutdown['stop_remaining_callbacks'].append(remaining)
                client.orderStatus(working_stop.orderId, 'Submitted', 0, remaining, 0.,
                    working_stop.order.permId, entry_id, 0., client_id, '', 0.)

            def observe_stop_remaining():
                inventory = actual_inventory()
                retained = core.execution_engine._native_orders[root]
                if (len(inventory) == 1 and inventory[0].order_type == 'STP'
                        and retained.get('protection_confirmed') and not shutdown['stop_remaining_callbacks']):
                    working_stop_status(0)
                return inventory

            core.execution_engine._pmh_complete_inventory = observe_stop_remaining
        if case == 'amended_entry_before_cancel':
            actual_inventory = core.execution_engine._pmh_complete_inventory
            entry_amended = []
            def observe_entry_cancel_inventory():
                inventory = actual_inventory()
                if inventory and not entry_amended:
                    working_entry, = orders
                    amended = copy.deepcopy(working_entry.order)
                    amended.lmtPrice += 0.01
                    client.openOrder(working_entry.orderId, working_entry.contract, amended, working_entry.orderState)
                    entry_amended.append(True)
                return inventory
            core.execution_engine._pmh_complete_inventory = observe_entry_cancel_inventory
        if case == 'drain_hook_failure':
            actual_await = core._await_paper_release_shutdown
            shutdown['drain_hook_calls'] = 0
            def fail_first_drain_hook(proof):
                shutdown['drain_hook_calls'] += 1
                if shutdown['drain_hook_calls'] == 1:
                    raise RuntimeError('synthetic outer drain hook failure')
                return actual_await(proof)
            core._await_paper_release_shutdown = fail_first_drain_hook
        if case == 'inactive_before_cancel':
            client.orderStatus(entry_id, 'Inactive', 0, 1, 0., entry_id, 0, 0., client_id, '', 0.)
        entered_callback = threading.Event()
        resume_callback = threading.Event()
        callback_threads = []
        if case == 'callback_inflight_at_disconnect':
            ensure_registry = client._ensure_order_state_registry
            def pause_execution_publication():
                if threading.current_thread() in callback_threads:
                    entered_callback.set()
                    if not resume_callback.wait(timeout=5):
                        raise ForbiddenExternalIO('SYNTHETIC_CALLBACK_PUBLICATION_TIMEOUT')
                return ensure_registry()
            client._ensure_order_state_registry = pause_execution_publication
        if case == 'entry_fill_status_changed_at_disconnect':
            shutdown['entry_fill_status_updates'] = []
        if case in {'late_fill_at_disconnect', 'callback_inflight_at_disconnect', 'amended_stop_at_disconnect',
                    'entry_fill_status_changed_at_disconnect'}:
            actual_disconnect = client.disconnect
            late_delivered = []
            def observe_final_shutdown(**kwargs):
                if kwargs.get('final_authorization') is not None and not late_delivered:
                    if case == 'callback_inflight_at_disconnect':
                        worker = threading.Thread(target=lambda: deliver_fill(fill_status=False))
                        callback_threads.append(worker)
                        worker.start()
                        if not entered_callback.wait(timeout=5):
                            raise ForbiddenExternalIO('SYNTHETIC_CALLBACK_NEVER_ENTERED')
                    elif case == 'amended_stop_at_disconnect':
                        working_stop, = orders
                        amended = copy.deepcopy(working_stop.order)
                        amended.auxPrice += 0.01
                        client.openOrder(working_stop.orderId, working_stop.contract, amended, working_stop.orderState)
                    elif case == 'entry_fill_status_changed_at_disconnect':
                        entry_fill_status(raw['execution']['price'] + 0.01)
                        shutdown['entry_fill_status_updates'].append('contradictory')
                    else:
                        deliver_fill(fill_status=False)
                    late_delivered.append(True)
                return actual_disconnect(**kwargs)
            client.disconnect = observe_final_shutdown
        if case == 'stale_positions_at_disconnect':
            from datetime import timedelta
            from src.core import paper_release as release_owner

            actual_disconnect = client.disconnect
            release_clock = release_owner.datetime
            shutdown['position_receipt_expired'] = False

            def expire_position_receipt(**kwargs):
                if kwargs.get('final_authorization') is None or shutdown['position_receipt_expired']:
                    return actual_disconnect(**kwargs)
                expiry = release_clock.now(timezone.utc) + timedelta(
                    seconds=release_owner.get_ibkr_snapshot_max_age_seconds() + 1)
                shutdown['position_receipt_expired'] = True
                release_owner.datetime = NS(now=lambda _: expiry)
                try:
                    return actual_disconnect(**kwargs)
                finally:
                    release_owner.datetime = release_clock

            client.disconnect = expire_position_receipt
        os.environ['PR1090_EVIDENCE_DIR'] = str(Path(report_path).parent)
        def observe_shutdown_hold(seconds):
            handoff_path = Path(report_path).parent / 'pending-entry-handoff.json'
            if case == 'drain_hook_failure' and not handoff_path.is_file():
                shutdown['drain_hook_recovering'] = (
                    manager.existing_client is client and client.is_connected()
                    and not getattr(core,'_shutdown_finished',False) and not shutdown['cancel_calls'])
                return
            hold = json.loads(handoff_path.read_text(encoding='utf-8'))
            shutdown['holds'].append(dict(receipt=hold, connected=manager.existing_client is client
                and client.is_connected(), shutdown_finished=getattr(core,'_shutdown_finished',False),
                reserved=core.execution_engine.capital_authority.total_reserved_capital))
            if len(shutdown['holds']) > 3:
                raise ForbiddenExternalIO('SYNTHETIC_PENDING_SHUTDOWN_EXCEEDED_TAPE')
            if case == 'late_fill' and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_CANCELLATION_UNCONFIRMED':
                deliver_fill(fill_status=False)  # No corrective orderStatus is supplied.
            if case == 'missing_terminal' and len(shutdown['holds']) == 2:
                cancelled()
            if case == 'wrong_client_cancel' and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_CALLBACK_SCOPE_CONFLICT':
                cancelled()
            if case == 'stop_remaining_conflict' and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_PROTECTION_UNCONFIRMED':
                working_stop_status(1)
            if case == 'inactive_before_cancel' and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_CANCELLATION_STATUS_CONFLICT':
                if shutdown['cancel_calls']:
                    raise ForbiddenExternalIO('SYNTHETIC_CONTRADICTORY_ENTRY_CANCELLED')
                client.orderStatus(entry_id,'Submitted',0,1,0.,entry_id,0,0.,client_id,'',0.)
            if case == 'amended_entry_before_cancel' and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_LATE_ENTRY_ACTIVITY':
                if shutdown['cancel_calls']:
                    raise ForbiddenExternalIO('SYNTHETIC_AMENDED_ENTRY_CANCELLED')
            if (case == 'entry_fill_status_changed_at_disconnect'
                    and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_LATE_ENTRY_ACTIVITY'):
                entry_fill_status(raw['execution']['price'])
                shutdown['entry_fill_status_updates'].append('corrected')
            if case == 'callback_inflight_at_disconnect' and hold['gate'] == 'PAPER_RELEASE_SHUTDOWN_CALLBACK_IN_FLIGHT':
                resume_callback.set()
                callback_threads[0].join(timeout=5)
                if callback_threads[0].is_alive():
                    raise ForbiddenExternalIO('SYNTHETIC_CALLBACK_DID_NOT_FINISH')
        class ShutdownClock:
            def __getattr__(self, name):
                return observe_shutdown_hold if name == 'sleep' else getattr(real_elapsed_time, name)
        original_time = core_module.time
        core_module.time = ShutdownClock()
        try:
            core._request_stop(StopMode.GRACEFUL,'Supervisor stop requested','PR1090')
            core._shutdown(StopMode.GRACEFUL)
        finally:
            core_module.time = original_time
            resume_callback.set()
            for worker in callback_threads:
                worker.join(timeout=5)
        shutdown['evidence'] = plain(core.shutdown_evidence.payload())
        shutdown['after'] = engine_snapshot(core.execution_engine)
        shutdown['disconnected'] = manager.existing_client is None
    if (facts.get('observe_pristine_native_graceful_shutdown')
            or facts.get('observe_pristine_native_ack_graceful_shutdown')):
        record_phase('NATIVE_PAPER_GRACEFUL_SHUTDOWN')
        observe_pristine_native_graceful_shutdown(core,positions,orders)
    report['stage'] = 'COMPLETE'
except BaseException as exc:
    report['harness_exception'] = exception_record(exc)
finally:
    record_phase('CLEANUP', progress_only=True)
    sys.setprofile(globals().get('previous_profile'))
    threading.setprofile(globals().get('previous_thread_profile'))
    if core is not None and facts.get('observe_pristine_readonly_cycle'):
        try:
            if (core.run_mode.value != 'READ_ONLY' or core.trade_registry.snapshot()
                    or native_namespace(report.get('database_before', {})) is not None):
                raise RuntimeError('PRISTINE_ONLY_SHUTDOWN_PRECONDITION_FAILED')
            from src.core.stop_controller import StopMode
            core._shutdown(StopMode.GRACEFUL)
            report['cleanup']['core_shutdown_evidence'] = plain(core.shutdown_evidence.payload())
            report['cleanup']['core_shutdown_complete'] = all(row['completed']
                for row in core.shutdown_evidence.hooks)
        except BaseException as exc:
            report['cleanup']['core_shutdown_exception'] = exception_record(exc)
    elif core is not None and facts.get('observe_pristine_paper_cycle'):
        # Preserve the owned protected PAPER position. Core._shutdown would
        # invoke TradeExitEngine's synthetic force-close; never use that as a
        # fabricated broker terminal fact. Close only this process's resources.
        report['cleanup']['paper_before_resource_close'] = engine_snapshot(core.execution_engine)
        maintenance = getattr(core,'_news_maintenance',None)
        try:
            report['cleanup']['news_maintenance_closed'] = maintenance is None or maintenance.close()
            scanner_runner.reset_scanner_runtime_state(clear_persistent_provider=True,
                suppress_disconnect_errors=False)
            report['cleanup']['scanner_runtime_close_complete'] = True
            core.execution_engine.shutdown()
            report['cleanup']['execution_resource_close_complete'] = True
        except BaseException as exc:
            report['cleanup']['paper_resource_close_exception'] = exception_record(exc)
        report['cleanup']['paper_after_resource_close'] = engine_snapshot(core.execution_engine)
    # No synthetic flat/terminal outcome and no reservation/latch clearing.
    # Close only this interpreter's external connection and owned DB handle.
    try:
        if manager is not None:
            manager.disconnect(reason='offline_cold_core_fixture_cleanup')
        report['cleanup']['manager_disconnected'] = manager is None or manager.existing_client is None
    except BaseException as exc:
        report['cleanup']['manager_exception'] = exception_record(exc)
    finally:
        if client is not None:
            connected[0] = False
    if first_sdk_patcher is not None:
        try:
            if first_sdk_source is not None:
                first_sdk_source.close()
                report['cleanup']['first_sdk_source'] = dict(closed=first_sdk_source.closed,
                    retained_connection_closed=first_sdk_source.initial_connection.socket is None,
                    reader_alive=first_sdk_source.initial_reader.is_alive(),
                    worker_alive=first_sdk_source.initial_worker.is_alive())
        except BaseException as exc:
            report['cleanup']['first_sdk_exception'] = exception_record(exc)
        finally:
            first_sdk_patcher.undo()
    try:
        storage = getattr(core, 'storage_engine', None)
        if storage is not None:
            storage.shutdown()
        report['cleanup']['storage_closed'] = storage is not None
        report['cleanup']['partial_constructor_handles_close_on_process_exit'] = core is None
    except BaseException as exc:
        report['cleanup']['storage_exception'] = exception_record(exc)
    if native_scanner_loop is not None:
        try:
            native_scanner_loop.close()
            asyncio.set_event_loop(None)
            report['cleanup']['native_scanner_loop_closed'] = native_scanner_loop.is_closed()
        except BaseException as exc:
            report['cleanup']['native_scanner_loop_exception'] = exception_record(exc)
    report['cleanup']['live_threads'] = [thread.name for thread in threading.enumerate()
                                        if thread is not threading.current_thread() and thread.is_alive()]
    try:
        report['database_final'] = database_snapshot()
    except BaseException as exc:
        report['snapshot_exception'] = exception_record(exc)
    write_child_json(report_path, plain(report))
'''


def native_child_supervisor_summary(report):
    supervisor = report.get("supervisor", {})
    return {
        "returncode": supervisor.get("returncode"),
        "timed_out": supervisor.get("timed_out"),
        "reaped": supervisor.get("reaped"),
        "timeout_seconds": supervisor.get("timeout_seconds"),
        "last_checkpoint": supervisor.get("last_checkpoint"),
        "errors": [(error["stage"], error["type"]) for error in supervisor.get("errors", ())],
    }


def require_native_child_section(report, section):
    failures = {key: report[key].get("type") for key in (
        "constructor_exception", "harness_exception", "cycle_exception") if report.get(key)}
    payload = report.get(section)
    if failures or not report.get("constructor_complete") or not isinstance(payload, dict):
        summary = {
            "required_section": section,
            "constructor_complete": report.get("constructor_complete"),
            "stage": report.get("stage"),
            "failure_types": failures,
            "supervisor": native_child_supervisor_summary(report),
        }
        pytest.fail(repr(summary), pytrace=False)
    return payload


@pytest.mark.parametrize("timed_out,returncode", [(True, 1), (False, 3)])
def test_native_shutdown_missing_receipt_reports_only_bounded_supervisor_facts(timed_out, returncode):
    report = {
        "stage": "BOOTSTRAP",
        "stderr": "PRIVATE_CHILD_STDERR",
        "supervisor": {
            "timed_out": timed_out, "returncode": returncode, "reaped": True,
            "errors": [{"stage": "communicate", "type": "OSError", "message": "PRIVATE_CHILD_TEXT"}],
        },
    }
    with pytest.raises(pytest.fail.Exception) as failure:
        require_native_child_section(report, "pending_shutdown")
    message = str(failure.value)
    assert all(str(value) in message for value in (
        "pending_shutdown", "BOOTSTRAP", f"'timed_out': {timed_out}",
        f"'returncode': {returncode}", "communicate", "OSError"))
    assert "PRIVATE_CHILD" not in message
    report.update(constructor_complete=True, pending_shutdown={"entry_id": 1})
    assert require_native_child_section(report, "pending_shutdown") == {"entry_id": 1}


def run_native_core_cold_start(database_path, facts_path, evidence_dir, *,
                               fault='none', timeout=20):
    """Supervise a real offline Core boot; return evidence without asserting policy.

    Facts contain external positions, raw native inventory, callback frames and
    clock/account/client scope.  Every application authority and both execution
    constructors run unchanged.  The first actual SDK encoding attempt is
    recorded and stopped before transport; protocol failures remain visible.
    """
    import json
    import os
    import subprocess

    database_path = Path(database_path).resolve()
    facts_path = Path(facts_path).resolve()
    evidence_dir = Path(evidence_dir).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    sandbox = evidence_dir / 'child-workspace'
    sandbox.mkdir(exist_ok=True)
    prep = sandbox / 'data' / 'prep' / 'premarket_prep.json'
    prep.parent.mkdir(parents=True, exist_ok=True)
    # A truthful empty prep artifact avoids immediate background acquisition;
    # the real startup method hydrates it and schedules the normal future tick.
    prep.write_text(json.dumps({'symbols': [], 'source': 'OFFLINE_EMPTY_FIXTURE'}), encoding='utf-8')
    report_path = evidence_dir / 'child-report.json'
    report_path.unlink(missing_ok=True)
    progress_path = evidence_dir / 'child-progress.json'
    progress_path.unlink(missing_ok=True)
    repository_root = Path(__file__).resolve().parents[1]
    offline_root = repository_root / 'tests' / 'offline'
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(offline_root), str(repository_root))),
        COLD_CORE_EXPECTED_OFFLINE_GUARD=str((offline_root / 'sitecustomize.py').resolve()),
        EXECUTION_ENV='TEST', PERSISTENCE_SQLITE_PATH=str(database_path),
        IBKR_ORDER_ID_STATE_PATH=str(sandbox / 'order-state.json'),
        IBKR_GUARD_PERSIST_PATH=str(sandbox / 'submission-guard.json'),
        NEWS_CACHE_FILE=str(sandbox / 'news.json'),
        SCANNER_FLOAT_CACHE_FILE=str(sandbox / 'float.json'),
        DECISION_TRACE_PATH=str(sandbox / 'decision-trace.jsonl'),
        FORCE_CLEAN_START='false', FLATTEN_ON_STARTUP='false',
        LEARNING_ENABLED='false', MANUAL_FOCUS_ENABLED='false',
        # Redirected Windows stdio otherwise uses the locale code page: real
        # pipeline logging can abort a cycle before any native entry exists.
        PYTHONIOENCODING='utf-8')
    # Keep the unchanged child body out of Windows' bounded command line.
    # Retain the exact launched source alongside its existing private evidence.
    child_source = evidence_dir / 'native-core-child.py'
    child_source.write_text(_NATIVE_CORE_COLD_START_CHILD, encoding='utf-8')
    launch_options = {}
    if os.name == 'nt' and sys.prefix != sys.base_prefix:
        # The Windows venv executable starts the actual interpreter as a child.
        # Use the same venv metadata with the interpreter as the process we own.
        env['__PYVENV_LAUNCHER__'] = sys.executable
        launch_options['executable'] = sys._base_executable
    process = subprocess.Popen([sys.executable, str(child_source),
        str(database_path), str(facts_path), str(report_path), str(fault)],
        cwd=sandbox, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding='utf-8', **launch_options)
    timed_out = False
    supervisor_errors = []
    stdout = stderr = ''
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        except Exception as exc:
            supervisor_errors.append({'stage': 'communicate', 'type': type(exc).__name__,
                                      'message': str(exc)})
    finally:
        if process.poll() is None:
            process.kill()
        try:
            if timed_out or supervisor_errors:
                try:
                    stdout, stderr = process.communicate(timeout=5)
                except Exception as exc:
                    supervisor_errors.append({'stage': 'drain_after_kill',
                        'type': type(exc).__name__, 'message': str(exc)})
            process.wait(timeout=5)
        finally:
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
    report = json.loads(report_path.read_text(encoding='utf-8')) if report_path.exists() else {}
    checkpoint = None
    try:
        progress = json.loads(progress_path.read_text(encoding='utf-8'))
        if (isinstance(progress, dict) and progress.get('pid') == process.pid
                and progress.get('parent_pid') == os.getpid()):
            checkpoint = progress.get('stage')
    except (OSError, ValueError):
        pass
    report['evidence_dir'] = str(evidence_dir)
    report['supervisor'] = {'pid': process.pid, 'returncode': process.returncode,
        'timed_out': timed_out, 'reaped': process.poll() is not None,
        'timeout_seconds': timeout, 'last_checkpoint': checkpoint,
        'distinct_process': process.pid != os.getpid(),
        'child_pid_matched': report.get('pid') == process.pid,
        'child_parent_matched': report.get('parent_pid') == os.getpid(),
        'pipes_closed': all(pipe is None or pipe.closed for pipe in (process.stdout, process.stderr)),
        'errors': supervisor_errors}
    report['stdout'] = stdout
    report['stderr'] = stderr
    (evidence_dir / 'stdout.txt').write_text(stdout, encoding='utf-8')
    (evidence_dir / 'stderr.txt').write_text(stderr, encoding='utf-8')
    (evidence_dir / 'supervised-report.json').write_text(
        json.dumps(report, sort_keys=True, default=str), encoding='utf-8')
    return report



def test_native_core_child_absolute_offline_guard_blocks_fake_backends(monkeypatch, tmp_path):
    """Exercise captured child env using fake backends; never call networking."""
    import json, os, subprocess, sys
    import pytest
    captured = {}
    captured_argv = []
    captured_stdio = {}
    # Reproduce Windows redirected-stdio encoding even on a UTF-8 host.
    monkeypatch.setenv('PYTHONIOENCODING', 'cp1252')
    class CapturedEnvironment(BaseException):
        pass
    def capture_process(argv, **kwargs):
        captured_argv.extend(argv)
        captured.update(kwargs['env'])
        captured_stdio['encoding'] = kwargs.get('encoding')
        captured_stdio['executable'] = kwargs.get('executable')
        raise CapturedEnvironment()
    facts = tmp_path / 'guard-facts.json'
    facts.write_text('{}')
    with monkeypatch.context() as context:
        context.setattr(subprocess, 'Popen', capture_process)
        with pytest.raises(CapturedEnvironment):
            run_native_core_cold_start(tmp_path / 'never-opened.sqlite3', facts, tmp_path / 'capture-env')
    # Windows CreateProcess rejects the grown child body when passed via -c.
    # The same supervised source must live in the existing evidence directory.
    assert captured_argv[1] != '-c', 'Child source must not occupy the Windows command line'
    child_source = tmp_path / 'capture-env' / 'native-core-child.py'
    assert captured_argv == [sys.executable, str(child_source.resolve()),
        str((tmp_path / 'never-opened.sqlite3').resolve()), str(facts.resolve()),
        str((tmp_path / 'capture-env' / 'child-report.json').resolve()), 'none']
    assert child_source.read_text(encoding='utf-8') == _NATIVE_CORE_COLD_START_CHILD
    assert len(subprocess.list2cmdline(captured_argv)) < 32767
    if os.name == 'nt' and sys.prefix != sys.base_prefix:
        assert captured_stdio['executable'] == sys._base_executable
        assert captured['__PYVENV_LAUNCHER__'] == sys.executable
    else:
        assert captured_stdio['executable'] is None
    backends = tmp_path / 'fake-backends'
    backends.mkdir()
    (backends / 'socket.py').write_text("""import sys
calls=[]
class socket:
    def connect(self, address):
        sys.audit('socket.connect', self, address)
        calls.append('connect')
    def connect_ex(self, address):
        sys.audit('socket.connect_ex', self, address)
        calls.append('connect_ex')
    def sendto(self, data, address):
        sys.audit('socket.sendto', self, data, address)
        calls.append('sendto')
def getaddrinfo(*args):
    sys.audit('socket.getaddrinfo', *args)
    calls.append('getaddrinfo')
def create_connection(address):
    socket().connect(address)
""")
    (backends / 'curl_cffi.py').write_text("""calls=[]
class Curl:
    def perform(self):
        calls.append('native_curl')
class AsyncCurl:
    def add_handle(self, handle):
        calls.append('async_curl')
""")
    script = """import json, socket, sys
from curl_cffi import Curl, AsyncCurl
calls={'dns':lambda:socket.getaddrinfo('fixture.invalid',1),
       'connect':lambda:socket.socket().connect(('fixture.invalid',1)),
       'connect_ex':lambda:socket.socket().connect_ex(('fixture.invalid',1)),
       'create_connection':lambda:socket.create_connection(('fixture.invalid',1)),
       'udp':lambda:socket.socket().sendto(b'x',('fixture.invalid',1)),
       'curl':lambda:Curl.perform(None),
       'async_curl':lambda:AsyncCurl.add_handle(None,None)}
denied=[]
for name,call in calls.items():
    try:call()
    except OSError:denied.append(name)
import curl_cffi
print(json.dumps({'denied':denied,'socket_backend_calls':socket.calls,
 'curl_backend_calls':curl_cffi.calls,
 'guard_file':getattr(sys.modules.get('sitecustomize'),'__file__',None),
 'unicode_log':'native \u2192 pipeline \u2014'},ensure_ascii=False))
sys.stderr.write('stderr \u2192 \u2014 \u00e9')
"""
    env = dict(captured)
    env['PYTHONPATH'] = str(backends) + os.pathsep + env['PYTHONPATH']
    child = subprocess.run([sys.executable, '-c', script], cwd=backends, env=env,
        text=True, encoding=captured_stdio['encoding'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    assert child.returncode == 0, child.stderr
    result = json.loads(child.stdout)
    assert result['unicode_log'] == 'native \u2192 pipeline \u2014'
    assert child.stderr == 'stderr \u2192 \u2014 \u00e9'
    assert captured['PYTHONIOENCODING'] == captured_stdio['encoding'] == 'utf-8'
    (tmp_path / 'offline-backend-proof.json').write_text(json.dumps(result, indent=2))
    assert result['socket_backend_calls'] == [] and result['curl_backend_calls'] == [], result
    assert set(result['denied']) == {'dns','connect','connect_ex','create_connection','udp','curl','async_curl'}, result
    root = Path(__file__).resolve().parents[1]
    assert Path(result['guard_file']).resolve() == root / 'tests' / 'offline' / 'sitecustomize.py'
    assert captured['PYTHONPATH'].split(os.pathsep)[0] == str(root / 'tests' / 'offline')


@pytest.mark.parametrize("timed_out,returncode", [(True, 1), (False, 3)])
def test_official_tape_failure_reports_child_supervisor(monkeypatch, tmp_path, timed_out, returncode):
    from test_official_sdk_paper_lifecycle import _run_modern_tape

    # The supervisor always returns these fields, even if the killed child
    # only managed to write its initial BOOTSTRAP packet.
    def interrupted(*args):
        return {
            "constructor_complete": False,
            "stage": "BOOTSTRAP",
            "supervisor": {
                "timed_out": timed_out, "returncode": returncode, "reaped": True,
                "errors": [{"stage": "communicate", "type": "OSError", "message": "PRIVATE_CHILD_TEXT"}],
            },
            "stderr": "PRIVATE_CHILD_STDERR",
        }

    monkeypatch.setattr(sys.modules[__name__], "run_native_core_cold_start", interrupted)
    template = tmp_path / "source.sqlite3"
    template.touch()
    with pytest.raises(pytest.fail.Exception) as failure:
        _run_modern_tape(monkeypatch, tmp_path, template, {})
    message = str(failure.value)
    assert f"'timed_out': {timed_out}" in message
    assert f"'returncode': {returncode}" in message
    assert "'reaped': True" in message
    assert "communicate" in message and "OSError" in message
    assert "PRIVATE_CHILD" not in message
