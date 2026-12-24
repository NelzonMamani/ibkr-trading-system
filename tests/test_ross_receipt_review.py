"""A synthetic broker evidence chain with no connection, order or position."""
from types import SimpleNamespace as NS

import pytest

from src.core.ross_paper_journal import supervised_recording
from tools.ross.paper_experiments import review


def simulate(folder, fault=None):
    account = "DUK_PRIVATE"
    contract = NS(conId=41)
    decision = dict(cycle="one", symbol="AAA", decision_id="D")
    with supervised_recording(folder) as j:
        j.record("SELECTION", cycle="one", evaluated=["AAA"], contracts={"AAA":41},
                 streams={}, setups=["AAA"])
        j.record("SIGNAL", cycle="one", symbol="AAA", setup_family_id="ABCD",
                 trigger_ready=True, stop_loss_price=9.95)
        j.record("RISK_REJECTED" if fault=="risk" else "RISK_APPROVED", **decision)
        j.record("ENTRY_REVIEW", symbol="AAA", con_id=41, family="ABCD", quantity=1, stop=9.95, limit=10)
        j.record("ORDER_SUBMITTED", **decision, broker_order_id="99" if fault=="root" else "12")

        def fee(identity, amount):
            j.observe(dict(event_type="commissionReport", execId=identity, commission=amount,
                           commissionReport=NS(currency="USD")), account, 41)

        def fill(side, oid, price, client=71):
            j.observe(dict(event_type="execDetails", contract=contract,
                           execution=NS(acctNumber=account, clientId=client, orderId=oid, execId=side,
                                        shares=1, price=price, side=side)), account, 41)

        fee("unrelated-private-exec", 8)
        fee("BOT", .01)
        if fault=="fee_conflict":
            fee("BOT", .02)
        fill("BOT", 12, 10)
        fill("BOT", 12, 9.99 if fault=="duplicate" else 10)
        if fault!="no_stop":
            j.observe(dict(event_type="openOrder", contract=contract, orderId=13,
                           order=NS(account=account, clientId=71, action="SELL", orderType="STP",
                                    totalQuantity=1, lmtPrice=0, auxPrice=9.95),
                           orderState=NS(status="Submitted")), account, 41)
        if fault not in ("open", "no_sale"):
            fill("SLD", 13, 10.10, 72 if fault=="other_client" else 71)
            if fault!="no_fee":
                fee("SLD", .01)
        engine = NS(_native_orders={"entry":dict(symbol="AAA", security_id=41, broker_order_id="12",
                    native_client_id=71, request=dict(setup_family_id="ABCD")),
                    "child":dict(protection_parent_order_id="entry", broker_order_id=13)})
        if fault!="unresolved":
            gate = "FILL_PROTECTED" if fault in ("open","conflict") else "FILL_CLOSED"
            j.record_resolution("PAPER_RELEASE_SHUTDOWN_"+gate, engine)
    raw = j.path.read_text()
    assert account not in raw and "unrelated-private-exec" not in raw
    return review(j.path)


def test_receipts_separate_from_sim(tmp_path):
    report = simulate(tmp_path)
    assert report["focus_counts"] == dict(evaluated=1, contract_bound=1, stream_bound=0, setup_detected=1)
    assert report["states"] == {"NO_FOCUS_STREAM":1}
    r = report["receipt_review"]
    assert r["state"] == "CLOSED_RECEIPTS" and r["terminal_inventory"] == "FLAT"
    assert float(r["gross_r"]) == 2 and float(r["net_r"]) == 1.6
    assert not r["paper_ready"] and not r["execution_allowed"]


@pytest.mark.parametrize("fault,state", [
    ("open","OPEN_PROTECTED"), ("no_sale","MISSING_SELL_RECEIPT"), ("duplicate","FILL_CONFLICT"),
    ("no_fee","MISSING_FEES"), ("fee_conflict","FEE_UNVERIFIED"), ("no_stop","MISSING_STOP_ACK"),
    ("other_client","MISSING_SELL_RECEIPT"), ("risk","UNBOUND_DECISION"), ("root","INCOMPLETE_RECEIPTS"),
    ("conflict","INVENTORY_CONFLICT"), ("unresolved","MISSING_RESOLUTION")])
def test_no_false_completion(tmp_path, fault, state):
    assert simulate(tmp_path, fault)["receipt_review"]["state"] == state


def test_bound_shadow_comparison_does_not_change_execution_pnl(tmp_path):
    import json
    from tools.ross.paper_receipts import reconcile

    simulate(tmp_path)
    journal, = tmp_path.glob("*.jsonl")
    records = [json.loads(line) for line in journal.read_text().splitlines()]
    events = [(r["event"], r["data"]) for r in records if r["event"] != "END"]
    row = dict(signal=next(d for k,d in events if k=="SIGNAL"),
               selection=next(d for k,d in events if k=="SELECTION"),
               con_id=41, state="MATCHED", shared_entry=False,
               policies={"FIXED_2R":dict(ask_cents=999, bid_cents=1007)})
    report = reconcile(events,[row])
    assert report["state"] == "CLOSED_RECEIPTS"
    assert float(report["paper_buy_minus_shadow_ask_cents"]) == 1
    assert float(report["paper_sell_minus_shadow_bid_cents"]) == 3
    assert float(report["net_r"]) == 1.6
    for altered in (dict(row, state="GAPPED"), dict(row, shared_entry=True)):
        assert "paper_buy_minus_shadow_ask_cents" not in reconcile(events,[altered])


@pytest.mark.parametrize("fault,move,expected", [
    ("open", "early_stop", "MISSING_STOP_ACK"),
    (None, "late_stop", "MISSING_STOP_ACK"),
    (None, "early_fill", "EXECUTION_SEQUENCE_UNVERIFIED"),
])
def test_order_boundaries_without_journal_times(tmp_path, fault, move, expected):
    import json
    from tools.ross.paper_receipts import reconcile
    simulate(tmp_path, fault)
    journal, = tmp_path.glob("*.jsonl")
    records = [json.loads(line) for line in journal.read_text().splitlines()]
    events = [(r["event"], r["data"]) for r in records if r["event"] != "END"]
    row = dict(signal=next(d for k,d in events if k=="SIGNAL"),
               selection=next(d for k,d in events if k=="SELECTION"), state="UNMATCHED")
    target = "EXECUTION_OBSERVED" if move == "early_fill" else "ORDER_OBSERVED"
    item = events.pop(next(i for i,(k,_) in enumerate(events) if k == target))
    events.insert(-1 if move == "late_stop" else 0, item)
    assert reconcile(events,[row])["state"] == expected


@pytest.mark.parametrize("change", [dict(status="Cancelled"), dict(status="Inactive"),
                                    dict(aux=9), dict(quantity=2), dict(order_type="LMT")])
def test_open_protection_lost_after_ack(tmp_path, change):
    import json
    from tools.ross.paper_receipts import reconcile
    simulate(tmp_path, "open")
    path, = tmp_path.glob("*.jsonl")
    events = [(d["event"],d["data"]) for d in map(json.loads, path.read_text().splitlines())
              if d["event"] != "END"]
    row = dict(signal=next(d for k,d in events if k=="SIGNAL"),
               selection=next(d for k,d in events if k=="SELECTION"), state="UNMATCHED")
    ack = next(d for k,d in events if k=="ORDER_OBSERVED")
    events.insert(-1, ("ORDER_OBSERVED", dict(ack, **change)))
    result = reconcile(events,[row])
    assert result["state"] == "MISSING_STOP_ACK"
    assert result["execution_allowed"] is False and not result["paper_ready"]


@pytest.mark.parametrize("fault,expected", [(None,"CLOSED_RECEIPTS"), ("open","MISSING_STOP_ACK")])
def test_terminal_status_alone_never_proves_protection(tmp_path, fault, expected):
    import json
    from tools.ross.paper_receipts import reconcile
    simulate(tmp_path, fault)
    path, = tmp_path.glob("*.jsonl")
    events = [(d["event"],d["data"]) for d in map(json.loads, path.read_text().splitlines())
              if d["event"] != "END"]
    row = dict(signal=next(d for k,d in events if k=="SIGNAL"),
               selection=next(d for k,d in events if k=="SELECTION"), state="UNMATCHED")
    i=next(i for i,(kind,_) in enumerate(events) if kind=="ORDER_OBSERVED")
    events.insert(i+1, ("ORDER_OBSERVED",dict(events[i][1],status="Filled")))
    assert reconcile(events,[row])["state"]==expected
