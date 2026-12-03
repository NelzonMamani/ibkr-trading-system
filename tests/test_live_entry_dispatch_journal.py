from datetime import datetime, timezone
from importlib.metadata import version
from types import SimpleNamespace

from ibapi.common import UNSET_INTEGER
from ibapi.contract import Contract
from ibapi.order import Order
import pytest

from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.brokers.base_broker import BrokerOrderRequest
from src.config.config_resolver import set_config_overrides
from src.config.runtime_config import RunMode
from src.core.active_trade_registry import ActiveTradeRegistry
from src.execution.execution_engine import ExecutionEngine
from src.execution.execution_providers import IbkrExecutionProvider
from src.storage.storage_engine import StorageEngine


@pytest.fixture
def live_entry(isolated_runtime_schema, tmp_path, monkeypatch):
    def unexpected_transport(*args, **kwargs):
        pytest.fail("Live dispatch journal opened or wrote to a broker connection")

    monkeypatch.setattr(IbkrClient, "connect", unexpected_transport)
    monkeypatch.setattr(IbkrClient, "placeOrder", unexpected_transport)
    monkeypatch.setenv("IBKR_ORDER_ID_STATE_PATH", str(tmp_path / "order-id.json"))
    set_config_overrides({
        "RUN_MODE": "LIVE", "RUN_MODE_EFFECTIVE": "LIVE", "EXECUTION_ENABLED": True,
        "PERSISTENCE_BACKEND": "sqlite", "PERSISTENCE_ENABLED": True,
        "PERSISTENCE_SQLITE_PATH": str(isolated_runtime_schema),
    })
    storage = StorageEngine()
    try:
        client = IbkrClient("127.0.0.1", 7496, 71, 1, "LIVE", True)
        monkeypatch.setattr(client, "isConnected", lambda: True)
        client.managedAccounts("U10001")
        client._position_transport_available = True
        manager = SimpleNamespace(existing_client=client)
        broker = SimpleNamespace(connection_manager=manager, positions=lambda: [], open_orders=lambda: [])

        registry = ActiveTradeRegistry()
        provider = IbkrExecutionProvider(broker, registry, run_mode=RunMode.LIVE)
        engine = ExecutionEngine(provider=provider, trade_registry=registry, storage_engine=storage)
        engine.bind_native_order_scope(account="U10001", client=client, as_of=datetime.now(timezone.utc),
                                       scope_identity=client.account_capital_scope("U10001"))
        request = BrokerOrderRequest("decision-entry", "ABC", "LONG", 1, order_type="LMT",
            strategy_name="RossMomentumStrategyV1", setup_family_id="ABCD", limit_price=10.5,
            stop_loss_price=10.2)
        engine._prospective_decisions_by_order_id[request.client_order_id] = "decision"
        contract, order = Contract(), Order()
        contract.symbol, contract.conId = "ABC", 1234
        contract.secType, contract.currency, contract.exchange = "STK", "USD", "SMART"
        order.account, order.orderRef, order.action = "U10001", request.client_order_id, "BUY"
        order.orderType, order.totalQuantity, order.lmtPrice = "LMT", 1, 10.5
        order.tif, order.outsideRth, order.transmit = "DAY", False, True
        yield engine, storage, (request, client, 91, contract, order)
    finally:
        storage.shutdown()
        set_config_overrides(None)


def test_live_pre_dispatch_record_survives_single_inert_send_without_ack(live_entry):
    engine, storage, invocation = live_entry
    request, client, *_ = invocation
    prepared = engine._native_entry_dispatch_fingerprint(*invocation)
    sent = []
    with client._lock:
        record = engine._commit_native_entry_dispatch(*invocation, prepared)
        durable = storage.fetch_management_state("execution.native_orders.v1:LIVE")
        assert durable["orders"][request.client_order_id] == record
        sent.append(record["allocated_native_order_id"])

    assert sent == ["91"]
    assert record["status"] == "DISPATCH_UNCERTAIN" and record["broker_order_id"] is None
    assert record["account"] == "U10001" and record["security_id"] == 1234
    assert record["native_account_scope_generation"] == client.account_capital_scope("U10001")[2]
    assert record["native_dispatch_fingerprint"] == prepared
    assert record["filled"] == 0 and not engine.position_records and not engine.trade_registry.snapshot()
    assert storage.fetch_management_state("execution.native_orders.v1:LIVE") == durable


@pytest.mark.parametrize("field, reason", [
    ("order_id", "NATIVE_ENTRY_DISPATCH_SCOPE_UNVERIFIED"),
    ("client_id", "NATIVE_ENTRY_DISPATCH_SCOPE_UNVERIFIED"),
    ("contract_id", "NATIVE_ENTRY_DISPATCH_DESCRIPTOR_UNVERIFIED"),
])
def test_live_pre_dispatch_rejects_sdk_unset_identity(live_entry, monkeypatch, field, reason):
    engine, storage, (request, client, order_id, contract, order) = live_entry

    def prepare(value):
        selected_order_id = order_id
        if field == "order_id":
            selected_order_id = value
        elif field == "contract_id":
            contract.conId = value
        else:
            monkeypatch.setattr(client, "client_id", value)
            engine.bind_native_order_scope(account=order.account, client=client,
                as_of=datetime.now(timezone.utc), scope_identity=client.account_capital_scope(order.account))
        return engine._native_entry_dispatch_fingerprint(request, client, selected_order_id, contract, order)

    assert prepare(UNSET_INTEGER - 1)
    with pytest.raises(RuntimeError, match=reason):
        prepare(UNSET_INTEGER)
    assert storage.fetch_management_state("execution.native_orders.v1:LIVE") is None


@pytest.mark.parametrize("fault", ["scope", "descriptor", "storage", "competing-writer", "post-commit"])
def test_live_pre_dispatch_conflict_prevents_inert_send(live_entry, monkeypatch, fault):
    engine, storage, invocation = live_entry
    request, client, _, _, order = invocation
    prepared = engine._native_entry_dispatch_fingerprint(*invocation)
    foreign = {"version": 1, "mode": "LIVE", "orders": {"another-entry": {"status": "DISPATCH_UNCERTAIN"}}}
    if fault == "scope":
        client._position_connection_epoch += 1
    elif fault == "descriptor":
        order.lmtPrice += 0.01
    elif fault == "competing-writer":
        storage.store_execution_order_state("execution.native_orders.v1:LIVE", foreign, expected=None)
    else:
        save = storage.store_execution_order_state

        def interrupted(*args, **kwargs):
            if fault == "storage":
                raise RuntimeError("synthetic storage failure")
            save(*args, **kwargs)
            order.hidden = True

        monkeypatch.setattr(storage, "store_execution_order_state", interrupted)

    sent = []
    with client._lock, pytest.raises(RuntimeError):
        engine._commit_native_entry_dispatch(*invocation, prepared)
        sent.append("unexpected")
    assert sent == [] and not engine.position_records and not engine.trade_registry.snapshot()
    durable = storage.fetch_management_state("execution.native_orders.v1:LIVE")
    if fault == "post-commit":
        record = durable["orders"][request.client_order_id]
        assert engine._native_quarantined and record["quarantine"]
        assert record["allocated_native_order_id"] == "91" and record["broker_order_id"] is None
    elif fault == "competing-writer":
        assert engine._native_quarantined and durable == foreign
    else:
        assert durable is None


@pytest.mark.skipif(version("ibapi") != "10.50.2", reason="official SDK write denial")
def test_live_sdk_denies_before_preparation_journal_or_native_send(live_entry):
    _, storage, (_, client, _, contract, order) = live_entry
    client.readonly_enabled = False

    def callback(*args, **kwargs):
        pytest.fail("SDK's Live denial was bypassed before native admission")

    with pytest.raises(RuntimeError, match="IBKR_OFFICIAL_SDK_PAPER_SCOPE_UNVERIFIED"):
        client.submit_order(contract, order, before_submit=callback, final_entry_admission=callback)
    assert storage.fetch_management_state("execution.native_orders.v1:LIVE") is None
