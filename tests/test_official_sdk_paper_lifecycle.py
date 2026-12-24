"""Existing ordinary Core lifecycle through official SDK encoders/decoders.

The existing five-step tape and application owners serve ABCD and standalone
Micro Pullback under the ordinary profile.
Only its external memory exchange is adapted to the official SDK transport
signature and public decoder. Every network entry remains denied by the same
fresh-process guard. These are synthetic compatibility proofs, not readiness.
"""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from importlib.metadata import version
import json
import shutil
import sqlite3
import sys

import pytest

from test_native_stop_price_prerequisite import (
    _pristine_paper_loss_facts,
    _prepare_pristine_paper_cash_facts,
    supply_paper_release_volume_comparison,
    reassessment,
    lifecycle,
    forbid_io,
    no_external_activity,
    _reset_config,
)


pytestmark = pytest.mark.skipif(version("ibapi") != "10.50.2", reason="official SDK PAPER profile")


_DECODER_BOUNDARY = r'''
# Decode the supplied external facts through official public decoder owners.
# The tape is shared with the legacy joined proof; no result is manufactured.
report['official_decoder_callbacks'] = []
report['official_encoded_orders'] = []
official_pending_write = []

def official_order_status(*values):
    from ibapi.decoder import Decoder
    if facts.get('paper_order_status_protobuf'):
        from ibapi.protobuf.OrderStatus_pb2 import OrderStatus
        message = OrderStatus(orderId=values[0], status=values[1], filled=str(values[2]),
            remaining=str(values[3]), avgFillPrice=values[4], parentId=values[6],
            lastFillPrice=values[7], clientId=values[8], whyHeld=values[9], mktCapPrice=values[10])
        if values[5] != 2**63 - 1:
            message.permId = values[5]
        Decoder(client,221).processOrderStatusMsgProtoBuf(message.SerializeToString())
        report['official_decoder_callbacks'].append(dict(kind='status',order_id=values[0],
            format='protobuf',has_perm_id=message.HasField('permId')))
        return
    # The supplied handshake180 uses the official legacy-format decoder.
    Decoder(client,180).processOrderStatusMsg(iter(str(value).encode() for value in values))
    report['official_decoder_callbacks'].append(dict(kind='status',order_id=values[0]))

def official_open_order(order_id,contract,order,state):
    from ibapi.client_utils import createContractProto,createOrderProto
    from ibapi.decoder import Decoder
    from ibapi.protobuf.OpenOrder_pb2 import OpenOrder
    message = OpenOrder(orderId=order_id)
    message.contract.CopyFrom(createContractProto(contract,order))
    message.order.CopyFrom(createOrderProto(order))
    message.order.clientId = order.clientId
    if order.permId:
        message.order.permId = order.permId
    else:
        message.order.ClearField('permId')
    message.orderState.status = state.status
    Decoder(client,221).processOpenOrderMsgProtoBuf(message.SerializeToString())
    report['official_decoder_callbacks'].append(dict(kind='open',order_id=order_id))

def official_execution(request_id,contract,execution):
    from ibapi.client_utils import createContractProto
    from ibapi.decoder import Decoder
    from ibapi.protobuf.ExecutionDetails_pb2 import ExecutionDetails
    message = ExecutionDetails(reqId=request_id)
    message.contract.CopyFrom(createContractProto(contract,None))
    for name in ('orderId','execId','time','acctNumber','exchange','side','price',
                 'permId','clientId','avgPrice','orderRef','evRule','evMultiplier','modelCode','lastLiquidity'):
        setattr(message.execution,name,getattr(execution,name))
    message.execution.shares = str(execution.shares)
    message.execution.cumQty = str(execution.cumQty)
    Decoder(client,221).processExecutionDataMsgProtoBuf(message.SerializeToString())
    report['official_decoder_callbacks'].append(dict(kind='execution',order_id=execution.orderId))
'''


_MEMORY_CONNECTION = r'''
    from ibapi import comm
    from types import MethodType
    class OfficialMemoryConnection:
        """Receives the real SDK's framed bytes; never opens a socket."""
        def __init__(self):
            self.closed = False
            self.frames = 0
        def isConnected(self):
            return not self.closed
        def disconnect(self):
            self.closed = True
        def sendMsg(self,frame):
            size,payload,remainder = comm.read_msg(bytes(frame))
            if not size or remainder or len(payload) != size:
                raise ForbiddenExternalIO('OFFICIAL_MEMORY_FRAME_INVALID')
            self.frames += 1
            send_message(payload.decode('utf-8'))
    memory_exchange = OfficialMemoryConnection()
    if first_sdk_source is None:
        client.conn = memory_exchange
        client.setConnState(EClient.CONNECTED)
    else:
        # The fee witness owns this exact connection and reader after bootstrap.
        # Route serialization into memory without changing their identity.
        client.conn.sendMsg = memory_exchange.sendMsg
    # Use the unchanged official framing method, not an encoder replacement.
    client.sendMsg = MethodType(EClient.sendMsg,client)
'''


def _replace_once(source, old, new):
    assert source.count(old) == 1, "Existing joined external boundary changed"
    return source.replace(old, new, 1)


def _official_child_source(source):
    """Adapt only existing test exchange seams; retain its hard offline guard."""
    source = _replace_once(source, "def plain(value):", _DECODER_BOUNDARY + "\ndef plain(value):")
    source = _replace_once(source,
        "    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient\n"
        "    from src.adapters.brokers.ibkr import ibkr_connection_manager as connection_module\n",
        "    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient\n"
        "    official_native_cancel = IbkrClient.cancelOrder\n"
        "    from src.adapters.brokers.ibkr import ibkr_connection_manager as connection_module\n")
    source = _replace_once(source,
        "    client = IbkrClient('offline.invalid', 7497, client_id, 1, 'LIVE', False)",
        "    client = IbkrClient('127.0.0.1', 7497, client_id, 1, 'LIVE', False)")
    source = _replace_once(source,
        "        client._managed_accounts = [account]\n        client._managed_accounts_event.set()",
        "        client.managedAccounts(account)")
    source = _replace_once(source,
        "        'offline.invalid', 7497, client_id, 1, 'LIVE', False, 'PAPER'))",
        "        '127.0.0.1', 7497, client_id, 1, 'LIVE', False, 'PAPER'))")
    source = _replace_once(source, "    client.sendMsg = send_message", _MEMORY_CONNECTION)
    source = _replace_once(source,
        "        if report['wire_attempts'][-1]['mutation']:\n"
        "            raise SyntheticWriteBoundary('COLD_CORE_SYNTHETIC_NATIVE_WRITE_ATTEMPT')",
        """        if report['wire_attempts'][-1]['mutation']:
            if len(official_pending_write) != 1:
                raise SyntheticWriteBoundary('UNOWNED_OFFICIAL_MEMORY_WRITE')
            expected = official_pending_write[0]
            if opcode != str(expected['opcode']):
                raise SyntheticWriteBoundary('WRONG_OFFICIAL_MEMORY_WRITE')
            if opcode == str(OUT.PLACE_ORDER):
                if (fields[1:5] != [str(expected['native_id']),str(expected['con_id']),expected['symbol'],'STK']
                        or fields[16:19] != [expected['action'],'1',expected['order_type']]
                        or fields[23] != expected['account']
                        or fields[26] != expected['order_ref'] or fields[28] != str(expected['parent_id'])
                        or fields[33] != str(int(expected['outside_rth']))
                        or (expected['order_type'] == 'STP' and fields[20] != str(expected['aux_price']))
                        or (expected['order_type'] == 'LMT' and fields[19] != str(expected['limit_price']))):
                    raise SyntheticWriteBoundary('OFFICIAL_ENCODED_ORDER_TERMS_CHANGED')
            elif fields[2] != str(expected['native_id']):
                raise SyntheticWriteBoundary('OFFICIAL_ENCODED_CANCEL_ID_CHANGED')
            report['official_encoded_orders'].append(dict(
                {key:value for key,value in expected.items() if key not in {'client','contract','order'}},fields=fields))
            if opcode == str(OUT.PLACE_ORDER):
                official_memory_exchange(expected['client'],expected['native_id'],expected['contract'],expected['order'])
            return""")
    source = _replace_once(source,
        "            # No SDK encoder/sendMsg call: this single instance has a provided\n"
        "            # memory-only external exchange. Global mutation barriers remain.",
        "            # The real native bridge, SDK serializer and framing have already\n"
        "            # reached this exclusively in-memory external exchange.")
    source = _replace_once(source,
        "        client.placeOrder = MethodType(memory_place_order,client)",
        "        official_memory_exchange = memory_place_order")
    source = _replace_once(source,
        "            report['sdk_attempts'].append(row)\n            return _method(self, *args, **kwargs)",
        """            report['sdk_attempts'].append(row)
            if _name == 'placeOrder':
                if official_pending_write:
                    raise SyntheticWriteBoundary('REENTRANT_OFFICIAL_MEMORY_WRITE')
                native_id,contract,native = args
                official_pending_write.append(dict(opcode=OUT.PLACE_ORDER,native_id=native_id,
                    role='entry' if native.action == 'BUY' else 'stop',symbol=contract.symbol,
                    con_id=contract.conId,account=native.account,action=native.action,
                    order_type=native.orderType,parent_id=native.parentId,order_ref=native.orderRef,
                    outside_rth=native.outsideRth,aux_price=native.auxPrice,limit_price=native.lmtPrice,
                    client=self,contract=contract,order=native))
                try:
                    return _method(self,*args,**kwargs)
                finally:
                    official_pending_write.clear()
            return _method(self,*args,**kwargs)""")
    source = _replace_once(source,
        "            shutdown['cancel_calls'].append(order_id)",
        """            official_pending_write.append(dict(opcode=OUT.CANCEL_ORDER,native_id=order_id,role='cancel'))
            try:
                official_native_cancel(client,order_id)
            finally:
                official_pending_write.clear()
            shutdown['cancel_calls'].append(order_id)""")
    source = _replace_once(source,
        "        shutdown['after'] = engine_snapshot(core.execution_engine)",
        "        shutdown['after'] = engine_snapshot(core.execution_engine)\n"
        "        shutdown['official_mutation_attempts_after'] = mutation_snapshot()")
    # Only the provided external callbacks change representation. Application
    # methods, accounting, broker queries, gates and replay handling stay real.
    source = source.replace("client.orderStatus(", "official_order_status(")
    source = source.replace("client.openOrder(", "official_open_order(")
    source = source.replace("client.execDetails(", "official_execution(")
    return source


def _official_readonly_child_source(source):
    """Frame the existing READ_ONLY requests with no order exchange."""
    source = _replace_once(source,
        "    client = IbkrClient('offline.invalid', 7497, client_id, 1, 'LIVE', False)",
        "    client = IbkrClient('offline.invalid', 7497, client_id, 1, 'LIVE', True)")
    return _replace_once(source, "    client.sendMsg = send_message", _MEMORY_CONNECTION)


def _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts, *, adapt_source=_official_child_source,
                     restart=False, child_timeout=None):
    import test_startup_recovery_and_stop_protection as joined
    source = adapt_source(joined._NATIVE_CORE_COLD_START_CHILD)
    database = tmp_path / "official-ordinary.sqlite3"
    if not restart:
        shutil.copyfile(runtime_schema_template, database)
    path = tmp_path / ("official-restart.json" if restart else "official-ordinary.json")
    path.write_text(json.dumps(facts, default=str), encoding="utf-8")
    evidence_dir = tmp_path / ("official-restart" if restart else "official-child")
    # On hosted Windows, independent ordinary and protective-ID tapes have
    # reached cycles 2–5 before exhausting the supervisor's 20-second default.
    # Keep explicit per-test budgets and the production supervisor unchanged.
    if sys.platform == "win32" and child_timeout is None:
        child_timeout = 60
    supervisor_options = {"timeout": child_timeout} if child_timeout is not None else {}
    with monkeypatch.context() as patch:
        patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", source)
        report = joined.run_native_core_cold_start(database, path, evidence_dir, **supervisor_options)
    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "evidence_dir")}
    summary["supervisor"] = joined.native_child_supervisor_summary(report)
    if report.get("harness_exception") or report.get("cycle_exception"):
        summary["patterns"] = [
            (result.get("setup_id"), result.get("detected"), result.get("rejection_reason"))
            for row in report.get("registry_evaluations", [])[:1]
            for result in row["results"]
            if result.get("detected") or result.get("setup_id") in {"P_ORB", "P_BULL_FLAG"}
        ]
        summary["risk"] = [
            (row["intent"].get("setup_family_id"), row["intent"].get("entry_price"),
             row["decision"].get("reason_code"))
            for row in report.get("risk_evaluations", [])
        ]
        summary["trace"] = [line for line in report.get("stdout", "").splitlines()
            if line.startswith(("[ROSS][CANONICAL_PATTERN_TRIGGER", "[ROSS][DECISION_ENGINE]", "[ROSS][CONFIRM]",
                "[ROSS][PATTERN_INPUT][TIMEFRAMES]", "[ROSS][PATTERN_INPUT][QUALITY]", "[TRIGGER][REJECT]",
                "[DATA_CONTRACT_BLOCK]", "[ROSS][SETUP_REJECT]", "[PIPELINE][RISK_OUTPUT]",
                "[EXECUTION][ORDER_", "[TRADE_INTENT][SKIP]"))][-36:]
        pytest.fail(repr(summary), pytrace=False)
    if not report.get("constructor_complete"):
        pytest.fail(repr(summary), pytrace=False)
    assert not report.get("cycle_exception"), summary
    assert not report["network_attempts"] and not report.get("native_curl_denials"), summary
    assert not report["capital_enrollment_attempts"], summary
    assert report["supervisor"]["returncode"] == 0 and report["supervisor"]["reaped"], summary
    assert not report["supervisor"]["timed_out"] and report["cleanup"]["live_threads"] == [], summary
    return report


def _ordinary_facts(reassessment, monkeypatch, tmp_path, *, release=True, candidate="ABCD"):
    from test_next_session_catalyst import receipt
    facts = _pristine_paper_loss_facts(reassessment, monkeypatch, tmp_path,
        candidate=candidate, account="DU10001", bounded_entry=release)
    facts["config"].update(RISK_PROFILE="MICRO", FORCE_EXECUTION_ON_TRADE_READY=False,
        FORCE_RISK_APPROVAL_FOR_TRADE_READY=False,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-19", "2026-10-20")))
    facts["observe_pristine_native_scanner"] = True
    # Both execution profiles require the same calibrated native quote and
    # strict 35 D denominator. `release` only controls the independent account
    # release gates below.
    supply_paper_release_volume_comparison(facts)
    monkeypatch.setenv("ROSS_PAPER_RELEASE_ENABLED", "1" if release else "0")
    if release:
        monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", facts["account"])
        monkeypatch.setenv("ROSS_PAPER_EXCLUSIVE_START_ATTESTED", "1")
        _prepare_pristine_paper_cash_facts(facts, tmp_path, monkeypatch)
    return facts


def _external_inventory_tape(source):
    source = _official_child_source(source)
    source = _replace_once(source, "        positions = expected_client.positions()\n        require(len(positions) == 1",
        """        positions = expected_client.positions()
        external = {row.contract.conId: str(row.position) for row in positions
                    if row.contract.conId != plan['con_id']}
        expected = {row['con_id']: row['position'] for row in facts['positions']}
        require(external == expected and len(positions) == len(expected) + 1, 'EXTERNAL_POSITIONS')
        positions = [row for row in positions if row.contract.conId == plan['con_id']]
        require(len(positions) == 1""")
    source = _replace_once(source, "    report['database_after_constructor'] = database_snapshot()",
        """    if facts.get('paper_external_case') == 'restart':
        restart_positions = client.position_snapshot()
        report['external_restart_positions'] = [(row.contract.conId, str(row.position))
                                               for row in restart_positions.rows]
    report['database_after_constructor'] = database_snapshot()""")
    source = _replace_once(source,
        "                        contract = scanner_contract_details(row.symbol, candidates[row.symbol]).contract\n"
        "                        client.positionMulti(request_id, row.account, '', contract, row.position, row.avgCost)",
        """                        if row.symbol in candidates:
                            contract = scanner_contract_details(row.symbol, candidates[row.symbol]).contract
                        else:
                            contract = Contract()
                            contract.symbol, contract.conId, contract.secType = row.symbol, row.con_id, 'STK'
                        from decimal import Decimal
                        client.positionMulti(request_id, row.account, '', contract, Decimal(str(row.position)), row.avgCost)""")
    return _replace_once(source, "    report['stage'] = 'COMPLETE'\nexcept BaseException as exc:", """
    if facts.get('paper_external_case') == 'round_trip':
        truth = core._latest_position_truth_snapshot
        report['external_after_round_trip'] = dict(status=truth.snapshot_status,
            positions=[(row.con_id, str(row.quantity)) for row in truth.broker_positions.values()],
            system_positions=plain(truth.system_positions))
        def read_positions():
            return core._collect_and_bind_position_scope(as_of=observed, broker_connection_ready=True)
        ready, gate = core.execution_engine.paper_release_shutdown_step(read_positions=read_positions,
            result_processor=lambda result: core._apply_execution_results_to_trade_management([result]))
        report['external_shutdown'] = dict(ready=ready, gate=gate)
        if ready:
            core.execution_engine.shutdown()
    report['stage'] = 'COMPLETE'
except BaseException as exc:""")


@pytest.mark.parametrize("order_read", [1, 2], ids=["startup", "final-entry"])
def test_official_sdk_flat_ross_rejects_another_clients_working_order(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, order_read):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    facts["foreign_order_on_read"] = order_read
    facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)

    assert len(report["account_order_reads"]) == order_read
    assert not report["official_encoded_orders"]
    assert not report["synthetic_memory_dispatches"]
    assert not any(row["mutation"] for row in report["wire_attempts"])
    assert no_external_activity == []
    if order_read == 1:
        assert report["after_constructor"]["startup_recovery_result"]["reason"] == "PAPER_RELEASE_ACCOUNT_ORDERS_PRESENT"
        assert not report["risk_evaluations"]
    else:
        assert any(row["decision"]["allowed"] for row in report["risk_evaluations"])
        cycle, = report["cycles"]
        assert any(row["payload"].get("reason") == "PAPER_RELEASE_ACCOUNT_ORDERS_PRESENT" for row in cycle["events"])
        assert not cycle["engine"]["native_orders"] and cycle["engine"]["capital_reserved"] == 0


@pytest.mark.parametrize("case", ["round_trip", "insufficient_cash", "other_client_order"])
def test_official_sdk_paper_preserves_reviewed_fractional_inventory(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, case):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    if case == "insufficient_cash":
        _prepare_pristine_paper_cash_facts(facts, tmp_path, monkeypatch, cash="-10.00")
    baseline = [{"con_id": 71001, "quantity": "-0.9"}, {"con_id": 71002, "quantity": "-0.1111"}]
    path = tmp_path / "external-positions.json"
    path.write_text(json.dumps(dict(schema="ROSS_PAPER_EXTERNAL_FRACTIONS_V1", account=facts["account"],
                                    positions=baseline)), encoding="utf-8")
    monkeypatch.setenv("ROSS_PAPER_EXTERNAL_INVENTORY_PATH", str(path))
    monkeypatch.setenv("ROSS_PAPER_EXTERNAL_INVENTORY_SHA256", sha256(path.read_bytes()).hexdigest())
    rows = [dict(account=facts["account"], symbol=symbol, con_id=row["con_id"],
                 position=row["quantity"], avgCost=3.0) for symbol, row in zip(("TESTA", "TESTB"), baseline)]
    facts["positions"] = rows
    for step in facts["paper_cycle_steps"]:
        step["positions"] += rows
    facts["paper_external_case"] = case
    if case == "other_client_order":
        facts["foreign_order_on_read"] = 1
    if case != "round_trip":
        facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts,
                              adapt_source=_external_inventory_tape)
    if case == "other_client_order":
        assert len(report["account_order_reads"]) == 1
        assert report["after_constructor"]["startup_recovery_result"]["reason"] == "PAPER_RELEASE_ACCOUNT_ORDERS_PRESENT"
        assert not report["official_encoded_orders"]
    elif case == "insufficient_cash":
        assert len(report["account_order_reads"]) == 1
        decision, = [row["decision"] for row in report["risk_evaluations"]]
        assert not decision["allowed"] and decision["reason_code"] == "PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT"
        assert not report["official_encoded_orders"]
    else:
        entry, stop = report["official_encoded_orders"]
        assert (entry["role"], stop["role"], entry["con_id"], stop["con_id"], stop["parent_id"]) == (
            "entry", "stop", 123, 123, entry["native_id"])
        assert len(report["account_order_reads"]) == 3
        assert report["external_shutdown"] == dict(ready=True, gate="PAPER_RELEASE_SHUTDOWN_FILL_CLOSED")
        expected_positions = [[row["con_id"], row["quantity"]] for row in baseline]
        assert report["external_after_round_trip"] == dict(status="HEALTHY", positions=expected_positions,
                                                          system_positions={})
        assert len(report["cycles"][-1]["database"]["trade_lifecycle_events"]) == 2
        facts["paper_external_case"] = "restart"
        facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
        restarted = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts,
                                     adapt_source=_external_inventory_tape, restart=True)
        assert restarted["after_constructor"]["native_quarantined"]
        assert not restarted["after_constructor"]["registry"] and not restarted["official_encoded_orders"]
        assert restarted["external_restart_positions"] == expected_positions
    assert no_external_activity == []


def _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, *,
        candidate="PMH", release=False):
    facts = _ordinary_facts(
        reassessment, monkeypatch, tmp_path, release=release, candidate=candidate)
    # Model the same broker-assigned permanent ID at initial acknowledgement,
    # account inventory, execution and duplicate replay. Never infer it on restart.
    if candidate == "ABCD" and release:
        perm_id = 540_000_123
        facts["paper_initial_stop_perm_id"] = perm_id
        for step in facts["paper_cycle_steps"][3:]:
            execution, = step["executions"]
            assert execution["leg"] == "stop"
            execution["execution"]["permId"] = perm_id
            execution["status"]["permId"] = perm_id
    # Stop the existing tape at its protected repeat, before the stop fills.
    recovered_stop_steps = deepcopy(facts["paper_cycle_steps"][3:])
    facts.pop("observe_pristine_paper_loss_feedback")
    facts["paper_memory_plan"].pop("stop_fill_price")
    facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:3]
    with monkeypatch.context() as seed_patch:
        original = _run_modern_tape(
            seed_patch, tmp_path, runtime_schema_template, facts,
            child_timeout=60 if sys.platform == "win32" else None)
    entry, stop = original["official_encoded_orders"]
    root = original["synthetic_memory_dispatches"][0]["root_id"]
    assert [entry["role"], stop["role"]] == ["entry", "stop"]
    protected = original["cycles"][-1]["engine"]
    assert protected["protection"][root]["protected"]
    assert protected["canonical_trades"][root]["quantity_open"] == 1
    assert protected["capital_used"] == facts["paper_memory_plan"]["fill_price"]

    protected_step = original["paper_external_steps"][-1]
    position, = protected_step["positions"]
    open_stop, = protected_step["open_orders"]
    assert position["position"] == 1 and position["con_id"] == stop["con_id"]
    position_client_id = open_stop["order"]["clientId"]
    inventory = {
        "orderId": stop["native_id"],
        "contract": open_stop["contract"],
        "order": dict(open_stop["order"], parentId=entry["native_id"], orderRef=stop["order_ref"]),
        "orderState": open_stop["orderState"],
    }

    inputs = dict(now=protected_step["now"], account=entry["account"], client_id=position_client_id,
                  positions=[position], open_orders=[inventory], cycles=2, config=facts["config"],
                  restart_connect_on_demand=True)
    if candidate == "ABCD" and release:
        position.update(secType="STK", currency="USD")
        retained = original["cycles"][-1]["native"]["orders"]
        assert retained[f"{root}:stop:{stop['native_id']}"]["broker_perm_id"] == perm_id
        inventory["order"]["permId"] = perm_id
        inputs["recovered_stop_steps"] = recovered_stop_steps
    return original, root, inputs


def test_official_sdk_abcd_exact_protected_restart_restores_all_owners(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    import test_startup_recovery_and_stop_protection as joined

    original, root, inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
        candidate="ABCD", release=True,
    )
    # The two broker callbacks below are the entire restart tape. No scanner input.
    inputs["cycles"] = 0
    database = tmp_path / "restart-abcd.sqlite3"
    shutil.copyfile(tmp_path / "official-ordinary.sqlite3", database)
    path = tmp_path / "restart-abcd.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    with monkeypatch.context() as restart_patch:
        restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
        report = joined.run_native_core_cold_start(
            database, path, tmp_path / "child-abcd-restart")

    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor",
        "recovered_stop_precondition")}
    assert report["constructor_complete"] and report["constructor_count"] == 1, summary
    assert not report.get("harness_exception") and not report.get("cycle_exception"), summary
    restored = report["after_constructor"]
    assert restored["startup_recovery_state"] == "RECOVERY_COMPLETE", restored
    assert restored["startup_recovery_result"]["reason"] == "RECOVERY_COMPLETE"
    assert not restored["native_quarantined"] and not restored["failsafe_block_new_entries"]
    assert report["restart_connection_bootstrap_calls"] == 1
    assert len(report["account_order_reads"]) >= 2
    assert set(restored["native_orders"]) == set(original["cycles"][-1]["engine"]["native_orders"])
    assert restored["position_records"][root]["filled_qty"] == 1
    assert restored["post_fill"][root]["filled_qty"] == 1
    assert restored["protection"][root]["protected"]
    assert restored["managed_positions"]["JPM"]["quantity"] == 1
    assert len(restored["registry"]) == 1
    assert restored["registry"][0]["symbol"] == "JPM"
    assert restored["registry"][0]["trader_type"] == restored["native_orders"][root]["request"]["trader_type"]
    assert not report["official_encoded_orders"] and not report["sdk_attempts"]
    assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    assert report["native_before"] == report["native_after_constructor"]
    first_exit, duplicate = report["recovered_stop_cycles"]
    assert first_exit["engine"]["canonical_trades"][root]["quantity_open"] == 0
    assert first_exit["engine"]["canonical_trades"][root]["quantity_closed"] == 1
    assert not first_exit["engine"]["registry"]
    assert not first_exit["engine"]["managed_positions"]
    assert first_exit["engine"]["capital_used"] == 0
    assert duplicate["database"]["trade_lifecycle_events"] == first_exit["database"]["trade_lifecycle_events"]
    assert sorted(event["event_type"] for event in duplicate["database"]["trade_lifecycle_events"]) == [
        "ENTRY_FILL", "STOP_EXIT"]
    assert no_external_activity == []


@pytest.mark.parametrize("case", (
    "quantity", "con_id", "account", "account_order", "position_type", "stop_perm_id", "retained_child_account",
    "retained_child_strategy", "retained_child_notional", "retained_child_attempt", "entry_owner",
))
def test_official_sdk_abcd_restart_mismatch_remains_quarantined(
        case, reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    import test_startup_recovery_and_stop_protection as joined

    original, root, inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
        candidate="ABCD", release=True,
    )
    inputs.pop("recovered_stop_steps")
    if case == "position_type":
        inputs["positions"][0]["secType"] = "OPT"
    elif case == "stop_perm_id":
        inputs["open_orders"][0]["order"]["permId"] += 1
    elif case == "quantity":
        inputs["positions"][0]["position"] = 2
    elif case == "con_id":
        inputs["positions"][0]["con_id"] += 1
    elif case == "account":
        inputs["positions"][0]["account"] = "DU-MISMATCH"
    elif case == "account_order":
        inputs["foreign_order_on_read"] = 1
    database = tmp_path / f"restart-abcd-{case}.sqlite3"
    shutil.copyfile(tmp_path / "official-ordinary.sqlite3", database)
    if case == "entry_owner":
        with closing(sqlite3.connect(database)) as db, db:
            stored, = db.execute(
                "SELECT payload_json FROM trade_lifecycle_events WHERE lifecycle_trade_id=? AND event_type='ENTRY_FILL'",
                (root,),
            ).fetchone()
            metadata = json.loads(stored)
            metadata["native_identity"]["account"] = "DU-MISMATCH"
            assert db.execute(
                "UPDATE trade_lifecycle_events SET payload_json=? WHERE lifecycle_trade_id=? AND event_type='ENTRY_FILL'",
                (json.dumps(metadata, sort_keys=True), root),
            ).rowcount == 1
    if case.startswith("retained_child_"):
        state_id = "execution.native_orders.v1:PAPER"
        with closing(sqlite3.connect(database)) as db, db:
            stored, = db.execute(
                "SELECT reason FROM position_lifecycle_transitions WHERE transition_id=?",
                (state_id,),
            ).fetchone()
            retained = json.loads(stored)
            child, = [row for row in retained["orders"].values()
                      if row.get("protection_parent_order_id") == root]
            if case == "retained_child_account":
                child["account"] = "DU-MISMATCH"
            elif case == "retained_child_strategy":
                child["request"]["strategy_name"] = "OTHER_STRATEGY"
            elif case == "retained_child_notional":
                child["notional"] = 0.01
            else:
                child["request"]["attempt_number"] = 2
            assert db.execute(
                "UPDATE position_lifecycle_transitions SET reason=? WHERE transition_id=?",
                (json.dumps(retained, sort_keys=True), state_id),
            ).rowcount == 1
    path = tmp_path / f"restart-abcd-{case}.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    with monkeypatch.context() as restart_patch:
        restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
        report = joined.run_native_core_cold_start(
            database, path, tmp_path / f"child-abcd-{case}")

    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor")}
    assert report["constructor_complete"] and report["constructor_count"] == 1, summary
    assert not report.get("harness_exception") and not report.get("cycle_exception"), summary
    state = report["after_constructor"]
    assert state["startup_recovery_state"] == "RECOVERY_FAILED"
    assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
    assert state["native_quarantined"] and state["failsafe_block_new_entries"]
    assert not state["native_orders"] and not state["post_fill"]
    assert not state["registry"] and not state["managed_positions"]
    assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    assert report["native_before"] == report["native_after_constructor"] == report["native_after_cycle"]
    assert root in report["native_before"]["orders"]
    assert no_external_activity == []


def test_official_sdk_abcd_unrelated_execution_tombstone_stays_quarantined(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    import test_startup_recovery_and_stop_protection as joined

    original, root, inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
        candidate="ABCD", release=True,
    )
    inputs.pop("recovered_stop_steps")
    inputs["seed_unrelated_restart_exec_id"] = True
    database = tmp_path / "restart-abcd-unrelated-execution.sqlite3"
    shutil.copyfile(tmp_path / "official-ordinary.sqlite3", database)
    path = tmp_path / "restart-abcd-unrelated-execution.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    with monkeypatch.context() as restart_patch:
        restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
        report = joined.run_native_core_cold_start(
            database, path, tmp_path / "child-abcd-unrelated-execution")

    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor")}
    assert report["constructor_complete"] and report["constructor_count"] == 1, summary
    assert not report.get("harness_exception") and not report.get("cycle_exception"), summary
    state = report["after_constructor"]
    assert state["startup_recovery_state"] == "RECOVERY_FAILED"
    assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
    assert state["native_quarantined"] and state["failsafe_block_new_entries"]
    assert state["seen_exec_ids"] == ["unrelated-restart-execution"]
    assert not state["native_orders"] and not state["position_records"]
    assert not state["post_fill"] and not state["registry"] and not state["managed_positions"]
    assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    assert report["native_before"] == report["native_after_constructor"] == report["native_after_cycle"]
    assert root in report["native_before"]["orders"]
    assert no_external_activity == []


def test_official_sdk_abcd_late_recovery_failure_rolls_back_all_authorities(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    import test_startup_recovery_and_stop_protection as joined

    original, root, inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
        candidate="ABCD", release=True,
    )
    inputs.pop("recovered_stop_steps")
    inputs["force_native_restart_late_failure"] = True
    database = tmp_path / "restart-abcd-late-failure.sqlite3"
    shutil.copyfile(tmp_path / "official-ordinary.sqlite3", database)
    path = tmp_path / "restart-abcd-late-failure.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    with monkeypatch.context() as restart_patch:
        restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
        report = joined.run_native_core_cold_start(
            database, path, tmp_path / "child-abcd-late-failure")

    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor")}
    assert report["constructor_complete"] and report["constructor_count"] == 1, summary
    assert not report.get("harness_exception") and not report.get("cycle_exception"), summary
    state = report["after_constructor"]
    assert state["startup_recovery_state"] == "RECOVERY_FAILED"
    assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
    assert state["native_quarantined"] and state["failsafe_block_new_entries"]
    assert not state["native_orders"] and not state["position_records"]
    assert not state["post_fill"] and not state["registry"] and not state["managed_positions"]
    assert state["capital_used"] == state["capital_reserved"] == 0
    assert not state["capital_reservations"] and not state["allocation_reservations"]
    assert not state["allocation_used_by_strategy"] and not state["allocation_open_positions"]
    assert state["daily_risk_state"] == report["native_restart_financial_baseline"]["daily_risk_state"]
    assert state["daily_risk_decision"] == report["native_restart_financial_baseline"]["daily_risk_decision"]
    assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    assert report["native_before"] == report["native_after_constructor"] == report["native_after_cycle"]
    assert root in report["native_before"]["orders"]
    assert no_external_activity == []


def test_official_sdk_pmh_restart_keeps_owned_protection_quarantined(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    import test_startup_recovery_and_stop_protection as joined

    original, root, protected_inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
    )
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    for name, positions, orders in (
        ("protected", protected_inputs["positions"], protected_inputs["open_orders"]),
        ("flat", [], []),
    ):
        database = tmp_path / f"restart-{name}.sqlite3"
        shutil.copyfile(tmp_path / "official-ordinary.sqlite3", database)
        inputs = dict(protected_inputs, positions=positions, open_orders=orders,
                      inspect_committed_accounting=True)
        path = tmp_path / f"restart-{name}.json"
        path.write_text(json.dumps(inputs), encoding="utf-8")
        with monkeypatch.context() as restart_patch:
            restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
            report = joined.run_native_core_cold_start(database, path, tmp_path / f"child-{name}")
        summary = {key: report.get(key) for key in (
            "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor")}
        assert report["constructor_complete"] and report["constructor_count"] == 1, summary
        assert not report.get("harness_exception") and not report.get("cycle_exception"), summary
        for state in (report["after_constructor"], report["after_cycle"]):
            assert state["startup_recovery_state"] == "RECOVERY_FAILED"
            assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
            assert state["native_quarantined"] and state["failsafe_block_new_entries"]
            assert not state["native_orders"] and not state["post_fill"] and not state["registry"]
        assert root in report["native_before"]["orders"]
        assert report["native_before"] == report["native_after_constructor"] == report["native_after_cycle"]
        assert len(report["cycles"]) == 2 and all(not cycle["result"] for cycle in report["cycles"])
        assert report["cold_accounting_daily_decision"]["status"] == "RECOVERY_NOT_COMPLETE"
        assert not any(report["runtime_accounting_fences"].values())
        accounting = report["committed_accounting"]
        assert accounting["available"] and accounting["verified_historical_roots"] == [root]
        retained_trade, = accounting["trades"]
        assert retained_trade["quantity_open"] == 1 and retained_trade["quantity_closed"] == 0
        for table in ("position_lifecycle_transitions", "trade_lifecycle_trades", "trade_lifecycle_events"):
            assert original["database_final"][table] == report["database_before"][table] == report["database_final"][table]
        assert not report["cached_order_status_reads"]
        assert not report["sdk_attempts"] and not report["wire_attempts"] and not report["network_attempts"]
        assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
        supervisor = report["supervisor"]
        assert supervisor["distinct_process"] and supervisor["child_pid_matched"] and supervisor["child_parent_matched"]
        assert supervisor["returncode"] == 0 and supervisor["reaped"] and supervisor["pipes_closed"], summary
        assert not supervisor["timed_out"] and not report["cleanup"]["live_threads"], summary
    assert no_external_activity == []


@pytest.mark.parametrize("include_execution", [False, True], ids=["status-only", "matching-execution"])
def test_official_sdk_pmh_restart_keeps_stop_callbacks_quarantined(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, include_execution):
    import test_startup_recovery_and_stop_protection as joined

    original, root, inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
    )
    stop, = inputs["open_orders"]
    stop_id = stop["orderId"]
    stop_key = f"{root}:stop:{stop_id}"
    protected_namespace = original["cycles"][-1]["native"]
    retained_stop = protected_namespace["orders"][stop_key]
    assert retained_stop["status"] == "SUBMITTED" and retained_stop["filled"] == 0
    stop_order = stop["order"]
    status = dict(
        status="Filled", filled=1, remaining=0, avgFillPrice=stop_order["auxPrice"],
        lastFillPrice=stop_order["auxPrice"], permId=retained_stop.get("broker_perm_id", 0),
        parentId=stop_order["parentId"],
        clientId=stop_order["clientId"],
    )
    inputs.update(positions=[], open_orders=[], callbacks={str(stop_id): status},
                  paper_order_status_protobuf=True, inspect_committed_accounting=True)
    if include_execution:
        inputs["cold_stop_execution"] = {
            "contract": stop["contract"],
            "execution": dict(orderId=stop_id, execId="offline-restart-stop-fill", time=inputs["now"],
                              acctNumber=inputs["account"], exchange=stop["contract"]["exchange"],
                              side="SLD", price=status["avgFillPrice"], avgPrice=status["avgFillPrice"],
                              permId=status["permId"], clientId=status["clientId"],
                              orderRef=stop_order["orderRef"], shares="1", cumQty="1"),
        }
    seed = tmp_path / "official-ordinary.sqlite3"
    seed_bytes = seed.read_bytes()
    database = tmp_path / "status-only.sqlite3"
    shutil.copyfile(seed, database)
    path = tmp_path / "status-only.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")

    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    if include_execution:
        restart_source = _replace_once(restart_source, "    apply_callback_frames(facts)\n", """
    apply_callback_frames(facts)
    from decimal import Decimal
    from ibapi.execution import Execution
    supplied = facts['cold_stop_execution']
    contract = Contract()
    for name, value in supplied['contract'].items():
        setattr(contract, name, value)
    execution = Execution()
    for name, value in supplied['execution'].items():
        setattr(execution, name, Decimal(value) if name in {'shares', 'cumQty'} else value)
    official_execution(-1, contract, execution)
""")
    with monkeypatch.context() as patch:
        patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
        report = joined.run_native_core_cold_start(database, path, tmp_path / "status-only-child")
    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor")}
    assert report["constructor_complete"] and report["constructor_count"] == 1, summary
    assert not report.get("harness_exception") and not report.get("cycle_exception"), summary
    expected_callbacks = [
        dict(kind="status", order_id=stop_id, format="protobuf", has_perm_id=True),
    ]
    if include_execution:
        expected_callbacks.append(dict(kind="execution", order_id=stop_id))
        assert f"event=execDetails order_id={stop_id} exec_id=offline-restart-stop-fill" in report["stdout"]
    assert report["official_decoder_callbacks"] == expected_callbacks
    assert f"event=orderStatus order_id={stop_id} status=Filled" in report["stdout"]
    assert not report["cached_order_status_reads"]
    assert not report["official_encoded_orders"]
    assert not report["sdk_attempts"] and not report["wire_attempts"] and not report["network_attempts"]
    assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)

    cycles = report["cycles"]
    assert len(cycles) == 2 and all(not cycle["result"] for cycle in cycles)
    for state in (report["after_constructor"], *(cycle["engine"] for cycle in cycles)):
        assert state["startup_recovery_state"] == "RECOVERY_FAILED"
        assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
        assert state["native_quarantined"] and state["failsafe_block_new_entries"]
        assert not state["native_orders"] and not state["post_fill"] and not state["registry"]
    assert report["native_before"] == protected_namespace == report["native_after_constructor"]
    assert all(cycle["native"] == protected_namespace for cycle in cycles)
    accounting = report["committed_accounting"]
    assert accounting["available"] and accounting["verified_historical_roots"] == [root]
    trade, = accounting["trades"]
    assert trade["quantity_open"] == 1 and trade["quantity_closed"] == 0
    assert trade["gross_realized_pnl"] == 0
    assert report["daily_risk_after_constructor"]["realized_pnl"] == 0
    assert all(cycle["daily_risk"]["state"]["realized_pnl"] == 0 for cycle in cycles)

    events = report["database_final"]["trade_lifecycle_events"]
    assert [row["event_type"] for row in events] == ["ENTRY_FILL"]
    journals = ("position_lifecycle_transitions", "trade_lifecycle_trades", "trade_lifecycle_events")
    for snapshot in (report["database_before"], report["database_after_constructor"],
                     *(cycle["database"] for cycle in cycles), report["database_final"]):
        assert all(snapshot[table] == original["database_final"][table] for table in journals)
    supervisor = report["supervisor"]
    assert supervisor["distinct_process"] and supervisor["child_pid_matched"] and supervisor["child_parent_matched"]
    assert supervisor["returncode"] == 0 and supervisor["reaped"] and supervisor["pipes_closed"], summary
    assert not supervisor["timed_out"] and not report["cleanup"]["live_threads"], summary
    assert seed.read_bytes() == seed_bytes and no_external_activity == []


def test_official_sdk_pmh_restart_quarantines_conflicting_broker_facts(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    import test_startup_recovery_and_stop_protection as joined

    original, root, baseline = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
    )
    seed = tmp_path / "official-ordinary.sqlite3"
    seed_bytes = seed.read_bytes()
    database = tmp_path / "conflicting-copy.sqlite3"
    shutil.copyfile(seed, database)
    journal_tables = ("position_lifecycle_transitions", "trade_lifecycle_trades", "trade_lifecycle_events")
    expected_journal = {table: original["database_final"][table] for table in journal_tables}
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)

    def scenario(name, *, account=False, client=False, position=False, order=False):
        supplied = deepcopy(baseline)
        supplied["name"] = name
        supplied_position, = supplied["positions"]
        supplied_stop, = supplied["open_orders"]
        if account:
            supplied["account"] = "DU10002"
            supplied_position["account"] = supplied["account"]
            supplied_stop["order"]["account"] = supplied["account"]
        if client:
            supplied["client_id"] += 1
            supplied_stop["order"]["clientId"] = supplied["client_id"]
        if position:
            supplied_position["position"] += 1
        if order:
            supplied_stop["orderId"] += 1000
        return supplied

    def assert_quarantined(state):
        assert state["startup_recovery_state"] == "RECOVERY_FAILED"
        assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
        assert state["native_quarantined"] and state["failsafe_block_new_entries"]
        assert not state["native_orders"] and not state["post_fill"] and not state["registry"]

    def assert_journal(snapshot):
        assert {table: snapshot[table] for table in journal_tables} == expected_journal

    def restart(name, initial, scenarios):
        inputs = dict(initial, cycle_scenarios=scenarios)
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(inputs), encoding="utf-8")
        with monkeypatch.context() as patch:
            patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
            report = joined.run_native_core_cold_start(database, path, tmp_path / f"child-{name}")
        summary = {key: report.get(key) for key in (
            "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor",
        )}
        assert report["constructor_complete"] and report["constructor_count"] == 1, summary
        assert not report.get("constructor_exception") and not report.get("harness_exception"), summary
        assert not report.get("cycle_exception") and not report.get("snapshot_exception"), summary
        assert report["scenario_scope"] == "EXTERNAL_ADVERSITY_AFTER_ONE_FRESH_CONSTRUCTOR"
        for key in ("account", "client_id"):
            assert report["initial_external_scope"][key] == initial[key]
        assert root in report["native_before"]["orders"]
        assert_quarantined(report["after_constructor"])
        assert_quarantined(report["after_cycle"])
        assert report["native_before"] == report["native_after_constructor"] == report["native_after_cycle"]
        for phase in ("database_before", "database_after_constructor", "database_after_cycle", "database_final"):
            assert_journal(report[phase])

        assert len(report["cycles"]) == 2 * len(scenarios)
        for observed, expected in zip(report["scenarios"], scenarios, strict=True):
            assert observed["name"] == expected["name"]
            for key in ("account", "client_id", "positions", "open_orders"):
                assert observed["applied_external_facts"][key] == expected[key]
            assert len(observed["cycle_indices"]) == 2
            for index in observed["cycle_indices"]:
                cycle = report["cycles"][index - 1]
                assert cycle["scenario"] == expected["name"] and not cycle["result"]
                assert_quarantined(cycle["engine"])
                assert_journal(cycle["database"])
                assert cycle["native"] == report["native_before"]
                assert cycle["sdk_attempts_after"] == cycle["cached_reads_after"] == 0

        assert not report["registry"] and not report["cached_order_status_reads"]
        assert not report["sdk_attempts"] and not report["wire_attempts"] and not report["network_attempts"]
        assert not report["official_encoded_orders"]
        assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
        supervisor = report["supervisor"]
        assert supervisor["distinct_process"] and supervisor["child_pid_matched"]
        assert supervisor["child_parent_matched"] and supervisor["reaped"] and supervisor["pipes_closed"]
        assert supervisor["returncode"] == 0 and not supervisor["timed_out"], summary
        assert not report["cleanup"]["live_threads"], summary
        return report["pid"]

    first = restart("individual-facts", baseline, [
        scenario("matching"),
        scenario("foreign-account", account=True),
        scenario("foreign-client", client=True),
        scenario("position-quantity", position=True),
        scenario("stop-identity", order=True),
    ])
    combined = scenario("combined", account=True, client=True, position=True, order=True)
    assert restart("fresh-conflict", combined, [combined]) != first
    assert seed.read_bytes() == seed_bytes and no_external_activity == []


@pytest.mark.parametrize("raw", ["{not-json", "null", "[]", "42", "{}"],
                         ids=["invalid-json", "null", "list", "scalar", "empty-object"])
def test_official_sdk_pmh_corrupt_restart_preserves_unresolved_order_state(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, raw):
    import test_startup_recovery_and_stop_protection as joined

    original, root, inputs = _seed_official_pmh_protected_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template,
    )
    seed = tmp_path / "official-ordinary.sqlite3"
    seed_bytes = seed.read_bytes()
    database = tmp_path / "corrupt-copy.sqlite3"
    shutil.copyfile(seed, database)
    state_id = "execution.native_orders.v1:PAPER"
    read_state = "SELECT reason FROM position_lifecycle_transitions WHERE transition_id=?"
    with closing(sqlite3.connect(database)) as db, db:
        stored, = db.execute(read_state, (state_id,)).fetchone()
        assert root in json.loads(stored)["orders"]
        assert db.execute(
            "UPDATE position_lifecycle_transitions SET reason=? WHERE transition_id=?", (raw, state_id),
        ).rowcount == 1

    path = tmp_path / "corrupt-facts.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    restart_source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
    with monkeypatch.context() as restart_patch:
        restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", restart_source)
        report = joined.run_native_core_cold_start(database, path, tmp_path / "corrupt-child")
    summary = {key: report.get(key) for key in (
        "constructor_exception", "harness_exception", "cycle_exception", "stage", "supervisor")}
    supervisor = report["supervisor"]
    assert supervisor["distinct_process"] and supervisor["child_pid_matched"]
    assert supervisor["child_parent_matched"] and supervisor["reaped"] and supervisor["pipes_closed"]
    assert supervisor["returncode"] == 0 and not supervisor["timed_out"], summary
    assert report["constructor_count"] == 1 and not report.get("harness_exception"), summary
    assert not report.get("cycle_exception") and not report.get("snapshot_exception"), summary
    assert report["initial_external_scope"]["account"] == inputs["account"]
    assert not report["sdk_attempts"] and not report["wire_attempts"] and not report["network_attempts"]
    assert not report["official_encoded_orders"] and not report["cached_order_status_reads"]
    assert report["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    assert not report.get("registry")
    assert not report["cleanup"]["live_threads"] and no_external_activity == []

    if raw == "{}":
        assert report["constructor_complete"] and not report.get("constructor_exception"), summary
        assert len(report["cycles"]) == 2 and all(not cycle["result"] for cycle in report["cycles"])
        for state in (report["after_constructor"], report["after_cycle"]):
            assert state["startup_recovery_state"] == "RECOVERY_FAILED"
            assert state["native_quarantined"] and state["failsafe_block_new_entries"]
            assert not state["native_orders"] and not state["post_fill"] and not state["registry"]
        assert report["native_before"] == report["native_after_constructor"] == report["native_after_cycle"] == {}
    else:
        assert not report["constructor_complete"] and not report["cycle_attempted"], summary
        assert report["cycles"] == [] and "after_constructor" not in report
        error = report["constructor_exception"]
        assert "fetch_management_state" in error["traceback"], summary
        if raw == "{not-json":
            assert error["type"] == "JSONDecodeError", summary
        else:
            assert error["type"] == "ValueError" and error["message"] == "MANAGEMENT_STATE_NOT_OBJECT", summary

    records = report["database_before"]["position_lifecycle_transitions"]
    corrupt_record, = [record for record in records if record["transition_id"] == state_id]
    assert corrupt_record["reason"] == raw
    assert report["database_final"]["position_lifecycle_transitions"] == records
    for table in ("trade_lifecycle_trades", "trade_lifecycle_events"):
        assert original["database_final"][table] == report["database_before"][table] == report["database_final"][table]
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(read_state, (state_id,)).fetchone() == (raw,)
    assert seed.read_bytes() == seed_bytes



@pytest.mark.parametrize("stop_observation", [
    "working", "missing", "rejected", "wrong-price", "foreign-account", "foreign-client", "foreign-contract",
])
def test_official_sdk_ordinary_micro_ack_fill_pullback_stop_and_replay(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, stop_observation):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path, release=False, candidate="MICRO_PULLBACK")
    facts["paper_initial_stop_perm_id"] = 540_000_123
    if stop_observation != "working":
        facts["paper_initial_stop_observation"] = stop_observation
        ack, filled, repeated, *_ = facts["paper_cycle_steps"]
        repeated.update(name="REPLAY_WITHOUT_VERIFIED_MICRO_STOP", open_orders=[], executions=filled["executions"])
        facts["paper_cycle_steps"] = [ack, filled, repeated]
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)

    buy, stop = report["synthetic_memory_dispatches"]
    root = buy["root_id"]
    assert [row["role"] for row in report["official_encoded_orders"]] == ["entry", "stop"]
    assert report["verified_native_volume_source"]
    assert report["registry_evaluations"] and all(row["result_count"] == 33 for row in report["registry_evaluations"])
    assert report["mutation_attempts"] == dict(place=2, modify=0, cancel=0)
    assert buy["order"]["totalQuantity"] == stop["order"]["totalQuantity"] == 1
    assert stop["contract"]["conId"] == facts["paper_memory_plan"]["con_id"]
    assert stop["order"]["account"] == facts["account"]
    assert stop["order"]["auxPrice"] == 10.60
    assert stop["order"]["parentId"] == buy["native_id"]
    assert stop["order"]["orderRef"] == "PROTECT|" + root

    ack, filled, *later = report["cycles"]
    request = ack["engine"]["native_orders"][root]["request"]
    assert request["setup_family_id"] == "MICRO_PULLBACK"
    assert not request["relationship_context"]
    assert request["stop_loss_price"] == request["invalidation_level"] == 10.60
    assert request["target_model"] == "Prior high / HOD" and request["take_profit_price"] is None
    risk, = [row for row in report["risk_evaluations"] if row["decision"]["allowed"]]
    assert risk["intent"]["entry_price"] == 10.78
    assert risk["decision"]["max_position_size"] == 1
    assert risk["decision"]["evaluated_limits"]["capital_source"] == "IBKR_ACCOUNT_CAPITAL"
    assert ack["engine"]["capital_used"] == 0 and not ack["engine"]["position_records"]
    assert filled["engine"]["position_records"][root]["filled_qty"] == 1
    assert no_external_activity == []
    if stop_observation != "working":
        repeated, = later
        assert not filled["result"] and not repeated["result"]
        assert filled["engine"]["native_quarantined"] and repeated["engine"]["native_quarantined"]
        assert not filled["engine"]["protection"][root]["protected"]
        assert not repeated["engine"]["protection"][root]["protected"]
        retained = filled["native"]["orders"][root]
        assert retained["security_id"] == facts["paper_memory_plan"]["con_id"]
        assert retained["quarantine"] == "CALLBACK_PROCESSING_UNRESOLVED"
        assert retained["cached_update_in_progress"]["filled"] == 1
        feedback, = retained["canonical_feedback"]
        assert feedback["state"] == "PENDING" and not feedback["accounting_complete"]
        assert not filled["database"]["trade_lifecycle_events"] and not repeated["database"]["trade_lifecycle_events"]
        assert filled["native"] == repeated["native"]
        assert report["cleanup"]["paper_before_resource_close"] == report["cleanup"]["paper_after_resource_close"]
        return
    protected, closed, replayed = later
    assert filled["engine"]["protection"][root]["protected"]
    assert protected["engine"]["canonical_trades"][root]["quantity_open"] == 1
    stop_key = f"{root}:stop:{stop['native_id']}"
    assert "pending_initial_stop_identity" not in protected["native"]["orders"][root]
    assert "broker_perm_id" not in protected["native"]["orders"][stop_key]
    assert closed["engine"]["canonical_trades"][root]["quantity_open"] == 0
    assert closed["engine"]["canonical_trades"][root]["quantity_closed"] == 1
    assert closed["engine"]["capital_used"] == closed["engine"]["capital_reserved"] == 0
    assert len(closed["database"]["trade_lifecycle_events"]) == 2
    assert closed["database"]["trade_lifecycle_events"] == replayed["database"]["trade_lifecycle_events"]
    assert {row["kind"] for row in report["official_decoder_callbacks"]} == {"status", "open", "execution"}


@pytest.mark.parametrize("family", ["ABCD", "MICRO_PULLBACK"])
def test_permanent_stop_identity_requires_an_abcd_parent(family):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from src.execution.execution_engine import ExecutionEngine

    account = "DU10001"
    identity = (999, 0, 1)
    client = SimpleNamespace(account_capital_scope=lambda expected: identity if expected == account else None)
    scope = (account, client, datetime.now(timezone.utc))
    engine = SimpleNamespace(_native_scope=scope, _native_callback_client=lambda: client,
        _native_position_scope_identity=identity, _paper_order_scope_fresh=ExecutionEngine._paper_order_scope_fresh)
    parent = dict(account=account, native_client_id=999, native_connection_epoch=0,
        native_account_scope_generation=1, request={"setup_family_id": family})
    stop = SimpleNamespace(order_id="72", parent_order_id="71",
        metadata=dict(perm_id=540_000_123, client_id=999, con_id=123,
                      order_ref="PROTECT|test-root", stop_price=10.35))

    ExecutionEngine._record_abcd_initial_stop_identity(engine, parent, stop, [stop], scope)

    if family == "ABCD":
        assert parent["pending_initial_stop_identity"]["perm_id"] == 540_000_123
    else:
        assert "pending_initial_stop_identity" not in parent


def test_official_sdk_ordinary_hod_reaches_entry_in_core_morning_session(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path, release=False, candidate="HOD_BREAK")
    facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)

    assert len(report["synthetic_memory_dispatches"]) == 1
    entry, = report["synthetic_memory_dispatches"]
    admission, = report["risk_evaluations"]
    artifact, = report["decision_artifacts"]
    ack, = report["cycles"]
    request = ack["native"]["orders"][entry["root_id"]]["request"]
    assert artifact["session_phase"] == "MORNING"
    assert admission["decision"]["allowed"] and request["setup_family_id"] == "HOD_BREAK"
    intent = admission["intent"]
    assert intent["entry_price"] == 10.30
    assert intent["setup_metadata"]["source_metadata"]["level_source"] == "RTH"
    assert request["stop_loss_price"] == request["invalidation_level"] == 10.20
    assert entry["order"]["totalQuantity"] == 1 and report["mutation_attempts"] == dict(place=1, modify=0, cancel=0)
    assert no_external_activity == []


@pytest.mark.parametrize("release", [False, True], ids=["ordinary", "exclusive-release"])
@pytest.mark.parametrize("stop_observation", [
    "working", "missing-perm-id", "missing", "rejected", "wrong-price", "wrong-client", "wrong-contract",
])
def test_official_sdk_ordinary_abcd_ack_later_fill_original_stop_and_replay(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity,
        release, stop_observation):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path, release=release)
    stop_working = stop_observation in {"working", "missing-perm-id"}
    if stop_observation != "missing-perm-id":
        facts["paper_initial_stop_perm_id"] = 540_000_123
    if not stop_working:
        facts["paper_initial_stop_observation"] = stop_observation
        ack, filled, repeated, *_ = facts["paper_cycle_steps"]
        repeated.update(name="REPLAY_WITHOUT_VERIFIED_STOP", open_orders=[], executions=filled["executions"])
        facts["paper_cycle_steps"] = [ack, filled, repeated]
    with monkeypatch.context() as seed_patch:
        report = _run_modern_tape(seed_patch, tmp_path, runtime_schema_template, facts)
    buy, stop = report["synthetic_memory_dispatches"]
    root = buy["root_id"]
    pending = buy["committed_before_ack"]["orders"][root]
    assert pending["allocated_native_order_id"] == str(buy["native_id"])
    assert pending["broker_order_id"] is None and pending["status"] == "DISPATCH_UNCERTAIN"
    assert [row["role"] for row in report["official_encoded_orders"]] == ["entry", "stop"]
    assert [row["method"] for row in report["sdk_attempts"]] == ["placeOrder", "placeOrder"]
    assert report["mutation_attempts"] == dict(place=2, modify=0, cancel=0)
    assert buy["order"]["totalQuantity"] == stop["order"]["totalQuantity"] == 1
    assert stop["order"]["auxPrice"] == 10.35 and stop["order"]["parentId"] == buy["native_id"]
    ack, filled, *later = report["cycles"]
    acknowledged = ack["engine"]["native_orders"][root]
    assert acknowledged["broker_order_id"] == acknowledged["allocated_native_order_id"]
    request = acknowledged["request"]
    assert request["setup_family_id"] == "ABCD" and request["stop_loss_price"] == 10.35
    assert request["take_profit_price"] is None
    assert ack["engine"]["capital_used"] == 0 and not ack["engine"]["position_records"]
    assert "pending_initial_stop_identity" not in ack["native"]["orders"][root]
    assert ack["engine"]["capital_reserved"] == (11.50 if release else 11.0)
    assert filled["engine"]["position_records"][root]["filled_qty"] == 1
    if not stop_working:
        assert not filled["result"] and not later[0]["result"]
        assert filled["engine"]["native_quarantined"] and later[0]["engine"]["native_quarantined"]
        assert not filled["engine"]["protection"][root]["protected"]
        assert "pending_initial_stop_identity" not in filled["native"]["orders"][root]
        assert all("broker_perm_id" not in order for order in filled["native"]["orders"].values())
        if stop_observation == "missing" and not release:
            _assert_unconfirmed_abcd_restart(monkeypatch, tmp_path, facts, report, root)
        assert no_external_activity == []
        return
    protected, closed, replayed = later
    assert filled["engine"]["protection"][root]["protected"]
    assert protected["engine"]["canonical_trades"][root]["quantity_open"] == 1
    for cycle in (protected, closed, replayed):
        durable_orders = cycle["native"]["orders"]
        assert "pending_initial_stop_identity" not in durable_orders[root]
        retained_stop = durable_orders[f"{root}:stop:{stop['native_id']}"]
        if stop_observation == "missing-perm-id":
            assert "broker_perm_id" not in retained_stop
        else:
            assert retained_stop["broker_perm_id"] == 540_000_123
    for cycle in (closed, replayed):
        state = cycle["engine"]
        assert state["canonical_trades"][root]["quantity_open"] == 0
        assert not state["registry"] and not state["managed_positions"]
        assert state["capital_used"] == state["capital_reserved"] == 0
    assert len(closed["database"]["trade_lifecycle_events"]) == 2
    assert closed["database"]["trade_lifecycle_events"] == replayed["database"]["trade_lifecycle_events"]
    assert {row["kind"] for row in report["official_decoder_callbacks"]} == {"status", "open", "execution"}
    assert no_external_activity == []


def _assert_unconfirmed_abcd_restart(monkeypatch, tmp_path, facts, original, root):
    import test_startup_recovery_and_stop_protection as joined

    # The broker fill was visible in the seed. Its unconfirmed stop prevented
    # canonical accounting, so the retained order still needs reconciliation.
    external = original["paper_external_steps"][-1]
    position, = external["positions"]
    assert position["position"] == 1 and not external["open_orders"]
    pending = original["native_after_cycle"]["orders"][root]
    assert pending["status"] == "DISPATCH_UNCERTAIN" and pending["filled"] == 0
    assert not original["database_final"]["trade_lifecycle_events"]

    seed = tmp_path / "official-ordinary.sqlite3"
    seed_bytes = seed.read_bytes()
    database = tmp_path / "unconfirmed-abcd.sqlite3"
    shutil.copyfile(seed, database)
    inputs = dict(now=external["now"], account=position["account"],
                  client_id=facts["paper_memory_plan"]["client_id"], positions=[position],
                  open_orders=[], cycles=2, config=facts["config"])
    inputs["cycle_scenarios"] = [dict(inputs, name="unprotected-position")]
    path = tmp_path / "unconfirmed-abcd.json"
    path.write_text(json.dumps(inputs), encoding="utf-8")
    with monkeypatch.context() as restart_patch:
        source = _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD)
        restart_patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", source)
        restarted = joined.run_native_core_cold_start(database, path, tmp_path / "unconfirmed-abcd-child")

    summary = {key: restarted.get(key) for key in ("stage", "constructor_exception", "harness_exception",
                                                    "cycle_exception", "supervisor")}
    assert restarted["constructor_complete"] and not restarted.get("harness_exception"), summary
    assert not restarted.get("cycle_exception"), summary
    scenario, = restarted["scenarios"]
    assert scenario["applied_external_facts"]["positions"] == [position]
    assert not scenario["applied_external_facts"]["open_orders"]
    assert restarted["native_before"]["orders"][root] == pending
    assert restarted["native_before"] == restarted["native_after_constructor"] == restarted["native_after_cycle"]
    assert len(restarted["cycles"]) == 2 and all(not cycle["result"] for cycle in restarted["cycles"])
    for state in (restarted["after_constructor"], *(cycle["engine"] for cycle in restarted["cycles"])):
        assert state["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
        assert state["native_quarantined"] and state["failsafe_block_new_entries"]
        assert not state["native_orders"] and not state["position_records"] and not state["post_fill"]
        assert not state["registry"] and not state["protection"]
    for table in ("position_lifecycle_transitions", "trade_lifecycle_trades", "trade_lifecycle_events"):
        assert original["database_final"][table] == restarted["database_final"][table]
    assert not restarted["sdk_attempts"] and not restarted["wire_attempts"] and not restarted["network_attempts"]
    assert not restarted["cached_order_status_reads"]
    assert restarted["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    supervisor = restarted["supervisor"]
    assert supervisor["child_pid_matched"] and supervisor["child_parent_matched"] and supervisor["reaped"], summary
    assert supervisor["returncode"] == 0 and supervisor["pipes_closed"] and not supervisor["timed_out"], summary
    assert not restarted["cleanup"]["live_threads"] and seed.read_bytes() == seed_bytes


@pytest.mark.parametrize("fault", ["missing", "wrong-id"])
def test_official_sdk_ambiguous_entry_remains_unbound_across_cold_restart(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, fault):
    import test_startup_recovery_and_stop_protection as joined

    def with_response_fault(source):
        return _replace_once(_official_child_source(source), "        official_memory_exchange = memory_place_order", """
        official_memory_exchange = memory_place_order
        from src.brokers.ibkr_live_broker import IbkrLiveBroker
        original_place_order = IbkrLiveBroker.place_order
        def incomplete_place_order(owner, request, **kwargs):
            result = original_place_order(owner, request, **kwargs)
            if facts['paper_entry_response_fault'] == 'missing':
                raise OSError('synthetic missing native handoff response')
            result.ibkr_order_id += 1
            return result
        IbkrLiveBroker.place_order = incomplete_place_order
""")

    with monkeypatch.context() as seed_patch:
        facts = _ordinary_facts(reassessment, seed_patch, tmp_path)
        facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
        facts["paper_entry_response_fault"] = fault
        report = _run_modern_tape(
            seed_patch, tmp_path, runtime_schema_template, facts, adapt_source=with_response_fault)
    entry, = report["synthetic_memory_dispatches"]
    root = entry["root_id"]
    cycle, = report["cycles"]
    state = cycle["engine"]
    pending = state["native_orders"][root]
    assert pending["allocated_native_order_id"] == str(entry["native_id"])
    assert pending["broker_order_id"] is None and pending["status"] == "DISPATCH_UNCERTAIN"
    assert state["capital_used"] == 0 and not state["position_records"] and not state["registry"]
    assert state["native_quarantined"] is (fault == "wrong-id")
    if fault == "wrong-id":
        assert pending["unresolved_update"]["orderId"] == str(entry["native_id"] + 1)

    seed = tmp_path / "official-ordinary.sqlite3"
    seed_bytes = seed.read_bytes()
    database = tmp_path / "ambiguous-entry.sqlite3"
    shutil.copyfile(seed, database)
    contract = {key: entry["contract"][key] for key in ("symbol", "conId", "secType", "exchange", "currency")}
    order = {key: entry["order"][key] for key in (
        "account", "action", "clientId", "lmtPrice", "orderRef", "orderType", "parentId", "tif", "totalQuantity",
    )}
    inventory = {"orderId": entry["native_id"], "contract": contract, "order": order,
                 "orderState": {"status": "Submitted"}}
    cold = {"now": facts["paper_cycle_steps"][0]["now"], "account": facts["account"],
            "client_id": facts["paper_memory_plan"]["client_id"], "positions": [],
            "open_orders": [inventory], "config": facts["config"]}
    cold["cycle_scenarios"] = [dict(cold, name="working-entry"), dict(cold, name="flat", open_orders=[])]
    path = tmp_path / "ambiguous-entry-facts.json"
    path.write_text(json.dumps(cold), encoding="utf-8")
    with monkeypatch.context() as patch:
        # The new process starts in ordinary Paper without a new release window.
        patch.setenv("ROSS_PAPER_RELEASE_ENABLED", "0")
        patch.setattr(joined, "_NATIVE_CORE_COLD_START_CHILD", _official_child_source(joined._NATIVE_CORE_COLD_START_CHILD))
        restarted = joined.run_native_core_cold_start(database, path, tmp_path / "ambiguous-entry-child")

    summary = {key: restarted.get(key) for key in (
        "stage", "constructor_exception", "harness_exception", "cycle_exception", "supervisor",
    )}
    assert restarted["constructor_complete"] and restarted["constructor_count"] == 1, summary
    assert not restarted.get("harness_exception") and not restarted.get("cycle_exception"), summary
    assert restarted["native_before"]["orders"][root] == pending
    assert restarted["native_before"] == restarted["native_after_constructor"] == restarted["native_after_cycle"]
    assert [row["applied_external_facts"]["open_orders"] for row in restarted["scenarios"]] == [[inventory], []]
    assert len(restarted["cycles"]) == 4 and all(not item["result"] for item in restarted["cycles"])
    for observed in (restarted["after_constructor"], *(item["engine"] for item in restarted["cycles"])):
        assert observed["startup_recovery_state"] == "RECOVERY_FAILED"
        assert observed["startup_recovery_result"]["reason"] == "NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED"
        assert observed["native_quarantined"] and observed["failsafe_block_new_entries"]
        assert not observed["native_orders"] and not observed["position_records"] and not observed["registry"]
        assert observed["capital_used"] == observed["capital_reserved"] == 0
        assert not observed["capital_reservations"] and not observed["allocation_reservations"]
    for table in ("position_lifecycle_transitions", "trade_lifecycle_trades", "trade_lifecycle_events"):
        assert report["database_final"][table] == restarted["database_final"][table]
    assert not restarted["sdk_attempts"] and not restarted["wire_attempts"] and not restarted["network_attempts"]
    assert not restarted["cached_order_status_reads"]
    assert restarted["mutation_attempts"] == dict(place=0, modify=0, cancel=0)
    supervisor = restarted["supervisor"]
    assert supervisor["child_pid_matched"] and supervisor["child_parent_matched"] and supervisor["reaped"], summary
    assert supervisor["returncode"] == 0 and supervisor["pipes_closed"] and not supervisor["timed_out"], summary
    assert seed.read_bytes() == seed_bytes
    assert no_external_activity == []


@pytest.mark.parametrize("valid", [True, False], ids=["last-encodable", "sdk-unset-sentinel"])
def test_official_sdk_native_order_allocation_boundary(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, valid):
    from ibapi.common import UNSET_INTEGER

    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
    allocated = UNSET_INTEGER - 1 if valid else UNSET_INTEGER
    facts["paper_entry_allocation_boundary"] = allocated

    def with_native_allocation(source):
        return _replace_once(
            _official_child_source(source), "        official_memory_exchange = memory_place_order",
            "        official_memory_exchange = memory_place_order\n"
            "        client.reserve_order_id = lambda: facts['paper_entry_allocation_boundary']",
        )

    report = _run_modern_tape(
        monkeypatch, tmp_path, runtime_schema_template, facts, adapt_source=with_native_allocation)
    cycle, = report["cycles"]
    state = cycle["engine"]
    if valid:
        entry, = report["synthetic_memory_dispatches"]
        assert entry["native_id"] == allocated
        retained = entry["committed_before_ack"]["orders"][entry["root_id"]]
        assert retained["allocated_native_order_id"] == str(allocated)
        assert retained["broker_order_id"] is None
    else:
        assert report["sdk_attempts"] == report["official_encoded_orders"] == []
        assert not any(row["mutation"] for row in report["wire_attempts"])
        assert state["native_state"] is None and state["native_orders"] == {}
        assert report["native_after_cycle"] is None
    assert not state["position_records"] and not state["registry"] and no_external_activity == []


@pytest.mark.parametrize("delivery", ["matched", "mismatched", "late-mismatch"])
def test_official_sdk_binds_protective_fill_to_durable_permanent_id(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, delivery):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    facts["paper_initial_stop_perm_id"] = 540_000_123
    facts["paper_stop_status_first"] = delivery == "late-mismatch"
    for step in facts["paper_cycle_steps"][3:]:
        step["executions"][0]["execution"]["permId"] = 540_000_123 if delivery == "matched" else 540_000_124
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)
    entry, stop = report["synthetic_memory_dispatches"]
    root = entry["root_id"]
    ack, _, protected, closed, replayed = report["cycles"]
    stop_key = f"{root}:stop:{stop['native_id']}"
    assert not ack["database"]["trade_lifecycle_events"]
    assert protected["native"]["orders"][stop_key]["broker_perm_id"] == 540_000_123
    assert report["mutation_attempts"] == dict(place=2, modify=0, cancel=0)

    events = replayed["database"]["trade_lifecycle_events"]
    assert closed["database"]["trade_lifecycle_events"] == events
    if delivery == "matched":
        entry_event, stop_event = events
        assert entry_event["event_type"] == "ENTRY_FILL" and stop_event["event_type"] == "STOP_EXIT"
        assert json.loads(stop_event["payload_json"])["broker_perm_id"] == 540_000_123
        assert replayed["engine"]["canonical_trades"][root]["quantity_open"] == 0
    else:
        entry_event, = events
        assert entry_event["event_type"] == "ENTRY_FILL"
        assert replayed["engine"]["canonical_trades"][root]["quantity_open"] == 1
        if delivery == "mismatched":
            assert closed["engine"]["native_quarantined"]
            assert closed["engine"]["post_fill"][root]["filled_qty"] == 1
            assert not closed["native"]["orders"][stop_key]["filled"]
        else:
            feedback, = replayed["native"]["orders"][stop_key]["canonical_feedback"]
            assert feedback["state"] == "UNCERTAIN"
            assert "NATIVE_CANONICAL_EXECUTION_PERMANENT_ID_CONFLICT" in feedback["reason"]
    assert no_external_activity == []


@pytest.mark.parametrize("status_perm_id", [540_000_123, 0, 2**63 - 1, 540_000_124],
                         ids=["matched", "zero", "unset", "wrong"])
def test_status_first_callback_respects_retained_protective_permanent_id(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, status_perm_id):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    facts["paper_stop_status_first"] = True
    facts["paper_initial_stop_perm_id"] = 540_000_123
    facts["paper_first_stop_fill_status_perm_id"] = status_perm_id
    facts["paper_order_status_protobuf"] = True
    for step in facts["paper_cycle_steps"][3:]:
        step["executions"][0]["execution"]["permId"] = 540_000_123

    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)
    buy, stop = report["synthetic_memory_dispatches"]
    _, _, protected, status_only, execution_arrived = report["cycles"]
    root = buy["root_id"]
    stop_key = f"{root}:stop:{stop['native_id']}"
    stop_callbacks = [row for row in report["official_decoder_callbacks"]
                      if row["kind"] == "status" and row["order_id"] == stop["native_id"]]
    assert stop_callbacks and all(row["format"] == "protobuf" for row in stop_callbacks)
    assert any(not row["has_perm_id"] for row in stop_callbacks) is (status_perm_id == 2**63 - 1)
    assert protected["native"]["orders"][stop_key]["broker_perm_id"] == 540_000_123
    assert [event["event_type"] for event in status_only["database"]["trade_lifecycle_events"]] == ["ENTRY_FILL"]
    assert report["mutation_attempts"] == dict(place=2, modify=0, cancel=0)
    events = execution_arrived["database"]["trade_lifecycle_events"]
    if status_perm_id == 540_000_124:
        assert status_only["engine"]["native_quarantined"]
        assert status_only["engine"]["post_fill"][root]["filled_qty"] == 1
        assert status_only["native"]["orders"][stop_key]["filled"] == 0
        assert execution_arrived["engine"]["native_quarantined"]
        assert [event["event_type"] for event in events] == ["ENTRY_FILL"]
    else:
        assert not status_only["engine"]["native_quarantined"]
        assert [event["event_type"] for event in events] == ["ENTRY_FILL", "STOP_EXIT"]
        assert json.loads(events[1]["payload_json"])["broker_perm_id"] == 540_000_123
    assert no_external_activity == []


@pytest.mark.parametrize("facet, foreign_value", [("client_id", 777), ("parent_id", 0)])
def test_status_first_stop_fill_rejects_foreign_callback_owner(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, facet, foreign_value):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    facts["paper_stop_status_first"] = True
    facts["paper_initial_stop_perm_id"] = 540_000_123
    facts["paper_first_stop_fill_status_perm_id"] = 0
    facts[f"paper_first_stop_fill_status_{facet}"] = foreign_value
    facts["paper_order_status_protobuf"] = True
    for step in facts["paper_cycle_steps"][3:]:
        step["executions"][0]["execution"]["permId"] = 540_000_123

    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)
    entry, stop = report["synthetic_memory_dispatches"]
    root = entry["root_id"]
    stop_key = f"{root}:stop:{stop['native_id']}"
    _, _, protected, status_only, execution_arrived = report["cycles"]
    assert protected["native"]["orders"][stop_key]["broker_perm_id"] == 540_000_123
    for cycle in (status_only, execution_arrived):
        assert cycle["engine"]["post_fill"][root]["filled_qty"] == 1
        assert cycle["engine"]["native_quarantined"]
        assert cycle["native"]["orders"][stop_key]["filled"] == 0
        assert [event["event_type"] for event in cycle["database"]["trade_lifecycle_events"]] == ["ENTRY_FILL"]
    assert report["mutation_attempts"] == dict(place=2, modify=0, cancel=0)
    assert no_external_activity == []


@pytest.mark.parametrize("outcome", ["cancelled", "fill_during_cancel", "missing_terminal", "wrong_client_cancel"])
def test_official_sdk_controlled_shutdown_requires_confirmed_cancel_or_owned_protection(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, outcome):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path)
    facts["paper_pending_shutdown"] = outcome
    facts["paper_shutdown_fill"] = facts["paper_cycle_steps"][1]["executions"][0]
    facts["paper_cycle_steps"] = facts["paper_cycle_steps"][:1]
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts)
    shutdown = report["pending_shutdown"]
    entry, *protection = report["synthetic_memory_dispatches"]
    assert shutdown["cancel_calls"] == [entry["native_id"]]
    assert shutdown["disconnected"]
    assert [row["role"] for row in report["official_encoded_orders"]] == (
        ["entry", "cancel", "stop"] if outcome == "fill_during_cancel" else ["entry", "cancel"])
    assert report["mutation_attempts"] == dict(place=1, modify=0, cancel=0)  # Taken before shutdown.
    assert shutdown["official_mutation_attempts_after"] == dict(
        place=2 if outcome == "fill_during_cancel" else 1, modify=0, cancel=1)
    assert shutdown["holds"] and all(row["connected"] and not row["shutdown_finished"] for row in shutdown["holds"])
    events = shutdown["evidence"]["events"]
    complete, = [row for row in events if row["event"] == "SHUTDOWN_COMPLETE"]
    assert complete["completed"]
    resolved, = [row for row in events if row["event"] == "PAPER_RELEASE_SHUTDOWN_RESOLVED"]
    state = shutdown["after"]
    if outcome == "fill_during_cancel":
        stop, = protection
        assert stop["order"]["auxPrice"] == 10.35 and stop["order"]["parentId"] == entry["native_id"]
        assert state["canonical_trades"][entry["root_id"]]["quantity_open"] == 1
        assert state["protection"][entry["root_id"]]["protected"]
        assert resolved["gate"] == "PAPER_RELEASE_SHUTDOWN_FILL_PROTECTED"
    else:
        assert not protection and not state["registry"] and not state["post_fill"]
        assert state["capital_reserved"] == state["capital_used"] == 0
        assert resolved["gate"] == "PAPER_RELEASE_SHUTDOWN_CANCELLED_UNFILLED"
    if outcome == "missing_terminal":
        assert len(shutdown["holds"]) == 2
    if outcome == "wrong_client_cancel":
        assert any(row["receipt"]["gate"] == "PAPER_RELEASE_SHUTDOWN_CALLBACK_SCOPE_CONFLICT"
                   for row in shutdown["holds"])
    assert no_external_activity == []


@pytest.mark.parametrize("stop_observation", [
    "working", "missing", "rejected", "wrong-price", "foreign-account", "foreign-client", "foreign-contract",
])
def test_official_sdk_ordinary_hod_requires_the_owned_structural_stop(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity, stop_observation):
    _verify_owned_structural_stop(reassessment, monkeypatch, tmp_path, runtime_schema_template,
        no_external_activity, stop_observation, "HOD_BREAK", 10.30, 10.20, 10.20)


@pytest.mark.parametrize("candidate,entry_price,stop_price,invalidation", [
    ("FIRST_PULLBACK", 10.42, 10.15, 10.15),
    ("KEY_LEVEL_BREAK", 11.00, 10.88, 11.00),
], ids=["first-pullback", "key-level"])
@pytest.mark.parametrize("stop_observation", ["working", "foreign-account", "foreign-contract"])
def test_official_sdk_ordinary_first_and_key_require_the_owned_structural_stop(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity,
        stop_observation, candidate, entry_price, stop_price, invalidation):
    _verify_owned_structural_stop(reassessment, monkeypatch, tmp_path, runtime_schema_template,
        no_external_activity, stop_observation, candidate, entry_price, stop_price, invalidation)


@pytest.mark.parametrize("candidate,entry_price,stop_price,invalidation,fill_price,session_phase,objective", [
    ("OPENING_RANGE_BREAKOUT", 10.30, 9.95, 9.95, 10.42, "OPENING_0_30",
     "Continuation above the completed opening-range high."),
    ("OPENING_DRIVE", 10.60, 10.47, 10.47, 10.62, "OPENING_0_30", "Continuation of the confirmed opening drive."),
    ("CONSOLIDATION_BREAKOUT", 10.30, 10.21, 10.21, 10.43, "OPENING_0_30", "Range expansion"),
    ("FLAT_TOP_BREAKOUT", 10.20, 9.99, 9.99, 10.27, "OPENING_0_30", "Measured range expansion above flat-top resistance"),
    ("CUP_HANDLE", 10.54, 10.30, 10.30, 10.55, "OPENING_0_30",
     "Continuation above the measured cup resistance after handle confirmation."),
    ("EMA_PULLBACK", 10.50, 10.29, 10.29, 10.53, "MORNING",
     "Continuation after the confirmed pullback and reclaim of EMA support."),
    ("VWAP_PULLBACK", 10.76, 10.23, 10.23, 10.80, "MORNING",
     "Continuation after the confirmed pullback and reclaim of VWAP."),
    ("TREND_CONTINUATION_STAIR_STEP", 10.64, 10.34, 10.24, 10.68, "MORNING",
     "Continuation of the confirmed stair-step trend."),
    ("PREMARKET_HIGH_BREAK", 10.30, 10.2897, 10.30, 10.53, "OPENING_0_30",
     "HOD / next resistance extension after PMH acceptance"),
    ("BULL_FLAG", 10.79, 10.63, 10.63, 10.88, "MORNING", "Measured move"),
    ("VWAP_RECLAIM_CONTINUATION", 10.283666, 10.23, 10.23, 10.34, "MORNING", "Prior swing high"),
], ids=["orb", "opening-drive", "consolidation", "flat-top", "cup-handle", "ema", "vwap", "stair-step",
        "pmh", "bull-flag", "momentum-reclaim"])
@pytest.mark.parametrize("stop_observation", ["working", "missing", "foreign-account", "foreign-client", "foreign-contract"])
def test_official_sdk_ordinary_standalone_requires_the_owned_structural_stop(
        reassessment, monkeypatch, tmp_path, runtime_schema_template, no_external_activity,
        stop_observation, candidate, entry_price, stop_price, invalidation, fill_price, session_phase, objective):
    report = _verify_owned_structural_stop(reassessment, monkeypatch, tmp_path, runtime_schema_template,
        no_external_activity, stop_observation, candidate, entry_price, stop_price, invalidation,
        session_phase=session_phase)
    ack, filled, *_ = report["cycles"]
    entry = report["synthetic_memory_dispatches"][0]
    root = entry["root_id"]
    owner = ack["native"]["orders"][root]
    assert owner["allocated_native_order_id"] == owner["broker_order_id"] == str(entry["native_id"])
    assert owner["filled"] == 0 and not ack["engine"]["position_records"]
    assert ack["engine"]["capital_used"] == 0
    assert filled["engine"]["position_records"][root]["entry_price"] == fill_price
    assert owner["request"]["target_model"] == objective
    assert owner["request"]["take_profit_price"] is None
    if stop_observation == "working":
        closed, replayed = report["cycles"][-2:]
        assert closed["engine"]["capital_used"] == replayed["engine"]["capital_used"] == 0
        assert closed["engine"]["capital_reserved"] == replayed["engine"]["capital_reserved"] == 0


def _verify_owned_structural_stop(reassessment, monkeypatch, tmp_path, runtime_schema_template,
        no_external_activity, stop_observation, candidate, entry_price, stop_price, invalidation,
        *, session_phase="RTH_OPEN"):
    facts = _ordinary_facts(reassessment, monkeypatch, tmp_path, release=False, candidate=candidate)
    if session_phase == "RTH_OPEN":
        monkeypatch.setenv("FORCE_SESSION", "RTH_OPEN")
    else:
        monkeypatch.delenv("FORCE_SESSION", raising=False)
    facts["paper_initial_stop_perm_id"] = 540_000_123
    if stop_observation != "working":
        facts["paper_initial_stop_observation"] = stop_observation
        ack, filled, repeated, *_ = facts["paper_cycle_steps"]
        repeated.update(name="REPLAY_WITHOUT_VERIFIED_STANDALONE_STOP", open_orders=[], executions=filled["executions"])
        facts["paper_cycle_steps"] = [ack, filled, repeated]
    # Hosted Windows has exceeded the default child budget mid-cycle in these tapes.
    child_timeout = 30 if sys.platform == "win32" else None
    report = _run_modern_tape(monkeypatch, tmp_path, runtime_schema_template, facts, child_timeout=child_timeout)

    entry, stop = report["synthetic_memory_dispatches"]
    root = entry["root_id"]
    ack, filled, *later = report["cycles"]
    assert report["decision_artifacts"][0]["session_phase"] == session_phase
    request = ack["native"]["orders"][root]["request"]
    assert request["setup_family_id"] == candidate and request["invalidation_level"] == invalidation
    if candidate == "OPENING_RANGE_BREAKOUT":
        levels = report["registry_evaluations"][0]["source"]["levels"]
        opening = levels["opening_range_candles"]
        assert levels["opening_range_con_id"] == facts["paper_memory_plan"]["con_id"]
        assert len(opening) == 5
        assert max(bar["high"] for bar in opening) == entry_price
        assert min(bar["low"] for bar in opening) == stop_price
    risk = report["risk_evaluations"][0]
    assert risk["decision"]["allowed"] and risk["intent"]["entry_price"] == entry_price
    assert request["quantity"] == stop["order"]["totalQuantity"] == 1
    assert stop["contract"]["conId"] == facts["paper_memory_plan"]["con_id"]
    assert stop["order"]["account"] == facts["account"]
    assert request["stop_loss_price"] == stop["order"]["auxPrice"] == stop_price
    assert stop["order"]["parentId"] == entry["native_id"]
    assert stop["order"]["orderRef"] == "PROTECT|" + root
    assert report["mutation_attempts"] == dict(place=2, modify=0, cancel=0)
    assert filled["engine"]["position_records"][root]["filled_qty"] == 1
    assert no_external_activity == []

    retained = filled["native"]["orders"][root]
    assert retained["security_id"] == facts["paper_memory_plan"]["con_id"]
    if stop_observation != "working":
        repeated, = later
        assert not filled["result"] and filled["engine"]["native_quarantined"]
        assert not filled["engine"]["protection"][root]["protected"]
        assert retained["quarantine"] == "CALLBACK_PROCESSING_UNRESOLVED"
        assert retained["cached_update_in_progress"]["filled"] == 1
        feedback, = retained["canonical_feedback"]
        assert feedback["state"] == "PENDING" and not feedback["accounting_complete"]
        assert not filled["database"]["trade_lifecycle_events"]
        assert not repeated["result"] and repeated["native"] == filled["native"]
        assert report["cleanup"]["paper_before_resource_close"] == report["cleanup"]["paper_after_resource_close"]
        return report

    protected, closed, replayed = later
    assert filled["engine"]["protection"][root]["protected"]
    stop_key = f"{root}:stop:{stop['native_id']}"
    assert "broker_perm_id" not in protected["native"]["orders"][stop_key]
    assert protected["engine"]["canonical_trades"][root]["quantity_open"] == 1
    assert closed["engine"]["canonical_trades"][root]["quantity_open"] == 0
    events = closed["database"]["trade_lifecycle_events"]
    assert [event["event_type"] for event in events] == ["ENTRY_FILL", "STOP_EXIT"]
    assert replayed["database"]["trade_lifecycle_events"] == events
    return report
