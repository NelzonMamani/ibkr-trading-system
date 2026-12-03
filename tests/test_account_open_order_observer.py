from dataclasses import FrozenInstanceError
from decimal import Decimal
from types import SimpleNamespace

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract
from ibapi.order import Order
from ibapi.order_state import OrderState

from src.adapters.brokers.ibkr.open_order_observer import AccountOpenOrderObserver


@pytest.fixture
def observer():
    client = AccountOpenOrderObserver("127.0.0.1", 7496, 71, 1)
    client.connState = EClient.CONNECTED
    client.conn = SimpleNamespace(isConnected=lambda: True)
    client.clientId = client.client_id
    client._thread = SimpleNamespace(is_alive=lambda: True)
    client._position_transport_available = True
    client.managedAccounts("U100")
    return client


def order_row(*, account="U100", client_id=71, order_id=8, perm_id=1008,
              con_id=101, quantity=Decimal("1")):
    contract = Contract()
    contract.conId, contract.symbol = con_id, "EXAMPLE"
    order = Order()
    order.account, order.clientId = account, client_id
    order.parentId, order.permId, order.orderRef = 7, perm_id, "PROTECT|example"
    order.action, order.orderType = "SELL", "STP"
    order.totalQuantity, order.auxPrice = quantity, 10.25
    state = OrderState()
    state.status = "PreSubmitted"
    return order_id, contract, order, state


@pytest.mark.parametrize("wire_format", ["text", "protobuf"])
def test_nonbinding_native_query_preserves_client_and_permanent_identity(observer, monkeypatch, wire_format):
    from ibapi.client import OUT

    if wire_format == "protobuf" and not hasattr(EClient, "reqAllOpenOrdersProtoBuf"):
        pytest.skip("This SDK has only native text encoding")
    messages = []
    observer.register_execution_callback(lambda row: pytest.fail("Observer published an execution callback"))

    def reply(code, payload=None):
        if payload is None:
            code, payload = code.split("\0", 1)
            code = int(code)
        messages.append((code, payload))
        observer.openOrder(*order_row(client_id=71, perm_id=1008))
        observer.openOrder(*order_row(client_id=9, perm_id=2008))
        observer.openOrder(*order_row(client_id=0, order_id=0, perm_id=3000))
        observer.openOrder(*order_row(client_id=0, order_id=-19, perm_id=3019))
        observer.orderStatus(8, "PreSubmitted", 0, 1, 0, 1008, 7, 0, 71, "")
        observer.openOrderEnd()

    if hasattr(observer, "useProtoBuf"):
        monkeypatch.setattr(observer, "useProtoBuf", lambda _: wire_format == "protobuf")
    if wire_format == "protobuf":
        from ibapi.client import PROTOBUF_MSG_ID

        expected = OUT.REQ_ALL_OPEN_ORDERS + PROTOBUF_MSG_ID
        monkeypatch.setattr(observer, "sendMsgProtoBuf", reply)
    else:
        expected = OUT.REQ_ALL_OPEN_ORDERS
        monkeypatch.setattr(observer, "sendMsg", reply)

    result = observer.account_open_order_snapshot(expected_account="U100")

    assert [code for code, _ in messages] == [expected]
    assert result.status == "COMPLETE" and result.completed_at is not None
    assert result.account == "U100" and result.scope_identity == observer.account_capital_scope("U100")
    assert [(row.client_id, row.order_id, row.perm_id) for row in result.rows] == [
        (71, 8, 1008), (9, 8, 2008), (0, 0, 3000), (0, -19, 3019)]
    assert result.rows[0].con_id == 101 and result.rows[0].parent_id == 7
    assert result.rows[0].total_quantity == Decimal("1")
    assert result.rows[0].stop_price == Decimal("10.25")
    assert result.rows[0].filled_quantity is None
    assert result.rows[0].remaining_quantity is None
    assert observer.cached_open_order_rows() == ()
    with pytest.raises(FrozenInstanceError):
        result.rows[0].order_id = 99
    assert observer.account_open_order_snapshot(expected_account="U100").status == "ALREADY_ATTEMPTED"
    assert len(messages) == 1


@pytest.mark.parametrize(("condition", "expected_status"), [
    ("empty", "COMPLETE"),
    ("foreign", "AMBIGUOUS_ORDER"),
    ("duplicate", "AMBIGUOUS_ORDER"),
    ("perm_collision", "AMBIGUOUS_ORDER"),
    ("invalid", "AMBIGUOUS_ORDER"),
    ("scope_changed", "SCOPE_CHANGED"),
    ("extra_end", "AMBIGUOUS_ORDER"),
    ("timeout", "TIMEOUT"),
    ("error", "ERROR"),
])
def test_observation_never_exports_partial_or_ambiguous_rows(observer, monkeypatch, condition, expected_status):
    def request(client):
        if condition != "empty":
            client.openOrder(*order_row())
        if condition == "foreign":
            client.openOrder(*order_row(account="U200"))
        if condition == "duplicate":
            client.openOrder(*order_row())
        if condition == "perm_collision":
            client.openOrder(*order_row(client_id=9))
        if condition == "invalid":
            client.openOrder(*order_row(con_id=0))
        if condition == "scope_changed":
            client.managedAccounts("U200")
            client.managedAccounts("U100")
        if condition == "error":
            client.error(-1, 321, "Rejected")
        if condition != "timeout":
            client.openOrderEnd()
        if condition == "extra_end":
            client.openOrderEnd()

    monkeypatch.setattr(EClient, "reqAllOpenOrders", request)
    result = observer.account_open_order_snapshot(expected_account="U100", timeout_seconds=0.005 if condition == "timeout" else 1)

    assert result.status == expected_status
    assert result.rows == ()
    assert (result.completed_at is not None) == (condition == "empty")
    observer.openOrderEnd()
    assert observer.account_open_order_snapshot(expected_account="U100").status == "ALREADY_ATTEMPTED"


@pytest.mark.parametrize("unavailable", ["account", "unsolicited_end", "observer_binding", "network_thread"])
def test_requires_fresh_dedicated_account_scope_before_sending(observer, monkeypatch, unavailable):
    if unavailable == "account":
        observer.managedAccounts("U100,U200")
    if unavailable == "unsolicited_end":
        observer.openOrderEnd()
    if unavailable == "observer_binding":
        observer.clientId = 72
    if unavailable == "network_thread":
        observer._thread = None
    monkeypatch.setattr(EClient, "reqAllOpenOrders", lambda *_: pytest.fail("Unexpected request"))

    assert observer.account_open_order_snapshot(expected_account="U100").status == "SCOPE_UNAVAILABLE"


def test_observer_cannot_bind_orders_or_turn_into_an_execution_client(observer):
    with pytest.raises(ValueError, match="nonzero"):
        AccountOpenOrderObserver("127.0.0.1", 7496, 0, 1)
    for direct_call in (
        observer.reqOpenOrders, observer.reqAllOpenOrders, lambda: observer.reqAutoOpenOrders(True),
        lambda: observer.reqOpenOrdersProtoBuf(None), lambda: observer.reqAutoOpenOrdersProtoBuf(None),
        lambda: observer.reqAllOpenOrdersProtoBuf(None),
    ):
        with pytest.raises(RuntimeError, match="OPEN_ORDER_OBSERVER_"):
            direct_call()
    with pytest.raises(RuntimeError, match="READ_ONLY_REQUIRED"):
        observer.readonly_enabled = False
    observer.client_id = 0
    with pytest.raises(RuntimeError, match="NONZERO_CLIENT_REQUIRED"):
        observer.connect()


@pytest.mark.parametrize("case", [
    "present", "zero-filled", "duplicate", "missing-filled", "missing-remaining",
    "wrong-client", "wrong-parent", "wrong-perm", "other-status", "wrong-total",
    "conflicting-duplicate", "conflicting-scalar", "decimal-excess", "raw-only", "late",
    "unidentified-conflict", "unidentified-duplicate", "unidentified-only", "different-owner",
])
def test_native_status_requires_same_read_and_explicit_wire_quantities(observer, monkeypatch, case):
    from ibapi.decoder import Decoder

    proto = pytest.importorskip("ibapi.protobuf.OrderStatus_pb2")
    decoder = Decoder(observer, 200)
    facts = dict(orderId=8, clientId=71, parentId=7, permId=1008,
                 status="PreSubmitted", filled="0.25", remaining="0.75")
    if case in ("zero-filled", "unidentified-conflict", "different-owner"):
        facts.update(filled="0", remaining="1")
    if case == "missing-filled":
        del facts["filled"]
    if case == "missing-remaining":
        del facts["remaining"]
    if case == "wrong-client":
        facts["clientId"] = 9
    if case == "wrong-parent":
        facts["parentId"] = 6
    if case == "wrong-perm":
        facts["permId"] = 2008
    if case == "unidentified-only":
        del facts["permId"]
    if case == "other-status":
        facts["status"] = "Submitted"
    if case == "wrong-total":
        facts["remaining"] = "0.5"
    if case == "decimal-excess":
        facts.update(filled="1e-40", remaining="1")

    def reply(client):
        # Use the installed SDK decoder, including its actual copied scalar
        # callback and the SDK's default substitution on missing fields.
        client.openOrder(*order_row())
        if case == "late":
            client.openOrderEnd()
        decode = decoder.processOrderStatusMsgProtoBuf
        message = proto.OrderStatus(**facts)
        if case == "raw-only":
            client.orderStatusProtoBuf(message)
        else:
            decode(message.SerializeToString())
        if case == "duplicate":
            decode(proto.OrderStatus(**facts).SerializeToString())
        if case == "conflicting-duplicate":
            decode(proto.OrderStatus(**{**facts, "filled": "0.5", "remaining": "0.5"}).SerializeToString())
            decode(proto.OrderStatus(**facts).SerializeToString())
        if case == "conflicting-scalar":
            client.orderStatus(8, "PreSubmitted", 0, 1, 0, 1008, 7, 0, 71, "")
        if case in ("unidentified-conflict", "unidentified-duplicate"):
            unidentified = {key: value for key, value in facts.items() if key != "permId"}
            if case == "unidentified-conflict":
                unidentified.update(status="Filled", filled="1", remaining="0")
            decode(proto.OrderStatus(**unidentified).SerializeToString())
            # Repeating the original attested value must not erase a dispute.
            decode(proto.OrderStatus(**facts).SerializeToString())
        if case == "different-owner":
            decode(proto.OrderStatus(**{**facts, "permId": 2008}).SerializeToString())
        if case != "late":
            client.openOrderEnd()

    monkeypatch.setattr(EClient, "reqAllOpenOrders", reply)
    snapshot = observer.account_open_order_snapshot(expected_account="U100")

    assert snapshot.status == "COMPLETE"
    row, = snapshot.rows
    assert row.total_quantity == Decimal("1")
    expected = {"present": ("0.25", "0.75"), "duplicate": ("0.25", "0.75"),
                "unidentified-duplicate": ("0.25", "0.75"), "zero-filled": ("0", "1")}.get(case)
    pair = (row.filled_quantity, row.remaining_quantity)
    assert pair == ((None, None) if expected is None else tuple(map(Decimal, expected)))
