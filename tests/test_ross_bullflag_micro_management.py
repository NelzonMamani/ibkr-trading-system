"""Synthetic offline policy contracts; no broker/Paper acceptance."""
from quote_fixtures import current_broker_quote
from dataclasses import asdict
import pytest
from src.execution.trade_management_engine import TradeManagementEngine

class MemoryStorage:
    enabled = True
    def __init__(self): self.rows = {}
    def store_management_state(self, state_id, payload):
        import json
        self.rows[state_id]=json.loads(json.dumps(payload,default=str))
    def fetch_management_state(self,state_id):
        import copy
        return copy.deepcopy(self.rows.get(state_id))

def opened(quantity=8):
    store=MemoryStorage(); manager=TradeManagementEngine(persistence_adapter=store)
    assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",child_id="c1",order_id="entry",quantity=quantity,stop=9.0)
    manager.on_relationship_order_update(relationship_id="r",order_id="entry",cumulative_quantity=quantity,average_price=10.,terminal=True,status="Filled")
    assert manager.reconcile_relationship("r",confirmed_quantity=quantity,pending_orders={},complete=True)
    return manager,store

def milestone(manager, price=12):
    position=manager.snapshot_positions()["FIXTURE"];position.current_price=price
    return manager._relationship_milestone(position)

def protected_one_share(entry_action="ENTRY"):
    from src.strategies.ross_momentum.strategy_policy import (
        BULL_FLAG_MICRO_MANAGEMENT_PROFILE,
        RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
    )
    manager,store=opened(1);plan=manager._relationship_plans["r"]
    original=plan.orders[plan.initial_order_id]
    original.update(action=entry_action,owner_effect_version=1,decision_id="decision-1",account="DU123",mode="PAPER",
        symbol=plan.symbol,side="LONG",unit_connection_epoch=3,unit_client_id=7,
        unit_initial_protection_profile=RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
        request={"client_order_id":plan.initial_order_id,"symbol":plan.symbol,"direction":"LONG",
            "quantity":1,"take_profit_price":None,"selected_stop_units":True,
            "setup_family_id":"BULL_FLAG","target_model":BULL_FLAG_MICRO_MANAGEMENT_PROFILE,
            "setup_metadata":{"occurrence":"one-share-relationship"},
            "relationship_context":{"profile":BULL_FLAG_MICRO_MANAGEMENT_PROFILE,
                "relationship_id":plan.relationship_id,"action":entry_action,"parent_id":plan.parent_id,
                "child_id":"c1","security_id":plan.security_id}})
    plan.protection_trade_id="PROTECT-r"
    child_id="PROTECT-r:STOP:0"
    protection={"action":"EXIT","requested":1,"filled":0,"notional":0.,"terminal":False,
        "status":"Submitted","broker_order_id":"72","owner_effect_version":1,
        "decision_id":"decision-1","account":"DU123","mode":"PAPER","symbol":plan.symbol,
        "side":"SELL","protection_parent_order_id":plan.initial_order_id,
        "protection_trade_id":plan.protection_trade_id,"close_role":"PROTECTION",
        "request":{"client_order_id":child_id,"symbol":plan.symbol,"direction":"SELL","quantity":1,
            "order_type":"STP","relationship_context":{"relationship_id":plan.relationship_id,
                "action":"EXIT","protective_stop_fill":True}}}
    plan.orders[child_id]=protection
    return manager,store,plan,original,child_id,protection

def test_initial_partial_is_protected_but_profit_reference_waits_for_terminal_and_reconciliation():
    manager=TradeManagementEngine()
    assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",child_id="c1",order_id="entry",quantity=4,stop=9.)
    manager.on_relationship_order_update(relationship_id="r",order_id="entry",cumulative_quantity=2,average_price=10.,terminal=False,status="PartiallyFilled")
    assert manager.snapshot_positions()["FIXTURE"].stop_loss_price==9.
    assert manager.reconcile_relationship("r",confirmed_quantity=2,pending_orders={"entry":2},complete=True)
    assert manager._relationship_plans["r"].e0 is None
    manager.on_relationship_order_update(relationship_id="r",order_id="entry",cumulative_quantity=4,average_price=10.5,terminal=True,status="Filled")
    assert manager._relationship_plans["r"].e0 is None
    assert manager.reconcile_relationship("r",confirmed_quantity=4,pending_orders={},complete=True)
    plan=manager._relationship_plans["r"]
    assert (plan.e0,plan.r0,plan.milestone_price)==(10.5,1.5,13.5)
    assert manager.snapshot_positions()["FIXTURE"].quantity==4

@pytest.mark.parametrize("quantity,expected",[(1,1),(2,1),(3,1),(7,3),(8,4)])
def test_once_only_two_r_whole_share_reduction(quantity,expected):
    manager,_=opened(quantity)
    assert milestone(manager,11.) is None
    intent=milestone(manager);assert intent.quantity==expected
    assert milestone(manager) is None
    manager.on_relationship_order_update(relationship_id="r",order_id=intent.management_action_id,cumulative_quantity=expected,average_price=12.,terminal=True,status="Filled")
    assert manager.reconcile_relationship("r",confirmed_quantity=quantity-expected,pending_orders={},complete=True)
    assert manager._relationship_plans["r"].milestone_consumed
    if quantity>1: assert milestone(manager,13.) is None


@pytest.mark.parametrize("entry_action", ["ENTRY", "REENTRY"])
def test_native_one_share_protection_does_not_suppress_existing_two_r_milestone(entry_action):
    from copy import deepcopy
    manager,store,plan,original,child_id,protection=protected_one_share(entry_action)

    intent=milestone(manager)

    assert intent is not None and intent.quantity==1 and intent.exit_type=="TARGET"
    assert intent.management_action_id==plan.milestone_order_id
    assert plan.orders[child_id] is protection and not protection["terminal"]
    repeated=milestone(manager)
    assert repeated is not None and repeated.management_action_id==child_id
    assert len(plan.orders)==2  # A pre-dispatch retry reuses, never duplicates, the stop identity.
    recovered=TradeManagementEngine(persistence_adapter=store);recovered.restore_relationship_state()
    assert recovered.reconcile_relationship("r",confirmed_quantity=1,pending_orders={},complete=True)
    restored=milestone(recovered)
    assert restored is not None and restored.management_action_id==child_id

    blocked=opened(1)[0];blocked_plan=blocked._relationship_plans["r"]
    blocked_original=blocked_plan.orders[blocked_plan.initial_order_id]
    blocked_original.update({key:deepcopy(value) for key,value in original.items()
        if key not in {"filled","notional","terminal","status"}})
    blocked_plan.protection_trade_id=plan.protection_trade_id
    malformed=deepcopy(protection);malformed["decision_id"]="foreign-decision"
    blocked_plan.orders[child_id]=malformed
    assert milestone(blocked) is None

    # Even exact-looking protection may only exempt one working child. Two
    # live sells could over-close the held share and must keep 2R blocked.
    malformed["decision_id"]="decision-1"
    duplicate_id="PROTECT-r:STOP:1"
    duplicate=deepcopy(malformed);duplicate["broker_order_id"]="73"
    duplicate["request"]["client_order_id"]=duplicate_id
    blocked_plan.orders[duplicate_id]=duplicate
    assert milestone(blocked) is None

@pytest.mark.parametrize("reason",[
    "STOP_LOSS_BREAK","MOMENTUM_WEAKNESS","NO_IMMEDIATE_FOLLOW_THROUGH","TIME_STOP",
])
def test_native_one_share_protection_reuses_child_for_existing_final_exit(reason):
    manager,_,plan,_,child_id,protection=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]

    intent=manager._emit_exit_intent(position,qty=1,rationale=reason,
        exit_type=manager._exit_type_from_reason(reason),stage="FINAL")

    assert intent is not None and intent.management_action_id==child_id
    assert intent.relationship_id==plan.relationship_id and intent.quantity==1
    assert protection["close_role"]=="PROTECTION" and not protection["terminal"]
    assert len(plan.orders)==2 and position.exit_stage=="FINAL"
    assert position.symbol in manager._pending_exit
    assert (plan.final_exit_order_id,plan.final_exit_reason)==(child_id,reason)

def test_native_one_share_unknown_exit_reason_never_claims_protective_identity():
    manager,_,plan,_,child_id,protection=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    assert manager._emit_exit_intent(position,qty=1,rationale="UNENROLLED_REASON",
        exit_type="RULE",stage="FINAL") is None
    assert protection["close_role"]=="PROTECTION" and not protection.get("unit_amendment")
    assert set(plan.orders)=={"entry",child_id}

def test_native_one_share_two_r_remains_owner_of_target_hit():
    manager,_,plan,_,child_id,protection=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    position.current_price=plan.milestone_price
    assert manager._emit_exit_intent(position,qty=1,rationale="TARGET_HIT",
        exit_type="TARGET",stage="FINAL") is None
    target=manager._relationship_milestone(position)
    assert target is not None and target.management_action_id==child_id
    assert target.rationale=="BULL_FLAG_MICRO_2R"
    assert protection["close_role"]=="PROTECTION" and not protection.get("unit_amendment")

def test_relationship_final_exit_coordinates_same_child_without_consuming_milestone():
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine
    from src.strategies.ross_momentum.strategy_policy import (
        RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE,
    )

    manager,_,plan,_,child_id,protection=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    intent=manager._emit_exit_intent(position,qty=1,rationale="MOMENTUM_WEAKNESS",
        exit_type="WEAKNESS",stage="FINAL")
    decision=NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:MOMENTUM_WEAKNESS",trader_type="MANUAL",
        allowed=True,execution_blocked=False,decision_id="mgmt-exit")
    decision.relationship_context={"relationship_id":"r","management_action_id":child_id,
        "action":"REDUCE"}
    engine=object.__new__(ExecutionEngine);engine.relationship_manager=manager
    generic=[];engine._execute_trade=lambda value:generic.append(value)
    _offline_exit_authority(engine)
    captured=[]
    def coordinate(order_id,failure,*,decision,authorization_guard):
        captured.append((order_id,failure.copy()))
        protection["close_role"]="FAILURE"
        protection["unit_amendment"]={"status":"DISPATCH_UNCERTAIN","role":"FAILURE",
            "coordination_profile":failure["profile"],"native_order_id":"72",
            "total_quantity":1,"filled_at_reservation":0}
        assert authorization_guard(datetime.now(timezone.utc))
        engine.stop_controller.is_breaker_tripped = lambda: True
        assert not authorization_guard(datetime.now(timezone.utc))
        protection["unit_amendment"]["status"]="MKT_CONFIRMED"
        return True
    engine._request_selected_unit_exit=coordinate

    result=engine.execute_trade(decision)

    assert result.attempted and result.client_order_id==child_id and result.ibkr_order_id==72
    assert result.rationale=="RELATIONSHIP_ONE_SHARE_FINAL_SAME_ID_CONFIRMED"
    assert generic==[] and captured[0][0]==plan.initial_order_id
    assert captured[0][1]["profile"]==RELATIONSHIP_ONE_SHARE_EXIT_COORDINATION_PROFILE
    assert captured[0][1]["rationale"]==decision.rationale
    before=plan.milestone_filled
    manager.on_relationship_order_update(relationship_id="r",order_id=child_id,
        cumulative_quantity=1,average_price=9.5,terminal=True,status="Filled")
    assert manager.snapshot_positions()=={} and plan.milestone_filled==before==0
    assert plan.milestone_consumed is False and intent.management_action_id==child_id

def test_target_hit_cannot_claim_failure_exit_identity():
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    manager,_,_,_,child_id,_=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    assert manager._emit_exit_intent(position,qty=1,rationale="MOMENTUM_WEAKNESS",
        exit_type="WEAKNESS",stage="FINAL") is not None
    decision=NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:TARGET_HIT",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":child_id,
            "action":"REDUCE"})
    engine=object.__new__(ExecutionEngine);engine.relationship_manager=manager
    engine._execute_trade=lambda value:pytest.fail("unexpected generic dispatch")
    engine._request_selected_unit_exit=lambda *args,**kwargs:pytest.fail("unexpected coordination")
    result=engine.execute_trade(decision)
    assert not result.attempted and result.status=="BLOCKED"

@pytest.mark.parametrize("action_id",[None,"",[],{}])
def test_pending_final_exit_with_malformed_action_id_never_routes(action_id):
    from types import SimpleNamespace as NS
    from src.config.runtime_config import RunMode
    from src.core.orchestrator import CoreOrchestrator
    from src.execution.execution_engine import ExecutionEngine

    manager,_,_,_,_,_=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    assert manager._emit_exit_intent(position,qty=1,rationale="MOMENTUM_WEAKNESS",
        exit_type="WEAKNESS",stage="FINAL") is not None
    decision=NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:MOMENTUM_WEAKNESS",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"})
    engine=object.__new__(ExecutionEngine);engine.relationship_manager=manager
    engine._native_orders={};engine._native_processing_results=set()
    engine.run_mode=RunMode.PAPER;engine._provider=None
    generic=[];engine._execute_trade=lambda value:generic.append(value)
    result=engine.execute_trade(decision)
    assert not result.attempted and result.status=="BLOCKED"
    assert result.client_order_id is None and result.relationship_context is None
    assert generic==[]

    updates=[]
    core=NS(execution_engine=engine,trade_management_engine=NS(
        _relationship_plans={},
        on_relationship_order_update=lambda **kwargs:updates.append(kwargs),
    ))
    CoreOrchestrator._apply_execution_results_to_trade_management(core,[result])
    assert engine._native_orders=={} and updates==[]

@pytest.mark.parametrize("context",[
    ["invalid"],
    {"relationship_id":"r","action":"REDUCE"},
    {"relationship_id":"r","action":"EXIT"},
    {"management_action_id":"retained-stop","action":"REDUCE"},
    {"relationship_id":[],"management_action_id":"retained-stop","action":"REDUCE"},
    {"relationship_id":{},"management_action_id":"retained-stop","action":"REDUCE"},
])
def test_final_exit_with_malformed_relationship_context_blocks(context):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);engine.relationship_manager=NS(_relationship_plans={})
    generic=[];engine._execute_trade=lambda value:generic.append(value)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:MOMENTUM_WEAKNESS",trader_type="MANUAL",
        relationship_context=context))
    assert not result.attempted and result.status=="BLOCKED"
    assert result.client_order_id is None and result.relationship_context is None
    assert generic==[]

@pytest.mark.parametrize("context",[
    {"relationship_id":"r","action":"REDUCE"},
    {"relationship_id":"r","action":"EXIT"},
    {"management_action_id":"retained-stop","action":"REDUCE"},
    {"parent_id":"p"},
    {"profile":"relationship"},
    {"security_id":"conId:123"},
])
def test_partial_final_binding_cannot_overlap_retained_stop(context):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    manager,_,_,_,_,protection=protected_one_share()
    engine=object.__new__(ExecutionEngine);engine.relationship_manager=manager
    generic=[];engine._execute_trade=lambda value:generic.append(value)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:MOMENTUM_WEAKNESS",trader_type="MANUAL",
        relationship_context=context))
    assert not result.attempted and result.status=="BLOCKED"
    assert result.client_order_id is None and result.relationship_context is None
    assert generic==[] and protection["terminal"] is False

@pytest.mark.parametrize("context",[
    {"relationship_id":"r","action":"REDUCE"},
    {"action":"REDUCE"},
    {"management_action_id":"retained-stop","action":"REDUCE"},
    {"parent_id":"p"},
    {"profile":"relationship"},
    {"security_id":"conId:123"},
])
def test_partial_target_binding_cannot_bypass_two_r_owner(context):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    manager,_,plan,_,_,protection=protected_one_share()
    manager._positions["FIXTURE"].current_price=plan.milestone_price
    engine=object.__new__(ExecutionEngine);engine.relationship_manager=manager
    generic=[];engine._execute_trade=lambda value:generic.append(value)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:TARGET_HIT",trader_type="MANUAL",
        relationship_context=context))
    assert not result.attempted and result.status=="BLOCKED"
    assert result.client_order_id is None and result.relationship_context is None
    assert generic==[] and protection["terminal"] is False

@pytest.mark.parametrize("reason",["MOMENTUM_WEAKNESS","TARGET_HIT"])
@pytest.mark.parametrize("context",[None,{}])
def test_context_free_exit_reason_preserves_generic_route(reason,context):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine)
    engine.relationship_manager=NS(_relationship_plans={})
    generic=[]
    engine._execute_trade=lambda value:generic.append(value) or NS(attempted=True)
    result=engine.execute_trade(NS(symbol="ORDINARY",direction="SELL",max_position_size=1,
        rationale=f"TRADE_MANAGEMENT:{reason}",trader_type="MANUAL",
        relationship_context=context))
    assert result.attempted and len(generic)==1

def test_persisted_final_exit_reemits_same_reason_after_restart():
    manager,store,plan,_,child_id,_=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    first=manager._emit_exit_intent(position,qty=1,rationale="MOMENTUM_WEAKNESS",
        exit_type="WEAKNESS",stage="FINAL")
    assert first is not None and plan.final_exit_order_id==child_id

    recovered=TradeManagementEngine(persistence_adapter=store)
    recovered.restore_relationship_state()
    restored_position=recovered.snapshot_positions()["FIXTURE"]
    # Persistence is not current broker truth. Recovery must remain fail-closed
    # until a complete matching snapshot re-establishes reconciliation.
    assert recovered._evaluate_exit_rules(restored_position,{}) is None
    assert recovered.reconcile_relationship(
        "r", confirmed_quantity=1, pending_orders={}, complete=True
    )
    replay=recovered._evaluate_exit_rules(restored_position,{})
    assert replay is not None
    assert replay.management_action_id==child_id
    assert replay.rationale=="MOMENTUM_WEAKNESS"
    assert recovered._relationship_plans["r"].final_exit_reason=="MOMENTUM_WEAKNESS"

def test_clean_final_reservation_reemits_original_reason_before_reason_changes():
    manager,_,plan,_,child_id,protection=protected_one_share()
    position=manager.snapshot_positions()["FIXTURE"]
    first=manager._emit_exit_intent(position,qty=1,rationale="MOMENTUM_WEAKNESS",
        exit_type="WEAKNESS",stage="FINAL")
    assert first is not None and plan.final_exit_order_id==child_id
    assert not protection.get("unit_amendment")

    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine)
    engine.relationship_manager=manager
    engine._execute_trade=lambda decision: pytest.fail("unexpected generic SELL")
    _offline_exit_authority(engine)
    attempts=[]
    def reject_before_write(order_id,failure,*,decision,authorization_guard):
        attempts.append((order_id,failure["final_reason"]))
        return False
    engine._request_selected_unit_exit=reject_before_write
    rejected=engine.execute_trade(NS(symbol=position.symbol,direction="SELL",max_position_size=1,
        rationale=f"TRADE_MANAGEMENT:{first.rationale}",trader_type="MANUAL",
        allowed=True,execution_blocked=False,decision_id="mgmt-exit",
        relationship_context={"relationship_id":"r","management_action_id":child_id,"action":"REDUCE"}))
    assert not rejected.attempted and rejected.status=="BLOCKED"
    assert attempts==[(plan.initial_order_id,first.rationale)]
    assert "unit_amendment" not in protection

    # A prior no-write execution rejection leaves the clean reservation in
    # management state. Do not let a later evaluator reason strand or silently
    # rewrite it; retry the original exact binding first.
    manager._exit_intelligence.evaluate=lambda **kwargs: pytest.fail(
        "reserved final exit must replay before reevaluation"
    )
    replay=manager._evaluate_exit_rules(position,{})
    assert replay is not None
    assert replay.management_action_id==child_id
    assert replay.rationale=="MOMENTUM_WEAKNESS"
    assert plan.final_exit_reason=="MOMENTUM_WEAKNESS"
    protection["unit_amendment"]={"status":"DISPATCH_UNCERTAIN"}
    assert manager._evaluate_exit_rules(position,{}) is None

@pytest.mark.parametrize("milestone_order_id",[None,"foreign-milestone","PROTECT-r:STOP:0"])
def test_corrupt_same_id_milestone_never_falls_through_to_generic_sell(milestone_order_id):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine
    from src.core.orchestrator import CoreOrchestrator

    engine=object.__new__(ExecutionEngine)
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=milestone_order_id,
        orders={"entry":{"request":{}},"PROTECT-r:STOP:0":{
            "action":"REDUCE","broker_order_id":"72","protection_parent_order_id":"entry"}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan},_positions={})
    generic=[]
    engine._execute_trade=lambda decision: generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":"PROTECT-r:STOP:0",
            "action":"REDUCE"}))
    assert not result.attempted and result.status=="BLOCKED"
    assert result.rejection_reason=="RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID"
    assert result.client_order_id is None
    assert result.relationship_context["coordination_preflight_blocked"] is True
    assert generic==[]
    applied=[]
    core=NS(execution_engine=NS(process_native_result=lambda *args,**kwargs:applied.append("native")),
        trade_management_engine=NS(_relationship_plans={"r":plan},
            on_relationship_order_update=lambda **kwargs:applied.append("relationship")))
    CoreOrchestrator._apply_execution_results_to_trade_management(core,[result])
    assert applied==[]
    from copy import deepcopy
    forged=deepcopy(result);forged.attempted=True
    with pytest.raises(RuntimeError,match="RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID"):
        CoreOrchestrator._apply_execution_results_to_trade_management(core,[forged])
    for filled in (0.5,-0.5,True,None):
        forged=deepcopy(result);forged.filled_quantity=filled
        with pytest.raises(RuntimeError,match="RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID"):
            CoreOrchestrator._apply_execution_results_to_trade_management(core,[forged])
    class StringSpoof:
        def __init__(self,value): self.value=value
        def __str__(self): return self.value
    class EqualitySpoof:
        def __eq__(self,other): return True
    for field,value in (
        ("status",StringSpoof("BLOCKED")),
        ("rejection_reason",StringSpoof(result.rejection_reason)),
        ("direction","BUY"),("quantity",2),("requested_quantity",2),
        ("remaining_quantity",2),("fill_status","FILLED"),
    ):
        forged=deepcopy(result);setattr(forged,field,value)
        with pytest.raises(RuntimeError,match="RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID"):
            CoreOrchestrator._apply_execution_results_to_trade_management(core,[forged])
    for field in ("direction","fill_status"):
        forged=deepcopy(result);setattr(forged,field,EqualitySpoof())
        with pytest.raises(RuntimeError,match="RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID"):
            CoreOrchestrator._apply_execution_results_to_trade_management(core,[forged])
    forged=deepcopy(result);forged.relationship_context["action"]=EqualitySpoof()
    with pytest.raises(RuntimeError,match="RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID"):
        CoreOrchestrator._apply_execution_results_to_trade_management(core,[forged])
    for relationship_id,action_id in ((["r"],"retained-stop"),("r",{"id":"retained-stop"})):
        forged=deepcopy(result)
        forged.relationship_context["relationship_id"]=relationship_id
        forged.relationship_context["management_action_id"]=action_id
        with pytest.raises(RuntimeError,match="RELATIONSHIP_COORDINATION_BLOCK_RESULT_INVALID"):
            CoreOrchestrator._apply_execution_results_to_trade_management(core,[forged])

def test_fresh_generic_milestone_still_reaches_generic_router():
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine)
    action_id="r:2R:0"
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=action_id,
        orders={"entry":{"request":{}},action_id:{"action":"REDUCE","requested":1,
            "filled":0,"notional":0.0,"terminal":False}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    expected=NS(attempted=True);calls=[]
    engine._execute_trade=lambda decision:(calls.append(decision) or expected)
    decision=NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"})
    assert engine.execute_trade(decision) is expected
    assert calls==[decision]

@pytest.mark.parametrize("rationale,direction,symbol,quantity",[
    ("TRADE_MANAGEMENT:DRIFTED_2R","SELL","FIXTURE",1),
    ("TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R","BUY","FIXTURE",1),
    ("TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R","SELL","FOREIGN",1),
    ("TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R","SELL","FIXTURE",2),
])
def test_fresh_generic_milestone_requires_exact_decision_authority(
        rationale,direction,symbol,quantity):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);action_id="r:2R:0"
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=action_id,orders={action_id:{"action":"REDUCE","requested":1,
            "filled":0,"notional":0.0,"terminal":False}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol=symbol,direction=direction,max_position_size=quantity,
        rationale=rationale,trader_type="MANUAL",relationship_context={
            "relationship_id":"r","management_action_id":action_id,"action":"REDUCE"}))
    assert not result.attempted and result.status=="BLOCKED"
    assert generic==[]

@pytest.mark.parametrize("plan",[{},"invalid",[],type("Plan",(),{"orders":{"stop":{}}})()])
def test_malformed_relationship_plan_blocks_without_raising(plan):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine)
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":"stop",
            "action":"REDUCE"}))
    assert not result.attempted and result.status=="BLOCKED"
    assert generic==[]

@pytest.mark.parametrize("extra",[{"request":{}},{"submission_uncertain_at":"2026-12-15T08:00:00+00:00"}])
def test_nonfresh_generic_milestone_shape_never_reaches_generic_router(extra):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);action_id="r:2R:0"
    owned={"action":"REDUCE","requested":1,"filled":0,"notional":0.0,"terminal":False,**extra}
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=action_id,orders={"entry":{"request":{}},action_id:owned})
    engine.relationship_manager=NS(_relationship_plans={"r":plan},_positions={})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"}))
    assert not result.attempted and result.rejection_reason=="RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID"
    assert generic==[]

def test_missing_relationship_plan_never_routes_stale_reduction():
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine)
    engine.relationship_manager=NS(_relationship_plans={})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"missing","management_action_id":"retained-stop",
            "action":"REDUCE"}))
    assert not result.attempted and result.rejection_reason=="RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID"
    assert generic==[]

@pytest.mark.parametrize("context",[
    None,[],{},
    {"action":"REDUCE","relationship_id":None,"management_action_id":"retained-stop"},
    {"action":"REDUCE","relationship_id":"","management_action_id":"retained-stop"},
    {"action":"REDUCE","relationship_id":{},"management_action_id":"retained-stop"},
    {"action":"REDUCE","relationship_id":"r","management_action_id":None},
    {"action":"REDUCE","relationship_id":"r","management_action_id":""},
    {"action":"REDUCE","relationship_id":"r","management_action_id":[]},
    {"action":"REDUCE","relationship_id":"r","management_action_id":{}},
    {"action":"REDUCE","relationship_id":"r","management_action_id":["retained-stop"]},
    {"action":"REDUCE","relationship_id":"r","management_action_id":{"id":"retained-stop"}},
    {"action":"REDUCE","relationship_id":[],"management_action_id":"retained-stop"},
    {"action":"REDUCE","relationship_id":["r"],"management_action_id":"retained-stop"},
    {"action":"REDUCE","relationship_id":{"id":"r"},"management_action_id":"retained-stop"},
    {"action":"EXIT","relationship_id":"r","management_action_id":"retained-stop"},
])
def test_invalid_two_r_binding_blocks_before_mapping_lookup(context):
    from types import SimpleNamespace as NS
    from src.config.runtime_config import RunMode
    from src.core.orchestrator import CoreOrchestrator
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);engine.relationship_manager=NS(_relationship_plans={})
    engine._native_orders={};engine._native_processing_results=set()
    engine.run_mode=RunMode.PAPER;engine._provider=None
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context=context))
    assert not result.attempted and result.status=="BLOCKED"
    assert result.rejection_reason=="RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID"
    assert result.client_order_id is None and result.relationship_context is None
    assert generic==[]

    relationship_updates=[]
    core=NS(
        execution_engine=engine,
        trade_management_engine=NS(
            _relationship_plans={},
            on_relationship_order_update=lambda **kwargs:relationship_updates.append(kwargs),
        ),
    )
    CoreOrchestrator._apply_execution_results_to_trade_management(core,[result])
    assert engine._native_orders=={}
    assert relationship_updates==[]

@pytest.mark.parametrize("context",[
    None,
    {"relationship_id":"r","action":"REDUCE"},
])
def test_ordinary_management_exit_without_action_id_preserves_generic_routing(context):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);expected=NS(attempted=True);calls=[]
    engine._execute_trade=lambda decision:(calls.append(decision) or expected)
    decision=NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:STOP_LOSS",trader_type="MANUAL",relationship_context=context)
    assert engine.execute_trade(decision) is expected
    assert calls==[decision]

def test_drifted_rationale_never_routes_retained_reduction_identity():
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);action_id="PROTECT-r:STOP:0"
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=action_id,orders={"entry":{"request":{}},action_id:{
            "action":"REDUCE","broker_order_id":"72","protection_parent_order_id":"entry"}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:DRIFTED_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"}))
    assert not result.attempted and result.status=="BLOCKED"
    assert result.rejection_reason=="RELATIONSHIP_ONE_SHARE_2R_COORDINATION_INVALID"
    assert generic==[]

def test_non_milestone_relationship_exit_row_preserves_generic_routing():
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);action_id="r:exit:1"
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=None,orders={action_id:{"action":"EXIT","requested":1,
            "filled":0,"notional":0.0,"terminal":False}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    expected=NS(attempted=True);calls=[]
    engine._execute_trade=lambda decision:(calls.append(decision) or expected)
    decision=NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:STOP_LOSS_BREAK",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"})
    assert engine.execute_trade(decision) is expected
    assert calls==[decision]

@pytest.mark.parametrize("action_id,direction,quantity,extra",[
    ("r:exit:01","SELL",1,{}),
    ("r:exit:1","BUY",1,{}),
    ("r:exit:1","SELL",2,{}),
    ("r:exit:1","SELL",1,{"request":{}}),
])
def test_malformed_reserved_final_exit_never_routes(action_id,direction,quantity,extra):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine)
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=None,orders={action_id:{"action":"EXIT","requested":1,
            "filled":0,"notional":0.0,"terminal":False,**extra}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction=direction,max_position_size=quantity,
        rationale="TRADE_MANAGEMENT:STOP_LOSS_BREAK",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"}))
    assert not result.attempted and result.status=="BLOCKED"
    assert generic==[]

@pytest.mark.parametrize("parent",[None,"invalid",[],{"request":None}])
def test_malformed_milestone_parent_blocks_before_dispatch(parent):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);action_id="PROTECT-r:STOP:0"
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=action_id,orders={"entry":parent,action_id:{"action":"REDUCE"}})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"}))
    assert not result.attempted and result.status=="BLOCKED"
    assert generic==[]

def test_nonmapping_milestone_row_blocks_before_generic_routing():
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    engine=object.__new__(ExecutionEngine);action_id="r:2R:0"
    plan=NS(relationship_id="r",symbol="FIXTURE",initial_order_id="entry",
        milestone_order_id=action_id,orders={"entry":{"request":{}},action_id:"corrupt"})
    engine.relationship_manager=NS(_relationship_plans={"r":plan})
    generic=[];engine._execute_trade=lambda decision:generic.append(decision)
    result=engine.execute_trade(NS(symbol="FIXTURE",direction="SELL",max_position_size=1,
        rationale="TRADE_MANAGEMENT:BULL_FLAG_MICRO_2R",trader_type="MANUAL",
        relationship_context={"relationship_id":"r","management_action_id":action_id,
            "action":"REDUCE"}))
    assert not result.attempted and generic==[]

def test_partial_milestone_restart_and_cancel_resume_only_unfilled_balance():
    manager,store=opened(8);intent=milestone(manager)
    manager.on_relationship_order_update(relationship_id="r",order_id=intent.management_action_id,cumulative_quantity=1,average_price=12.,terminal=False,status="PartiallyFilled")
    manager.on_relationship_order_update(relationship_id="r",order_id=intent.management_action_id,cumulative_quantity=1,average_price=12.,terminal=False,status="PartiallyFilled")
    recovered=TradeManagementEngine(persistence_adapter=store);recovered.restore_relationship_state()
    assert recovered.snapshot_positions()["FIXTURE"].quantity==7
    assert milestone(recovered) is None
    assert recovered.reconcile_relationship("r",confirmed_quantity=7,pending_orders={intent.management_action_id:3},complete=True)
    assert milestone(recovered) is None
    recovered.on_relationship_order_update(relationship_id="r",order_id=intent.management_action_id,cumulative_quantity=1,average_price=12.,terminal=True,status="Cancelled")
    assert recovered.reconcile_relationship("r",confirmed_quantity=7,pending_orders={},complete=True)
    remaining=milestone(recovered);assert remaining.quantity==3

@pytest.mark.parametrize("quantity,expected",[(1,0),(3,0),(4,1),(7,1),(8,2)])
def test_add_uses_floor_and_preserves_pending_reservations(quantity,expected):
    manager,_=opened(quantity)
    assert manager.relationship_add_quantity("r",price=10.5,warning=False,parent_valid=True,child_id="fresh")==expected
    assert manager.relationship_add_quantity("r",price=9.9,warning=False,parent_valid=True,child_id="fresh")==0
    assert manager.relationship_add_quantity("r",price=10.5,warning=True,parent_valid=True,child_id="fresh")==0
    assert manager.relationship_add_quantity("r",price=10.5,warning=False,parent_valid=True,child_id="c1")==0

def test_add_and_trailing_never_rebase_frozen_milestone():
    manager,_=opened(8);plan=manager._relationship_plans["r"]
    assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",child_id="c2",order_id="add",quantity=2,stop=9.5,action="ADD")
    assert manager.relationship_add_quantity("r",price=11.,warning=False,parent_valid=True,child_id="c3")==0
    manager.on_relationship_order_update(relationship_id="r",order_id="add",cumulative_quantity=2,average_price=11.,terminal=True,status="Filled")
    position=manager.snapshot_positions()["FIXTURE"];position.current_price=11.5
    manager._apply_authorized_stop_update(position,proposed_stop_price=10.,reason="fixture")
    assert (plan.e0,plan.r0,plan.milestone_price)==(10.,1.,12.)
    assert position.quantity==10
    assert plan.add_count==1

def test_nonpositive_original_risk_never_creates_milestone():
    manager=TradeManagementEngine()
    manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",child_id="c",order_id="entry",quantity=1,stop=10.)
    manager.on_relationship_order_update(relationship_id="r",order_id="entry",cumulative_quantity=1,average_price=10.,terminal=True,status="Filled")
    manager.reconcile_relationship("r",confirmed_quantity=1,pending_orders={},complete=True)
    assert manager._relationship_plans["r"].paused
    assert manager._relationship_plans["r"].milestone_price is None


def test_real_registry_child_trigger_to_production_intent(monkeypatch, tmp_path):
    from dataclasses import replace
    from datetime import datetime, timezone, timedelta
    from test_pr1082_trigger_to_intent_terminal_semantics import _base_strategy, _candles, _watchlist_row, _snapshot
    from test_bull_flag_pipeline_end_to_end import _inputs
    from test_ross_pr1029_pattern_detection_certification import _micro_rows
    from src.strategies.ross_momentum.patterns import pattern_trace
    from src.strategies.ross_momentum.patterns.pattern_registry import RossPatternRegistry
    from src.setup_engine.setup_families.bull_flag import BullFlagPattern
    from src.config.config_resolver import set_config_overrides
    from src.config.runtime_config import RunMode
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None): return cls(2026,9,16,14,35,30,tzinfo=timezone.utc)
    monkeypatch.setattr(pattern_trace,"datetime",Clock)
    set_config_overrides({"RUN_MODE":"READ_ONLY","RUN_MODE_EFFECTIVE":"READ_ONLY","EXECUTION_ENABLED":False})
    try:
        strategy=_base_strategy(monkeypatch,tmp_path,state="ready")
        manager=TradeManagementEngine(persistence_adapter=MemoryStorage())
        strategy.relationship_manager=manager
        registry=RossPatternRegistry();registry._patterns=[BullFlagPattern()];strategy._pattern_registry=registry
        primary_rows=[(10,10.02,9.98,10,1000)]*42+[(c.open,c.high,c.low,c.close,c.volume) for c in _inputs().candles[:-1]]
        end=datetime(2026,9,16,14,35,tzinfo=timezone.utc)
        primary=[replace(c,timestamp=c.timestamp-timedelta(minutes=1)) for c in _candles(primary_rows,end=end)]
        micro=[tuple(v+.55 if i<4 else v for i,v in enumerate(row)) for row in _micro_rows()]
        fast=_candles([(10.55,10.57,10.53,10.55,500)]*25+micro,step_seconds=10,end=end)
        fast=[replace(c,timestamp=c.timestamp+timedelta(seconds=10)) for c in fast]
        streams={"1m":primary,"5m":_candles(primary_rows,step_seconds=300,end=end),"10s":fast}
        monkeypatch.setattr(pattern_trace,"get_intraday_bars",lambda *,timeframe="1m",**kw:streams[timeframe])
        row={**_watchlist_row(),"conId":123,"gap_pct":9.2,"last_price":10.92,"bid":10.91,"ask":10.93}
        snapshot=replace(_snapshot(),last=10.92,bid=10.91,ask=10.93)
        args=dict(watchlist=[row],snapshots={"UPC":snapshot},session_label="RTH_OPEN",session_phase="RTH_OPEN",timestamp_utc="child-route",mode=RunMode.READ_ONLY)
        intents=strategy.process_watchlist(**args)
        assert len(intents)==1, strategy.last_symbol_terminal_outcomes
        intent=intents[0]
        assert intent.gap_percent == 9.2
        assert intent.target_model=="BULL_FLAG_MICRO_2R_V1"
        assert intent.relationship_context["security_id"]=="conId:123"
        assert intent.relationship_context["action"]=="ENTRY"
        assert intent.execution_refinement_mode=="FAST_MICRO_PULLBACK"
        assert intent.stop_loss_price>intent.relationship_context["parent_invalidation"]
        assert strategy.process_watchlist(**args)==[]
        # Continue the actual produced intent through the canonical risk authority.
        from src.core.intent import build_decision_artifact
        from src.risk.risk_engine import RiskEngine
        artifact=build_decision_artifact(strategy_name=strategy.name,run_mode="SIM",session_phase="RTH_OPEN",
            intents=[intent],source="offline-production-route",created_at=end.isoformat())
        intent.decision_id=artifact.decision_id
        set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","EXECUTION_ENABLED":True,
            "EXECUTION_ENABLED_EFFECTIVE":True,"IBKR_READONLY":False})
        risk=RiskEngine();risk.relationship_manager=manager
        decision=risk.evaluate_trade_intent(intent)
        assert decision.allowed, (decision.reason_code,decision.rationale)
        assert decision.max_position_size==1
        assert decision.relationship_context==intent.relationship_context
        # PAPER is only an in-memory provider label here; no IBKR adapter/client.
        from src.execution.execution_engine import ExecutionEngine
        from src.execution.execution_providers import PaperExecutionProvider
        from src.core.orchestrator import CoreOrchestrator
        from types import SimpleNamespace
        class FixedPrice:
            def price_for(self,*args): return 10.92
            def get_price(self,*args): return 10.92
        set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","EXECUTION_ENABLED":True,
            "EXECUTION_ENABLED_EFFECTIVE":True,"IBKR_READONLY_ENABLED":False})
        engine=ExecutionEngine(price_feed=FixedPrice())
        assert isinstance(engine.provider,PaperExecutionProvider)
        engine.relationship_manager=manager
        result=engine.execute_trade(decision)
        assert result.filled_quantity==1, (result.status,result.rationale)
        CoreOrchestrator._apply_execution_results_to_trade_management(SimpleNamespace(trade_management_engine=manager),[result])
        plan=manager._relationship_plans[intent.relationship_context["relationship_id"]]
        assert plan.orders[plan.initial_order_id]["request"]["selected_stop_units"] is False
        sim_harness=SimpleNamespace(run_mode=__import__('src.config.runtime_config',fromlist=['RunMode']).RunMode.SIM,
            trade_management_engine=manager,trade_registry=engine.trade_registry,execution_engine=engine)
        CoreOrchestrator._resolve_position_truth_cycle(sim_harness,as_of=end)
        assert plan.reconciled
        assert not plan.orders[plan.initial_order_id]["request"]["selected_stop_units"]
        assert plan.e0==pytest.approx(float(result.average_fill_price or result.entry_price))
        assert plan.original_stop==intent.stop_loss_price
        protection=engine.post_fill_lifecycle.get_trade(plan.initial_order_id)
        assert protection.stop.trigger_price==intent.stop_loss_price
        assert protection.stop.quantity==1
        assert protection.target is None

        # A genuinely later Micro child cannot become an ADD while the
        # one-share relationship is still open; the rejected child also must
        # remain available for reconsideration after authoritative flat truth.
        streams["10s"]=[replace(c,timestamp=c.timestamp+timedelta(seconds=10))
            for c in streams["10s"]]
        assert strategy.process_watchlist(**args)==[]
        parent=next(p for p in manager._parents.values()
            if p["parent_id"]==intent.relationship_context["parent_id"])
        assert parent["consumed_children"]==[intent.relationship_context["child_id"]]

        # Close the first owned relationship through the actual management ->
        # execution handoff before presenting a genuinely later Micro child.
        # This is still the deterministic in-memory PAPER provider above: no
        # broker adapter or connection exists in this fixture.
        initial_relationship_id=intent.relationship_context["relationship_id"]
        exit_intent=manager._emit_exit_intent(manager.snapshot_positions()[intent.symbol],qty=1,
            rationale="STOP_LOSS_BREAK",exit_type="STOP",stage="FINAL")
        exit_results=engine.execute([exit_intent])
        assert len(exit_results)==1 and exit_results[0].filled_quantity==0
        # The deterministic provider has no second-tick liquidity. Model the
        # later owned callback at the engine's normal accounting boundary.
        from src.brokers.base_broker import BrokerOrderRequest
        from src.models.execution_result import ExecutionResult
        exit_context={"relationship_id":initial_relationship_id,
            "management_action_id":exit_intent.management_action_id,"action":"REDUCE"}
        exit_request=BrokerOrderRequest(client_order_id=exit_intent.management_action_id,
            symbol=intent.symbol,direction="SELL",quantity=1,order_type="MKT",
            trader_type="MANUAL",strategy_name="TRADE_MANAGEMENT",
            stop_loss_price=None,relationship_context=exit_context)
        exit_fill=ExecutionResult(symbol=intent.symbol,trader_type="MANUAL",attempted=True,
            status="Filled",rationale="offline later owned exit callback",filled_quantity=1,
            remaining_quantity=0,average_fill_price=10.80)
        engine._record_fill_and_position(exit_request,exit_fill)
        CoreOrchestrator._apply_execution_results_to_trade_management(
            SimpleNamespace(trade_management_engine=manager),[exit_fill])
        engine.refresh_relationship_order_snapshot()
        manager.reconcile_broker_snapshot(positions={},open_orders=[],complete=True,
            as_of=end+timedelta(seconds=10),orders_as_of=end+timedelta(seconds=10))
        assert manager._relationship_plans[initial_relationship_id].reconciled
        assert manager.snapshot_positions()=={}
        assert engine.trade_registry.snapshot()==[]

        # Preserve the same completed Bull parent and independently measured
        # later Micro child. The relationship owner must now derive the fresh
        # child identity and classify it as REENTRY only after flat truth.
        reentries=strategy.process_watchlist(**args)
        assert len(reentries)==1, strategy.last_symbol_terminal_outcomes
        reentry=reentries[0]
        assert reentry.relationship_context["action"]=="REENTRY"
        assert reentry.relationship_context["relationship_id"]!=initial_relationship_id
        assert reentry.relationship_context["child_id"]!=intent.relationship_context["child_id"]

        # Reuse the canonical risk and execution owners. Waiting past the
        # configured tick cooldown is explicit; it is not a test bypass.
        reentry.tick=int(intent.tick or 0)+risk.ross_overlay.cooldown_ticks+1
        reentry_artifact=build_decision_artifact(strategy_name=strategy.name,run_mode="SIM",
            session_phase="RTH_OPEN",intents=[reentry],source="offline-production-reentry",
            created_at=end.isoformat())
        reentry.decision_id=reentry_artifact.decision_id
        reentry_decision=risk.evaluate_trade_intent(reentry)
        assert reentry_decision.allowed, (reentry_decision.reason_code,reentry_decision.rationale)
        assert reentry_decision.max_position_size==1
        reentry_result=engine.execute_trade(reentry_decision)
        assert reentry_result.filled_quantity==1, (reentry_result.status,reentry_result.rationale)
        CoreOrchestrator._apply_execution_results_to_trade_management(
            SimpleNamespace(trade_management_engine=manager),[reentry_result])
        CoreOrchestrator._resolve_position_truth_cycle(sim_harness,as_of=end+timedelta(seconds=10))
        reentry_plan=manager._relationship_plans[reentry.relationship_context["relationship_id"]]
        assert reentry_plan.reconciled and reentry_plan.entry_terminal
        assert not reentry_plan.orders[reentry_plan.initial_order_id]["request"]["selected_stop_units"]
        assert reentry_plan.original_stop==reentry.stop_loss_price
        reentry_protection=engine.post_fill_lifecycle.get_trade(reentry_plan.initial_order_id)
        assert reentry_protection.filled_qty==reentry_protection.stop.quantity==1
        assert reentry_protection.stop.trigger_price==reentry.stop_loss_price
        assert reentry_protection.target is None


    finally: set_config_overrides(None)


def composed_inputs():
    from dataclasses import replace
    from datetime import datetime,timezone,timedelta
    from test_bull_flag_pipeline_end_to_end import _inputs
    from test_ross_pr1029_pattern_detection_certification import _micro_rows
    from src.strategies.common.candles.candle_types import Candle
    base=_inputs();start=datetime(2026,9,16,14,27,tzinfo=timezone.utc)
    primary=[replace(c,timestamp=start+timedelta(minutes=i)) for i,c in enumerate(base.candles[:-1])]
    fast=[]
    for i,row in enumerate(_micro_rows()):
        o,h,l,c,v=row;fast.append(Candle(open=o+.55,high=h+.55,low=l+.55,close=c+.55,volume=v,
            timestamp=start+timedelta(minutes=8,seconds=i*10)))
    return replace(base,candles=primary,session_label="RTH_OPEN",timeframe_candles={"1m":primary,"10s":fast},
        timeframe_provenance={"1m":"PRESENT","10s":"PRESENT"}),start+timedelta(minutes=9)

@pytest.mark.parametrize("case",["missing_child","stale_child","missing_clock","unknown_session","missing_rvol","unclosed_child"])
def test_relationship_missing_inputs_cannot_create_child(case):
    from dataclasses import replace
    from datetime import timedelta
    from src.setup_engine.setup_families.bull_flag import BullFlagPattern
    inputs,now=composed_inputs()
    if case=="missing_child": inputs=replace(inputs,timeframe_candles={"1m":inputs.candles})
    if case=="stale_child": inputs=replace(inputs,timeframe_provenance={"1m":"PRESENT","10s":"STALE"})
    if case=="missing_clock": inputs=replace(inputs,candles=[replace(c,timestamp=None) for c in inputs.candles])
    if case=="unknown_session": inputs=replace(inputs,session_label="UNKNOWN")
    if case=="missing_rvol": inputs=replace(inputs,liquidity_context=replace(inputs.liquidity_context,rvol=None))
    if case=="unclosed_child":
        inputs=replace(inputs,timeframe_candles={**inputs.timeframe_candles,"10s":[replace(c,timestamp=c.timestamp+timedelta(hours=1)) for c in inputs.timeframe_candles["10s"]]})
    result=TradeManagementEngine().compose_bull_flag(BullFlagPattern(),inputs,security_id="conId:1",now=now)
    assert not result.detected


def test_parent_invalidation_cross_security_and_timezone_independence(monkeypatch):
    from dataclasses import replace
    from src.setup_engine.setup_families.bull_flag import BullFlagPattern
    inputs,now=composed_inputs();manager=TradeManagementEngine();pattern=BullFlagPattern()
    monkeypatch.setenv("TZ","Pacific/Auckland")
    a=manager.compose_bull_flag(pattern,inputs,security_id="conId:1",now=now)
    monkeypatch.setenv("TZ","America/New_York")
    b=manager.compose_bull_flag(pattern,inputs,security_id="conId:1",now=now)
    other=manager.compose_bull_flag(pattern,replace(inputs,symbol="OTHER"),security_id="conId:2",now=now)
    assert a==b and a.detected and other.detected
    assert a.setup_metadata["relationship"]["parent_id"]!=other.setup_metadata["relationship"]["parent_id"]
    broken=replace(inputs,candles=inputs.candles[:-1]+[replace(inputs.candles[-1],low=9.0)])
    assert not manager.compose_bull_flag(pattern,broken,security_id="conId:1",now=now).detected
    assert manager.compose_bull_flag(pattern,replace(inputs,symbol="OTHER"),security_id="conId:2",now=now).detected


def test_parent_armed_without_child_and_no_duplicate_after_restart():
    from dataclasses import replace
    from src.setup_engine.setup_families.bull_flag import BullFlagPattern
    inputs,now=composed_inputs();store=MemoryStorage();manager=TradeManagementEngine(persistence_adapter=store)
    missing=replace(inputs,timeframe_candles={"1m":inputs.candles})
    assert not manager.compose_bull_flag(BullFlagPattern(),missing,security_id="conId:1",now=now).detected
    assert list(manager._parents.values())[0]["state"]=="ARMED"
    found=manager.compose_bull_flag(BullFlagPattern(),inputs,security_id="conId:1",now=now)
    from types import SimpleNamespace
    context=found.setup_metadata["relationship"]
    intent=SimpleNamespace(symbol=inputs.symbol,entry_price=found.trigger_level,quantity=1)
    assert manager.prepare_relationship_intent(intent,context)
    restored=TradeManagementEngine(persistence_adapter=store);restored.restore_relationship_state()
    assert not restored.compose_bull_flag(BullFlagPattern(),inputs,security_id="conId:1",now=now).detected


def test_three_logical_adds_and_one_share_aggregate_cap():
    from types import SimpleNamespace
    manager,_=opened(8)
    for i in range(3):
        assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",child_id=f"add{i}",order_id=f"add{i}",quantity=2,stop=9.,action="ADD")
        manager.on_relationship_order_update(relationship_id="r",order_id=f"add{i}",cumulative_quantity=2,average_price=11.,terminal=True,status="Filled")
        assert manager.reconcile_relationship("r",confirmed_quantity=10+2*i,pending_orders={},complete=True)
    assert manager.relationship_add_quantity("r",price=12.,warning=False,parent_valid=True,child_id="fourth")==0
    one,_=opened(1)
    intent=SimpleNamespace(symbol="FIXTURE",entry_price=11.,quantity=1,relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","action":"ADD","relationship_id":"r","child_id":"new"})
    assert one.risk_quantity(intent,quantity_cap=1,value_cap=160.)==0


def test_failure_exit_before_milestone_and_no_default_one_r_partial():
    manager,_=opened(8);p=manager.snapshot_positions()["FIXTURE"]
    p.current_price=11.
    assert manager._evaluate_exit_rules(p,{"current_price":11.,"continuation":True}) is None
    p.current_price=8.9
    exit_intent=manager._evaluate_exit_rules(p,{"current_price":8.9})
    assert exit_intent.quantity==8
    assert exit_intent.relationship_id=="r"
    assert not manager._relationship_plans["r"].milestone_consumed


def test_actual_sqlite_state_survives_new_run_without_operational_storage(tmp_path):
    from src.storage.storage_engine import StorageEngine
    from src.storage.sqlite_store import SQLiteStore
    from datetime import datetime,timezone
    store=SQLiteStore(str(tmp_path/"isolated.sqlite3"));store.initialize_schema()
    # Real schema/foreign-key and StorageEngine methods, isolated fixture runs.
    store.connection.execute("INSERT INTO runs(run_id) VALUES (?)",("run-one",));store.connection.commit()
    adapter=StorageEngine.__new__(StorageEngine);adapter.enabled=True;adapter.backend="sqlite";adapter._store=store;adapter.run_id="run-one"
    manager=TradeManagementEngine(persistence_adapter=adapter)
    assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",child_id="child",order_id="entry",quantity=1,stop=9.)
    store.close()
    store=SQLiteStore(str(tmp_path/"isolated.sqlite3"));adapter._store=store;adapter.run_id="run-two"
    recovered=TradeManagementEngine(persistence_adapter=adapter);recovered.restore_relationship_state()
    assert recovered._relationship_plans["r"].consumed_children==["child"]
    assert recovered._relationship_plans["r"].reconciled is False
    store.close()


def test_selected_protection_resizes_without_replacement_or_reset():
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from test_post_fill_lifecycle_engine_v1 import _ProviderStub
    provider=_ProviderStub();life=PostFillLifecycleEngine("PAPER",execution_provider=provider)
    life.activate_trade_management_after_fill(trade_id="entry",symbol="FIXTURE",side="LONG",filled_qty=1,
        avg_fill_price=10.,strategy_id="RossMomentumStrategyV1",stop_loss_price=9.,preserve_selected_protection=True)
    assert life.update_selected_exposure(trade_id="entry",filled_qty=3,avg_fill_price=10.2)["success"]
    assert len(provider.stop_calls)==1 and len(provider.modify_calls)==1
    assert provider.modify_calls[0]["quantity"]==3
    assert life.get_trade("entry").stop.trigger_price==9.
    provider.fail_stop_modifications=True
    assert not life.update_selected_exposure(trade_id="entry",filled_qty=4,avg_fill_price=10.3)["success"]
    assert life.get_trade("entry").filled_qty==4
    assert life.get_trade("entry").stop.quantity==3


def test_failure_preempts_pending_milestone_only_after_terminal_reconciliation():
    from src.strategies.ross_momentum.exit_intelligence import ExitDecision
    manager,_=opened(8);intent=milestone(manager);plan=manager._relationship_plans["r"]
    order=plan.orders[intent.management_action_id];order["broker_order_id"]="offline-reduce"
    calls=[];manager._cancel_order_callback=lambda **kw: calls.append(kw)
    position=manager.snapshot_positions()["FIXTURE"]
    decision=ExitDecision(action="EXIT_MARKET",reason="STOP_LOSS_BREAK")
    assert manager._apply_exit_decision(position,decision) is None
    assert manager._apply_exit_decision(position,decision) is None
    assert calls==[{"broker_order_id":"offline-reduce"}]
    manager.on_relationship_order_update(relationship_id="r",order_id=intent.management_action_id,
        cumulative_quantity=1,average_price=12.,terminal=True,status="Cancelled")
    assert manager._apply_exit_decision(position,decision) is None
    assert manager.reconcile_relationship("r",confirmed_quantity=7,pending_orders={},complete=True)
    exit_intent=manager._apply_exit_decision(position,decision)
    assert exit_intent.quantity==7 and exit_intent.exit_type=="STOP"
    assert plan.milestone_filled==1 and not plan.milestone_consumed


@pytest.mark.parametrize("con_id,accepted",[(None,False),(999,False),("123",False),(123,True)])
def test_restored_plan_requires_matching_security_in_existing_snapshot(con_id,accepted):
    from datetime import datetime,timezone
    manager,store=opened(2)
    restored=TradeManagementEngine(persistence_adapter=store);restored.restore_relationship_state()
    restored.reconcile_broker_snapshot(positions={"FIXTURE":{"quantity":2,"con_id":con_id}},
        open_orders=[],complete=True,as_of=datetime(2026,9,16,tzinfo=timezone.utc))
    assert restored._relationship_plans["r"].reconciled is accepted


def test_rejected_stop_modification_preserves_installed_price():
    from test_post_fill_lifecycle_engine_v1 import _ProviderStub
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    provider=_ProviderStub();life=PostFillLifecycleEngine("PAPER",execution_provider=provider)
    life.activate_trade_management_after_fill(trade_id="entry",symbol="FIXTURE",side="LONG",filled_qty=1,
        avg_fill_price=10.,strategy_id="RossMomentumStrategyV1",stop_loss_price=9.,preserve_selected_protection=True)
    provider.modify_stop_order=lambda **kw: {"status":"Rejected"}
    assert not life.replace_stop(trade_id="entry",requested_by_strategy="RossMomentumStrategyV1",new_stop_price=9.5)["allowed"]
    assert life.get_trade("entry").stop.trigger_price==9.


def test_cached_late_fills_resize_one_stop_and_one_registry_position(monkeypatch):
    from types import SimpleNamespace
    from src.execution.execution_engine import ExecutionEngine
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from src.core.active_trade_registry import ActiveTradeRegistry
    from src.core.orchestrator import CoreOrchestrator
    from src.brokers.base_broker import BrokerOrderRequest
    from src.config.runtime_config import RunMode
    from test_post_fill_lifecycle_engine_v1 import _ProviderStub
    manager=TradeManagementEngine(persistence_adapter=MemoryStorage())
    manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",
        parent_id="p",child_id="c",order_id="entry",quantity=5,stop=9.)
    context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r","action":"ENTRY"}
    request=BrokerOrderRequest(client_order_id="entry",symbol="FIXTURE",direction="LONG",quantity=5,
        order_type="MKT",trader_type="SCALPER",strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,relationship_context=context)
    plan=manager._relationship_plans["r"];plan.orders["entry"].update(request=asdict(request),broker_order_id="17")
    provider=_ProviderStub();facts={"status":"Submitted","filled":1,"remaining":4,"avgFillPrice":10.}
    provider.cached_order_update=lambda order_id: dict(facts) if str(order_id)=="17" else {}
    engine=ExecutionEngine.__new__(ExecutionEngine)
    engine._native_orders={};engine._native_quarantined=False;engine._native_loaded=False
    engine.relationship_manager=manager;engine._provider=provider;engine.run_mode=RunMode.PAPER
    engine.post_fill_lifecycle=PostFillLifecycleEngine("PAPER",execution_provider=provider)
    engine.trade_registry=ActiveTradeRegistry();engine.position_records={};engine._failsafe_block_new_entries=False
    engine._convert_strategy_allocation_for_fill=lambda *a,**kw: None
    engine._convert_capital_for_fill=lambda *a,**kw: None
    engine._capital_decisions_by_order_id={}
    engine._strategy_allocation_decisions_by_order_id={}
    engine._record_order_stage=lambda *a,**kw: None
    engine._execution_log=lambda *a,**kw: None
    harness=SimpleNamespace(trade_management_engine=manager)
    def confirm_resize():
        # Synthetic broker confirmation is separate from the modify response.
        from src.execution.execution_providers import OrderSnapshot
        life=engine.post_fill_lifecycle.get_trade(plan.protection_trade_id or plan.initial_order_id)
        if plan.pending_stop_resize:
            assert life is not None and life.stop is not None
            engine._confirm_relationship_stop_resizes([OrderSnapshot(order_id=life.stop.broker_order_id,
                symbol="FIXTURE",status="Submitted",order_type="STP",metadata={"side":"SELL",
                "quantity":life.stop.quantity,"stop_price":life.stop.trigger_price})])
    def drain():
        results=engine.collect_relationship_updates()
        CoreOrchestrator._apply_execution_results_to_trade_management(harness,results)
        confirm_resize()
        return results
    assert len(drain())==1
    assert plan.e0 is None and manager.snapshot_positions()["FIXTURE"].quantity==1
    assert engine.post_fill_lifecycle.get_trade("entry").stop.quantity==1
    assert drain()==[]
    facts.update(status="Cancelled",filled=4,remaining=1,avgFillPrice=10.3)
    assert len(drain())==1
    assert manager.snapshot_positions()["FIXTURE"].quantity==4
    assert len(provider.stop_calls)==1 and len(provider.modify_calls)==1
    assert engine.post_fill_lifecycle.get_trade("entry").stop.quantity==4
    assert len(engine.trade_registry.snapshot())==1
    assert engine.trade_registry.snapshot()[0].quantity==4
    assert engine.trade_registry.snapshot()[0].take_profit_price is None
    assert plan.e0 is None
    assert manager.reconcile_relationship("r",confirmed_quantity=4,pending_orders={},complete=True)
    assert plan.e0==10.3 and plan.milestone_price==pytest.approx(12.9)
    engine.position_records.clear() # cumulative replay after memory reset must not resize again
    facts.update(status="CANCELLED")
    assert drain()==[]
    assert len(provider.modify_calls)==1
    reduction=milestone(manager,13.)
    sell_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r","action":"REDUCE"}
    sell=BrokerOrderRequest(client_order_id=reduction.management_action_id,symbol="FIXTURE",direction="SELL",quantity=2,
        order_type="MKT",trader_type="MANUAL",strategy_name="TRADE_MANAGEMENT",relationship_context=sell_context)
    from src.models.execution_result import ExecutionResult
    from src.core.capital_management_authority import CapitalManagementAuthority
    from src.core.strategy_capital_allocation_authority import StrategyCapitalAllocationAuthority
    allocation=StrategyCapitalAllocationAuthority();capital=CapitalManagementAuthority()
    for authority in (allocation,capital):
        authority.convert_reservation_to_exposure(decision_id=None,order_id="entry",symbol="FIXTURE",
            strategy_id="RossMomentumStrategyV1",fill_quantity=4,fill_price=10.3,trade_id="entry")
    releases=[]
    def release(authority, **kw):
        releases.append(kw)
        return authority.release_exposure(**kw)
    engine.strategy_allocation_authority=SimpleNamespace(release_exposure=lambda **kw: release(allocation,**kw))
    engine.capital_authority=SimpleNamespace(release_exposure=lambda **kw: release(capital,**kw))
    fill=ExecutionResult(symbol="FIXTURE",trader_type="MANUAL",attempted=True,status="Filled",rationale="offline",
        filled_quantity=2,remaining_quantity=0,average_fill_price=13.)
    engine._record_fill_and_position(sell,fill)
    CoreOrchestrator._apply_execution_results_to_trade_management(harness,[fill])
    confirm_resize()
    assert [(t.trader_type,t.quantity) for t in engine.trade_registry.snapshot()]==[("SCALPER",2)]
    assert [r["strategy_id"] for r in releases]==["RossMomentumStrategyV1"]*2
    assert [r["price"] for r in releases]==pytest.approx([10.3,10.3])
    assert allocation.strategy_used_exposure("RossMomentumStrategyV1")==pytest.approx(20.6)
    assert capital.symbol_exposure("FIXTURE")==pytest.approx(20.6)
    manager.reconcile_relationship("r",confirmed_quantity=2,pending_orders={},complete=True)
    closing=manager._emit_exit_intent(manager.snapshot_positions()["FIXTURE"],qty=2,rationale="STOP_LOSS_BREAK",exit_type="STOP",stage="FINAL")
    close_request=BrokerOrderRequest(**{**asdict(sell),"client_order_id":closing.management_action_id})
    def cancel_failure(**kw): raise RuntimeError("offline stop cancel failed")
    provider.cancel_order=cancel_failure
    close_fill=ExecutionResult(symbol="FIXTURE",trader_type="MANUAL",attempted=True,status="Filled",rationale="offline",
        filled_quantity=2,remaining_quantity=0,average_fill_price=9.)
    engine._record_fill_and_position(close_request,close_fill)
    CoreOrchestrator._apply_execution_results_to_trade_management(harness,[close_fill])
    assert engine.trade_registry.snapshot()==[]
    assert manager.snapshot_positions()=={}
    assert allocation.strategy_used_exposure("RossMomentumStrategyV1")==pytest.approx(0.)
    assert capital.symbol_exposure("FIXTURE")==pytest.approx(0.)
    assert engine._failsafe_block_new_entries
    assert plan.pending_stop_cancel
    cleanup_calls=[]
    provider.cancel_order=lambda **kw: cleanup_calls.append(kw) or {"status":"PendingCancel"}
    provider.get_open_orders=lambda: []
    assert engine.collect_relationship_updates()==[]
    assert len(cleanup_calls)==1 and plan.pending_stop_cancel
    engine.refresh_relationship_order_snapshot()
    assert plan.pending_stop_cancel is None
    assert not engine._failsafe_block_new_entries
    assert manager.snapshot_positions()=={} and engine.trade_registry.snapshot()==[]

    old_protection=engine.post_fill_lifecycle.get_trade(plan.protection_trade_id)
    def fresh_stop(**kw):
        provider.stop_calls.append(kw)
        return {"broker_order_id":"STOP-REOPENED","status":"Submitted"}
    provider.place_stop_order=fresh_stop
    facts.update(status="Cancelled",filled=5,remaining=0,avgFillPrice=10.34)
    assert len(drain())==1
    reopened=engine.post_fill_lifecycle.get_trade(plan.protection_trade_id)
    assert reopened is not old_protection
    assert old_protection.filled_qty==0 and old_protection.state.value=="EXITED"
    assert reopened.filled_qty==1 and reopened.stop.quantity==1
    assert reopened.stop.broker_order_id=="STOP-REOPENED"
    assert reopened.state.value!="EXITED" and reopened.target is None
    assert len(provider.stop_calls)==2
    assert manager.snapshot_positions()["FIXTURE"].quantity==1
    assert manager.snapshot_positions()["FIXTURE"].reference_order_id==reopened.trade_id
    assert plan.e0==10.3 and plan.milestone_price==pytest.approx(12.9)
    assert drain()==[]


def test_new_child_can_reenter_only_after_flat_and_same_child_stays_consumed():
    from types import SimpleNamespace
    from src.setup_engine.setup_families.bull_flag import BullFlagPattern
    inputs,now=composed_inputs();manager=TradeManagementEngine(persistence_adapter=MemoryStorage())
    result=manager.compose_bull_flag(BullFlagPattern(),inputs,security_id="conId:123",now=now)
    context=result.setup_metadata["relationship"]
    intent=SimpleNamespace(symbol=inputs.symbol,entry_price=result.trigger_level,quantity=1)
    assert manager.prepare_relationship_intent(intent,context)
    rel=intent.relationship_context["relationship_id"]
    manager.register_relationship_order(relationship_id=rel,symbol=inputs.symbol,security_id="conId:123",
        parent_id=context["parent_id"],child_id=context["child_id"],order_id="entry",quantity=1,stop=result.stop_level)
    manager.on_relationship_order_update(relationship_id=rel,order_id="entry",cumulative_quantity=1,
        average_price=result.trigger_level,terminal=True,status="Filled")
    manager.reconcile_relationship(rel,confirmed_quantity=1,pending_orders={},complete=True)
    exit_intent=manager._emit_exit_intent(manager.snapshot_positions()[inputs.symbol],qty=1,rationale="STOP_LOSS_BREAK",exit_type="STOP",stage="FINAL")
    manager.on_relationship_order_update(relationship_id=rel,order_id=exit_intent.management_action_id,cumulative_quantity=1,
        average_price=result.stop_level,terminal=True,status="Filled")
    assert not manager.prepare_relationship_intent(intent,context)
    fresh={**context,"child_id":"synthetic-new-child"}
    assert not manager.prepare_relationship_intent(intent,fresh)
    assert manager.reconcile_relationship(rel,confirmed_quantity=0,pending_orders={},complete=True)
    assert manager.prepare_relationship_intent(intent,fresh)
    assert intent.relationship_context["action"]=="REENTRY"
    assert intent.relationship_context["relationship_id"]!=rel


def test_recovered_stop_binds_by_retained_order_id_then_waits_for_security_truth():
    from types import SimpleNamespace
    from datetime import datetime,timezone
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    manager,store=opened(2);plan=manager._relationship_plans["r"]
    plan.protection_broker_order_id="STOP-1";manager._save_relationship_state()
    life=PostFillLifecycleEngine("READ_ONLY")
    life.startup_safe_state([SimpleNamespace(symbol="FIXTURE",quantity=2,avg_cost=10.,strategy_name="RECOVERY")],
        [{"order_id":"STOP-1","symbol":"FIXTURE","order_type":"STP","status":"Submitted",
          "metadata":{"side":"SELL","quantity":2,"stop_price":9.,"trade_id":"entry"}}])
    restored=TradeManagementEngine(persistence_adapter=store);restored.restore_relationship_state()
    restored.bind_recovered_protection(life)
    recovered=restored._relationship_plans["r"]
    assert not recovered.paused and not recovered.reconciled
    assert recovered.protection_trade_id in life._trades
    assert life.get_trade(recovered.protection_trade_id).target is None
    assert milestone(restored) is None
    restored.reconcile_broker_snapshot(positions={"FIXTURE":{"quantity":2,"con_id":123}},open_orders=[],
        complete=True,as_of=datetime(2026,9,16,tzinfo=timezone.utc))
    assert milestone(restored).quantity==1


def test_consumed_profit_milestone_survives_fresh_add():
    manager,_=opened(16);intent=milestone(manager);plan=manager._relationship_plans["r"]
    manager.on_relationship_order_update(relationship_id="r",order_id=intent.management_action_id,
        cumulative_quantity=8,average_price=12.,terminal=True,status="Filled")
    manager.reconcile_relationship("r",confirmed_quantity=8,pending_orders={},complete=True)
    assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",
        parent_id="p",child_id="fresh",order_id="add",quantity=2,stop=10.,action="ADD")
    manager.on_relationship_order_update(relationship_id="r",order_id="add",cumulative_quantity=2,
        average_price=12.5,terminal=True,status="Filled")
    manager.reconcile_relationship("r",confirmed_quantity=10,pending_orders={},complete=True)
    assert plan.milestone_consumed and plan.milestone_price==12.
    assert milestone(manager,14.) is None


def test_uncertain_submission_reservation_clears_only_after_fresh_matching_truth():
    from datetime import datetime,timezone,timedelta
    manager,_=opened(8);plan=manager._relationship_plans["r"]
    manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",parent_id="p",
        child_id="add-child",order_id="failed-add",quantity=2,stop=9.,action="ADD")
    now=datetime(2026,9,16,15,tzinfo=timezone.utc)
    plan.orders["failed-add"].update(submission_uncertain_at=now.isoformat())
    def reconcile(qty,clock):
        manager.reconcile_broker_snapshot(positions={"FIXTURE":{"quantity":qty,"con_id":123}},
            open_orders=[],complete=True,as_of=clock,orders_as_of=clock)
    reconcile(8,now-timedelta(seconds=1))
    assert not plan.orders["failed-add"]["terminal"]
    reconcile(10,now+timedelta(seconds=1))
    assert not plan.orders["failed-add"]["terminal"]
    reconcile(8,now+timedelta(seconds=2))
    assert plan.orders["failed-add"]["terminal"] and plan.reconciled
    assert manager._emit_exit_intent(manager.snapshot_positions()["FIXTURE"],qty=8,
        rationale="STOP_LOSS_BREAK",exit_type="STOP",stage="FINAL").quantity==8


@pytest.mark.parametrize("raises",[True,False])
def test_provider_failure_retains_context_then_releases_only_reconciled_reservation(raises):
    from types import SimpleNamespace
    from datetime import datetime,timezone,timedelta
    from src.config.config_resolver import set_config_overrides
    from src.execution.execution_engine import ExecutionEngine
    from src.models.execution_result import ExecutionResult
    from src.brokers.base_broker import BrokerOrderRequest
    from src.core.orchestrator import CoreOrchestrator
    manager,_=opened(8)
    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","EXECUTION_ENABLED":True,
        "EXECUTION_ENABLED_EFFECTIVE":True,"IBKR_READONLY_ENABLED":False})
    try:
        engine=ExecutionEngine();engine.relationship_manager=manager
        def fail(request):
            if raises: raise RuntimeError("offline ambiguous dispatch")
            return ExecutionResult(symbol="FIXTURE",trader_type="MOMENTUM",attempted=False,status="FAILED",rationale="offline failure")
        engine._provider=SimpleNamespace(place_order=fail,is_live=lambda:False,name=lambda:"offline-double",cached_order_update=lambda _: {})
        releases=[]
        engine._release_capital_for_order=lambda *a,**kw: releases.append("capital")
        engine._release_strategy_allocation_for_order=lambda *a,**kw: releases.append("allocation")
        context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r","action":"ADD","security_id":"conId:123","parent_id":"p","child_id":"new"}
        request=BrokerOrderRequest(client_order_id="failed-add",symbol="FIXTURE",direction="LONG",quantity=2,
            order_type="MKT",trader_type="MOMENTUM",strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,relationship_context=context)
        result=engine._route_order(request)
        assert result.status=="SUBMISSION_UNKNOWN" and result.relationship_context==context
        assert releases==[]
        CoreOrchestrator._apply_execution_results_to_trade_management(SimpleNamespace(trade_management_engine=manager),[result])
        plan=manager._relationship_plans["r"];assert not plan.orders["failed-add"]["terminal"]
        now=datetime.now(timezone.utc)+timedelta(seconds=1)
        manager.reconcile_broker_snapshot(positions={"FIXTURE":{"quantity":8,"con_id":123}},open_orders=[],
            complete=True,as_of=now,orders_as_of=now)
        assert plan.orders["failed-add"]["terminal"]
        assert engine.collect_relationship_updates()==[]
        assert releases==["allocation","capital"]
        assert engine.collect_relationship_updates()==[]
        assert len(releases)==2
    finally: set_config_overrides(None)


def test_composed_route_never_falls_back_to_unpaired_standalone_breakout():
    from dataclasses import replace
    from datetime import datetime,timezone,timedelta
    from test_bull_flag_pipeline_end_to_end import _inputs
    from src.setup_engine.setup_families.bull_flag import BullFlagPattern
    base=_inputs();start=datetime(2026,9,16,14,27,tzinfo=timezone.utc)
    bars=[replace(c,timestamp=start+timedelta(minutes=i)) for i,c in enumerate(base.candles)]
    inputs=replace(base,candles=bars,session_label="RTH_OPEN",timeframe_candles={"1m":bars},
                   timeframe_provenance={"1m":"PRESENT"},observed_at_utc=start+timedelta(minutes=10))
    pattern=BullFlagPattern();assert pattern.evaluate(inputs).detected
    assert not TradeManagementEngine().compose_bull_flag(pattern,inputs,security_id="conId:1",now=start+timedelta(minutes=10)).detected
    assert not TradeManagementEngine().compose_bull_flag(pattern,inputs,security_id="",now=start+timedelta(minutes=10)).detected


def test_failed_cancel_is_retryable_without_duplicate_exit():
    from src.strategies.ross_momentum.exit_intelligence import ExitDecision
    manager,_=opened(8);reduction=milestone(manager);order=manager._relationship_plans["r"].orders[reduction.management_action_id]
    order["broker_order_id"]="offline-reduce"
    calls=[]
    def cancel(**kw):
        calls.append(kw)
        if len(calls)==1: raise RuntimeError("offline disconnected")
        return {"status":"PendingCancel"}
    manager._cancel_order_callback=cancel
    position=manager.snapshot_positions()["FIXTURE"];failure=ExitDecision(action="EXIT_MARKET",reason="STOP_LOSS_BREAK")
    assert manager._apply_exit_decision(position,failure) is None
    assert not order.get("cancel_requested")
    assert manager._apply_exit_decision(position,failure) is None
    assert order["cancel_requested"] and not order["terminal"]
    assert manager._apply_exit_decision(position,failure) is None
    assert len(calls)==2


@pytest.mark.parametrize("native_initial,reentry",[(False,False),(True,False),(True,True),(False,True)])
def test_real_risk_scales_existing_relationship_without_counting_new_trade(monkeypatch,native_initial,reentry):
    from src.config.config_resolver import set_config_overrides
    from src.risk.risk_engine import RiskEngine
    from src.models.data_models import TradeIntent
    from src.core.active_trade_registry import ActiveTrade
    manager,_=opened(8)
    if native_initial:
        plan=manager._relationship_plans["r"]
        plan.orders[plan.initial_order_id]["owner_effect_version"]=1  # Negative native-owner enrollment; not a positive admission proof.
    if reentry:
        # Separate real-risk negative boundary: a prior native-marked component
        # plan closes through the real manager, before this risk instance exists.
        exit_intent=manager._emit_exit_intent(manager.snapshot_positions()['FIXTURE'],qty=8,
            rationale='STOP_LOSS_BREAK',exit_type='STOP',stage='FINAL')
        manager.on_relationship_order_update(relationship_id='r',order_id=exit_intent.management_action_id,
            cumulative_quantity=8,average_price=9.,terminal=True,status='Filled')
        assert manager.reconcile_relationship('r',confirmed_quantity=0,pending_orders={},complete=True)
    monkeypatch.setenv("TRADING_DEFAULT_CAPITAL","10000")
    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","EXECUTION_ENABLED":True,
        "EXECUTION_ENABLED_EFFECTIVE":True,"IBKR_READONLY":False,"RISK_MAX_OPEN_POSITIONS":1})
    try:
        risk=RiskEngine();risk.relationship_manager=manager
        # Isolated enlarged size only: production one-share default is untouched.
        monkeypatch.setattr(risk,"_resolve_profile_size",lambda _:16)
        if not reentry:
            risk.trade_registry.register_trade(ActiveTrade(symbol="FIXTURE",trader_type="MOMENTUM",entry_tick=1,
                entry_price=10.,direction="LONG",quantity=8,strategy_name="RossMomentumStrategyV1",stop_loss_price=9.))
        intent=TradeIntent(quote_evidence={'selection': current_broker_quote(), 'snapshot': None}, symbol="FIXTURE",direction="LONG",strategy_name="RossMomentumStrategyV1",confidence=.8,
            rationale="synthetic fresh-child add",trader_type="MOMENTUM",decision_id="offline-add",
            stop_loss_price=9.,gap_percent=9.2,rvol=10.,float_millions=8.,
            relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r","action":"ADD",
                "parent_id":"p","child_id":"fresh","security_id":"conId:123"})
        intent.quantity=1 if reentry else 2
        if reentry:
            intent.relationship_context.update(relationship_id='p:fresh',action='REENTRY')
            assert intent.relationship_context['relationship_id'] not in manager._relationship_plans
        intent.entry_price=10.5
        decision=risk.evaluate_trade_intent(intent)
        if native_initial:
            assert not decision.allowed and decision.execution_blocked and decision.max_position_size==0
            assert decision.reason_code=="RELATIONSHIP_NATIVE_MULTI_MANAGEMENT_VETO"
            return
        assert decision.allowed, (decision.reason_code,decision.rationale)
        if reentry:
            assert decision.max_position_size==1  # Existing simulated-owner behavior is not enrolled as native multi-share.
            return
        assert decision.max_position_size==2
        manager._relationship_plans["r"].add_count=2 # existing NORMAL profile is stricter than the relationship maximum of 3
        assert not risk.evaluate_trade_intent(intent).allowed
    finally: set_config_overrides(None)


def test_add_risk_uses_aggregate_confirmed_exposure_and_existing_profile_limits():
    from types import SimpleNamespace
    manager,_=opened(8)
    intent=SimpleNamespace(symbol="FIXTURE",entry_price=10.5,quantity=2,relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1",
        "action":"ADD","relationship_id":"r","parent_id":"p","child_id":"fresh","security_id":"conId:123"})
    assert manager.risk_quantity(intent,quantity_cap=16,value_cap=1000,risk_cap=8)==0
    assert manager.risk_quantity(intent,quantity_cap=16,value_cap=1000,risk_cap=10)==1
    assert manager.risk_quantity(intent,quantity_cap=16,value_cap=1000,risk_cap=11)==2
    assert manager.risk_quantity(intent,quantity_cap=16,value_cap=1000,risk_cap=11,incremental_value_cap=10)==0


@pytest.mark.parametrize("late_quantity",[1,8])
def test_late_nonterminal_status_cannot_reopen_reconciled_entry(late_quantity):
    manager,_=opened(8);plan=manager._relationship_plans["r"]
    manager.on_relationship_order_update(relationship_id="r",order_id="entry",cumulative_quantity=late_quantity,
        average_price=10.,terminal=False,status="Submitted")
    assert plan.entry_terminal and plan.orders["entry"]["terminal"] and plan.reconciled
    assert milestone(manager).quantity==4


def test_capital_recovery_reuses_order_snapshot_and_refreshes_expiry_without_new_trade():
    from types import SimpleNamespace
    from datetime import datetime,timezone,timedelta
    from src.execution.execution_engine import ExecutionEngine
    from src.execution.startup_recovery_authority import RecoveryState
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from src.core.orchestrator import CoreOrchestrator
    from src.core.active_trade_registry import ActiveTradeRegistry,ActiveTrade
    from src.config.runtime_config import RunMode
    manager,_=opened(8);manager._relationship_plans["r"].reconciled=False
    engine=ExecutionEngine.__new__(ExecutionEngine);engine.relationship_manager=manager
    engine.run_mode=RunMode.PAPER;engine.startup_recovery_state=RecoveryState.RECOVERY_COMPLETE
    engine._trade_lifecycle_engine=None;engine.post_fill_lifecycle=PostFillLifecycleEngine("READ_ONLY")
    engine.strategy_allocation_authority=SimpleNamespace(recover_from_lifecycle=lambda _:None)
    engine.capital_authority=SimpleNamespace(recover_from_lifecycle=lambda _:None,recover_from_open_orders=lambda _:None)
    calls=[]
    def orders(): calls.append(1); return []
    engine._provider=SimpleNamespace(get_open_orders=orders)
    engine._recover_capital_state()
    assert engine._relationship_open_orders==[] and engine._relationship_orders_asof is not None
    assert len(calls)==1
    registry=ActiveTradeRegistry();registry.register_trade(ActiveTrade(symbol="FIXTURE",trader_type="MOMENTUM",entry_tick=1,
        entry_price=10.,quantity=8,direction="LONG",strategy_name="RossMomentumStrategyV1",stop_loss_price=9.))
    from src.ibkr.position_snapshot import BrokerPositionResult
    client=SimpleNamespace(position_snapshot=lambda:BrokerPositionResult((SimpleNamespace(symbol="FIXTURE",quantity=8,con_id=123,avg_cost=10.,account="TEST"),),"COMPLETE","TEST",datetime.now(timezone.utc)))
    harness=SimpleNamespace(run_mode=RunMode.PAPER,trade_management_engine=manager,execution_engine=engine,
        trade_registry=registry,connection_manager=SimpleNamespace(get_ibkr_client=lambda **_:client))
    harness._collect_and_bind_position_scope = CoreOrchestrator._collect_and_bind_position_scope.__get__(harness)
    CoreOrchestrator._resolve_position_truth_cycle(harness,as_of=datetime.now(timezone.utc))
    assert manager._relationship_plans["r"].reconciled and len(calls)==1
    engine._relationship_orders_asof-=timedelta(days=1)
    CoreOrchestrator._resolve_position_truth_cycle(harness,as_of=datetime.now(timezone.utc))
    assert manager._relationship_plans["r"].reconciled and len(calls)==2


def test_flat_terminal_relationship_refreshes_once_until_reconciled():
    from types import SimpleNamespace
    from datetime import datetime,timezone
    from src.execution.execution_engine import ExecutionEngine
    manager=TradeManagementEngine()
    assert manager.register_relationship_order(relationship_id="r",symbol="FIXTURE",security_id="conId:123",
        parent_id="p",child_id="c",order_id="entry",quantity=1,stop=9.)
    manager.on_relationship_order_update(relationship_id="r",order_id="entry",cumulative_quantity=0,
        average_price=None,terminal=True,status="Cancelled")
    plan=manager._relationship_plans["r"]
    assert not plan.reconciled and not manager.snapshot_positions()
    calls=[]
    engine=ExecutionEngine.__new__(ExecutionEngine)
    engine.relationship_manager=manager
    engine._provider=SimpleNamespace(get_open_orders=lambda: calls.append("snapshot") or [])
    engine._relationship_orders_asof=datetime.now(timezone.utc)
    engine._bind_owned_reduction_identities=lambda orders: None
    engine._confirm_relationship_stop_resizes=lambda orders: False
    engine.refresh_relationship_order_snapshot()
    assert calls==["snapshot"] and engine._relationship_open_orders==[]
    plan.reconciled=True
    engine.refresh_relationship_order_snapshot()
    assert calls==["snapshot"]


@pytest.mark.parametrize("mode,provider_live,action,base_size,selected",[
    ("PAPER",False,"ENTRY",8,False),
    ("PAPER",False,"REENTRY",8,False),
    ("PAPER",True,"ENTRY",8,True),
    ("PAPER",True,"ENTRY",1,False),
    ("PAPER",True,"REENTRY",8,True),
    ("LIVE",True,"ENTRY",8,False),
    ("READ_ONLY",True,"ENTRY",8,False),
])
def test_relationship_selected_stop_units_require_native_initial_entry(monkeypatch,mode,provider_live,action,base_size,selected):
    from types import SimpleNamespace
    from src.config.config_resolver import set_config_overrides
    from src.execution.execution_engine import ExecutionEngine
    from src.config.runtime_config import RunMode
    from src.models.data_models import RiskDecision
    engine=ExecutionEngine.__new__(ExecutionEngine)
    engine.execution_enabled=True
    engine.max_shares_per_order=None
    engine._prospective_decisions_by_order_id={}
    engine._capital_decisions_by_order_id={}
    engine._strategy_allocation_decisions_by_order_id={}
    engine.run_mode=RunMode(mode)
    engine._provider=SimpleNamespace(is_live=lambda:provider_live)
    decision=RiskDecision(symbol="FIXTURE",allowed=True,max_position_size=1,risk_level="LOW",
        rationale="offline",trader_type="MOMENTUM",strategy_name="RossMomentumStrategyV1",
        direction="LONG",stop_loss_price=9.,decision_id="relationship-decision",
        relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r2","action":action,"parent_id":"p",
            "child_id":"c2","security_id":"conId:123"})
    monkeypatch.setenv("EXECUTION_ENV","TEST")
    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","RISK_PROFILE":"SMALL",
        "ROSS_SYNTHETIC_RELATIONSHIP_BASE_SIZE":base_size})
    try:
        request=engine._order_from_risk_decision(decision,tick=5)
        assert request.quantity==1 and request.selected_stop_units is selected
        assert request.relationship_context["action"]==action
    finally: set_config_overrides(None)


@pytest.mark.parametrize("quantity,base_size,accepted",[(1,8,True),(8,8,True),(9,8,False),(2,1,False),(1,1,False)])
def test_relationship_unit_retention_enforces_configured_quantity_cap(monkeypatch,quantity,base_size,accepted):
    from datetime import datetime,timezone
    from types import SimpleNamespace
    from src.brokers.base_broker import BrokerOrderRequest
    from src.config.config_resolver import set_config_overrides
    from src.config.runtime_config import RunMode
    from src.execution.execution_engine import ExecutionEngine
    client=SimpleNamespace(isConnected=lambda:True,_position_connection_epoch=1,client_id=7)
    original={"filled":0,"terminal":False,"owner_effect_version":1}
    plan=SimpleNamespace(initial_order_id="entry",orders={"entry":original})
    engine=ExecutionEngine.__new__(ExecutionEngine)
    engine.run_mode=RunMode.PAPER
    engine._native_scope=("DU123",client,datetime.now(timezone.utc))
    engine._native_callback_client=lambda:client
    engine._relationship_units_owned_here=set()
    saved=[]
    engine._save_selected_orders=saved.append
    request=BrokerOrderRequest(client_order_id="entry",symbol="FIXTURE",direction="LONG",quantity=quantity,
        order_type="MKT",trader_type="MOMENTUM",strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,
        relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r","action":"ENTRY",
            "parent_id":"p","child_id":"c","security_id":"conId:123"},selected_stop_units=True)
    monkeypatch.setenv("EXECUTION_ENV","TEST")
    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","RISK_PROFILE":"SMALL",
        "ROSS_SYNTHETIC_RELATIONSHIP_BASE_SIZE":base_size})
    try:
        if accepted:
            engine._retain_relationship_unit_request(request,plan)
            assert original["unit_initial_protection_profile"]=="RELATIONSHIP_UNIT_INITIAL_PROTECTION_V1"
            assert saved==["entry"]
        else:
            with pytest.raises(RuntimeError,match="RELATIONSHIP_UNIT_INITIAL_SCOPE_UNAVAILABLE"):
                engine._retain_relationship_unit_request(request,plan)
            assert "unit_initial_protection_profile" not in original and saved==[]
    finally: set_config_overrides(None)


def test_native_one_share_management_veto_requires_exact_retained_owner():
    from copy import deepcopy
    from types import SimpleNamespace
    from src.strategies.ross_momentum.strategy_policy import (
        RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
        native_multi_relationship_initial,
    )
    request={"quantity":1,"selected_stop_units":True,"take_profit_price":None,
        "relationship_context":{"profile":"BULL_FLAG_MICRO_2R_V1","action":"REENTRY"}}
    retained={"owner_effect_version":1,"requested":1,"action":"REENTRY",
        "unit_initial_protection_profile":RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
        "unit_connection_epoch":2,"unit_client_id":999,"request":request}
    plan=SimpleNamespace(initial_order_id="entry",orders={"entry":retained})
    assert not native_multi_relationship_initial(plan)
    corruptions=(
        lambda row: row.pop("unit_initial_protection_profile"),
        lambda row: row["request"].update(selected_stop_units=False),
        lambda row: row["request"].update(quantity=2),
        lambda row: row.update(requested=True),
        lambda row: row.update(action="ENTRY"),
        lambda row: row.update(unit_connection_epoch=True),
        lambda row: row.pop("unit_client_id"),
    )
    for corrupt in corruptions:
        row=deepcopy(retained);corrupt(row)
        assert native_multi_relationship_initial(
            SimpleNamespace(initial_order_id="entry",orders={"entry":row}))
    plain=deepcopy(retained)
    for key in ("unit_initial_protection_profile","unit_connection_epoch","unit_client_id"):
        plain.pop(key)
    plain["request"]["selected_stop_units"]=False
    assert not native_multi_relationship_initial(
        SimpleNamespace(initial_order_id="entry",orders={"entry":plain}))


@pytest.mark.parametrize("mode,provider_live,selected,quantity,base_size,reason",[
    ("PAPER",False,True,1,8,"RELATIONSHIP_UNIT_PROVIDER_SCOPE_UNAVAILABLE"),
    ("PAPER",True,False,2,8,"RELATIONSHIP_UNIT_REENTRY_QUANTITY_UNSUPPORTED"),
    ("PAPER",True,True,1,1,"RELATIONSHIP_UNIT_INITIAL_SCOPE_UNAVAILABLE"),
    ("LIVE",True,False,1,8,"RELATIONSHIP_UNIT_LIVE_SCOPE_UNAVAILABLE"),
])
def test_unsupported_relationship_unit_provider_refuses_before_reservation(
        mode,provider_live,selected,quantity,base_size,reason):
    from src.brokers.base_broker import BrokerOrderRequest
    from src.config.config_resolver import set_config_overrides
    from src.config.runtime_config import RunMode
    from src.execution.execution_engine import ExecutionEngine

    class FixedPrice:
        def price_for(self, *args): return 10.0
        def get_price(self, *args): return 10.0

    class Provider:
        @staticmethod
        def is_live(): return provider_live
        @staticmethod
        def submit_order(*args, **kwargs):
            pytest.fail("unsupported relationship reached dispatch")

    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER",
        "EXECUTION_ENABLED":True,"EXECUTION_ENABLED_EFFECTIVE":True,
        "IBKR_READONLY_ENABLED":False,"RISK_PROFILE":"SMALL",
        "ROSS_SYNTHETIC_RELATIONSHIP_BASE_SIZE":base_size})
    try:
        engine=ExecutionEngine(price_feed=FixedPrice())
        engine.run_mode=RunMode(mode);engine._provider=Provider()
        storage=MemoryStorage();manager=TradeManagementEngine(persistence_adapter=storage)
        engine.relationship_manager=manager
        request=BrokerOrderRequest(client_order_id="unsupported-one-share",symbol="FIXTURE",
            direction="LONG",quantity=quantity,order_type="MKT",trader_type="MOMENTUM",
            strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,selected_stop_units=selected,
            relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r-new",
                "action":"REENTRY","parent_id":"p","child_id":"c-new","security_id":"conId:123"})
        result=engine._route_order(request)
        assert not result.attempted and result.status=="BLOCKED" and result.rationale==reason
        assert manager._relationship_plans=={} and storage.rows=={}
    finally:
        set_config_overrides(None)


def test_live_relationship_retains_generic_owner_without_selected_unit_enrollment():
    from datetime import datetime,timezone
    from types import SimpleNamespace
    from src.brokers.base_broker import BrokerOrderRequest
    from src.config.config_resolver import set_config_overrides
    from src.config.runtime_config import RunMode
    from src.execution.execution_engine import ExecutionEngine
    from src.models.execution_result import ExecutionResult

    class FixedPrice:
        def price_for(self, *args): return 10.0
        def get_price(self, *args): return 10.0

    client=SimpleNamespace(client_id=7,_position_connection_epoch=3)
    submitted=[]
    class Provider:
        broker=SimpleNamespace(connection_manager=SimpleNamespace(existing_client=client))
        @staticmethod
        def is_live(): return True
        @staticmethod
        def name(): return "LIVE_OWNER_EFFECT_FIXTURE"
        @staticmethod
        def get_open_orders(): return []
        @staticmethod
        def place_order(request):
            submitted.append(request)
            return ExecutionResult(symbol=request.symbol,trader_type=request.trader_type,
                attempted=True,status="Submitted",rationale="synthetic live acknowledgement",
                direction=request.direction,quantity=request.quantity,requested_quantity=request.quantity,
                filled_quantity=0,remaining_quantity=request.quantity,client_order_id=request.client_order_id,
                ibkr_order_id=41,acknowledged_at=datetime.now(timezone.utc).isoformat())

    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER",
        "EXECUTION_ENABLED":True,"EXECUTION_ENABLED_EFFECTIVE":True,
        "IBKR_READONLY_ENABLED":False,"RISK_PROFILE":"SMALL",
        "ROSS_SYNTHETIC_RELATIONSHIP_BASE_SIZE":1})
    try:
        engine=ExecutionEngine(price_feed=FixedPrice())
        engine.run_mode=RunMode.LIVE;engine._provider=Provider()
        storage_checks=[]
        engine._storage_engine=SimpleNamespace(
            validate_owner_effect_storage=lambda:storage_checks.append(True))
        engine._native_scope=("LIVE123",client,datetime.now(timezone.utc))
        storage=MemoryStorage();manager=TradeManagementEngine(persistence_adapter=storage)
        engine.relationship_manager=manager
        order_id="live-generic-relationship"
        engine._prospective_decisions_by_order_id={order_id:"live-decision"}
        request=BrokerOrderRequest(client_order_id=order_id,symbol="FIXTURE",
            direction="LONG",quantity=1,order_type="MKT",trader_type="MOMENTUM",
            strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,selected_stop_units=False,
            relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r-live",
                "action":"ENTRY","parent_id":"p","child_id":"c-live","security_id":"conId:123"})

        result=engine._route_order(request)

        retained=manager._relationship_plans["r-live"].orders[order_id]
        assert result.attempted and result.status=="Submitted" and submitted==[request]
        assert retained["owner_effect_version"]==1 and retained["decision_id"]=="live-decision"
        assert retained["account"]=="LIVE123" and retained["native_client_id"]==7
        assert retained["native_connection_epoch"]==3 and storage_checks==[True]
        assert retained["request"]["selected_stop_units"] is False
        assert "unit_initial_protection_profile" not in retained
    finally:
        set_config_overrides(None)


def test_native_relationship_unit_disconnected_scope_refuses_before_reservation():
    from datetime import datetime,timezone
    from types import SimpleNamespace
    from src.brokers.base_broker import BrokerOrderRequest
    from src.config.config_resolver import set_config_overrides
    from src.config.runtime_config import RunMode
    from src.execution.execution_engine import ExecutionEngine

    class FixedPrice:
        def price_for(self, *args): return 10.0
        def get_price(self, *args): return 10.0

    client=SimpleNamespace(client_id=7,_position_connection_epoch=3,isConnected=lambda:False)
    class Provider:
        broker=SimpleNamespace(connection_manager=SimpleNamespace(existing_client=client))
        @staticmethod
        def is_live(): return True
        @staticmethod
        def place_order(*args, **kwargs):
            pytest.fail("disconnected relationship unit reached dispatch")

    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER",
        "EXECUTION_ENABLED":True,"EXECUTION_ENABLED_EFFECTIVE":True,
        "IBKR_READONLY_ENABLED":False,"RISK_PROFILE":"SMALL",
        "ROSS_SYNTHETIC_RELATIONSHIP_BASE_SIZE":8})
    try:
        engine=ExecutionEngine(price_feed=FixedPrice())
        engine.run_mode=RunMode.PAPER;engine._provider=Provider()
        engine._native_scope=("DU123",client,datetime.now(timezone.utc))
        storage=MemoryStorage();manager=TradeManagementEngine(persistence_adapter=storage)
        engine.relationship_manager=manager
        request=BrokerOrderRequest(client_order_id="disconnected-selected-unit",symbol="FIXTURE",
            direction="LONG",quantity=1,order_type="MKT",trader_type="MOMENTUM",
            strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,selected_stop_units=True,
            relationship_context={"profile":"BULL_FLAG_MICRO_2R_V1","relationship_id":"r-disconnected",
                "action":"ENTRY","parent_id":"p","child_id":"c-new","security_id":"conId:123"})

        result=engine._route_order(request)

        assert not result.attempted and result.status=="BLOCKED"
        assert result.rationale=="RELATIONSHIP_UNIT_INITIAL_SCOPE_UNAVAILABLE"
        assert manager._relationship_plans=={} and storage.rows=={}
    finally:
        set_config_overrides(None)


def test_definitive_predispatch_block_releases_only_unsubmitted_milestone():
    from src.execution.execution_engine import ExecutionEngine
    from src.config.config_resolver import set_config_overrides
    manager,_=opened(8);intent=milestone(manager);plan=manager._relationship_plans["r"]
    set_config_overrides({"RUN_MODE":"READ_ONLY","RUN_MODE_EFFECTIVE":"READ_ONLY","EXECUTION_ENABLED":False,"EXECUTION_ENABLED_EFFECTIVE":False})
    try:
        engine=ExecutionEngine();engine.relationship_manager=manager
        result=engine.execute_trade(engine._risk_decision_from_intent(intent))
        assert not result.attempted
        assert plan.orders[intent.management_action_id]["terminal"]
        assert plan.milestone_filled==0 and not plan.milestone_consumed
        assert manager.reconcile_relationship("r",confirmed_quantity=8,pending_orders={},complete=True)
        retry=milestone(manager)
        assert retry.quantity==4 and retry.management_action_id!=intent.management_action_id
    finally: set_config_overrides(None)


def test_late_milestone_attempt_fill_cancels_oversized_retry_and_counts_once():
    manager,store=opened(8);first=milestone(manager);plan=manager._relationship_plans["r"]
    manager.on_relationship_order_update(relationship_id="r",order_id=first.management_action_id,
        cumulative_quantity=1,average_price=12.,terminal=True,status="Cancelled")
    manager.reconcile_relationship("r",confirmed_quantity=7,pending_orders={},complete=True)
    retry=milestone(manager);assert retry.quantity==3
    plan.orders[retry.management_action_id].update(broker_order_id="retry",request={"sent":True})
    calls=[];manager._cancel_order_callback=lambda **kw: calls.append(kw)
    manager.on_relationship_order_update(relationship_id="r",order_id=first.management_action_id,
        cumulative_quantity=2,average_price=12.,terminal=False,status="Submitted")
    assert plan.milestone_filled==2
    assert calls==[{"broker_order_id":"retry"}]
    assert not plan.orders[retry.management_action_id]["terminal"]
    manager.on_relationship_order_update(relationship_id="r",order_id=first.management_action_id,
        cumulative_quantity=2,average_price=12.,terminal=False,status="Submitted")
    assert len(calls)==1 and plan.milestone_filled==2
    manager.on_relationship_order_update(relationship_id="r",order_id=retry.management_action_id,
        cumulative_quantity=1,average_price=12.,terminal=True,status="Cancelled")
    assert plan.milestone_filled==3
    restored=TradeManagementEngine(persistence_adapter=store);restored.restore_relationship_state()
    assert restored.reconcile_relationship("r",confirmed_quantity=5,pending_orders={},complete=True)
    final=milestone(restored);assert final.quantity==1
    restored.on_relationship_order_update(relationship_id="r",order_id=final.management_action_id,
        cumulative_quantity=1,average_price=12.,terminal=True,status="Filled")
    assert restored._relationship_plans["r"].milestone_consumed


@pytest.mark.parametrize("terminal_status",["Cancelled","Inactive"])
def test_terminal_unchanged_partial_callback_releases_residual_reservations(terminal_status):
    from types import SimpleNamespace
    from src.execution.execution_engine import ExecutionEngine
    from src.brokers.base_broker import BrokerOrderRequest
    from src.core.orchestrator import CoreOrchestrator
    manager,_=opened(2);plan=manager._relationship_plans["r"]
    plan.orders["entry"].update(terminal=False,status="SUBMITTED",requested=5,broker_order_id="17")
    request=BrokerOrderRequest(client_order_id="entry",symbol="FIXTURE",direction="LONG",quantity=5,
        order_type="MKT",strategy_name="RossMomentumStrategyV1",relationship_context={"relationship_id":"r"})
    plan.orders["entry"]["request"]=asdict(request)
    engine=ExecutionEngine.__new__(ExecutionEngine);engine.relationship_manager=manager;engine.position_records={}
    from src.config.runtime_config import RunMode
    engine.run_mode=RunMode.PAPER
    engine._native_orders={};engine._native_quarantined=False;engine._native_loaded=False
    engine._provider=SimpleNamespace(cached_order_update=lambda _: {"status":terminal_status,"filled":2,"remaining":3,"avgFillPrice":10.})
    engine._capital_decisions_by_order_id={"entry":"capital"}
    engine._strategy_allocation_decisions_by_order_id={"entry":"strategy"}
    released=[]
    engine.capital_authority=SimpleNamespace(release_reservation=lambda **kw: released.append(kw["decision_id"]))
    engine.strategy_allocation_authority=SimpleNamespace(release_reservation=lambda **kw: released.append(kw["decision_id"]))
    results=engine.collect_relationship_updates()
    CoreOrchestrator._apply_execution_results_to_trade_management(SimpleNamespace(trade_management_engine=manager),results)
    assert sorted(released)==["capital","strategy"]
    assert manager.snapshot_positions()["FIXTURE"].quantity==2
    assert engine.collect_relationship_updates()==[] and len(released)==2


@pytest.mark.parametrize("dispatched",[False,True])
def test_late_milestone_fill_prevents_unsent_retry_or_retries_failed_cancel(dispatched):
    manager,_=opened(8);first=milestone(manager);plan=manager._relationship_plans["r"]
    manager.on_relationship_order_update(relationship_id="r",order_id=first.management_action_id,
        cumulative_quantity=1,average_price=12.,terminal=True,status="Cancelled")
    manager.reconcile_relationship("r",confirmed_quantity=7,pending_orders={},complete=True)
    retry=milestone(manager);order=plan.orders[retry.management_action_id]
    calls=[]
    def cancel(**kw):
        calls.append(kw)
        if len(calls)==1: raise RuntimeError("offline failed cancel")
    manager._cancel_order_callback=cancel
    if dispatched: order.update(request={"sent":True},broker_order_id="retry")
    manager.on_relationship_order_update(relationship_id="r",order_id=first.management_action_id,
        cumulative_quantity=4,average_price=12.,terminal=True,status="Cancelled")
    assert plan.milestone_consumed and plan.milestone_filled==4
    if dispatched:
        assert not order["terminal"] and not order["cancel_requested"]
        manager.cancel_excess_milestone_orders(plan)
        manager.cancel_excess_milestone_orders(plan)
        assert len(calls)==2 and order["cancel_requested"] and not order["terminal"]
    else:
        assert order["terminal"] and order["status"]=="SUPERSEDED_BEFORE_DISPATCH"
        assert calls==[]


@pytest.mark.parametrize("liquidity",[0,2,"expired","retry"])
def test_completed_sim_partial_attempt_reconciles_without_future_callbacks(monkeypatch,liquidity):
    from types import SimpleNamespace
    from datetime import datetime,timezone
    from src.execution.execution_engine import ExecutionEngine
    from src.core.orchestrator import CoreOrchestrator
    from src.core.active_trade_registry import ActiveTradeRegistry
    from src.brokers.sim_broker import SimBroker
    from src.brokers.base_broker import BrokerOrderRequest
    from src.execution.liquidity_engine import LiquidityEngine
    from src.config.runtime_config import RunMode
    from src.models.data_models import RiskDecision
    from src.sim.price_feed import DeterministicPriceFeed
    from src.config.config_resolver import set_config_overrides
    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","EXECUTION_ENABLED":True,
        "EXECUTION_ENABLED_EFFECTIVE":True,"IBKR_READONLY_ENABLED":False})
    try:
        manager=TradeManagementEngine();engine=ExecutionEngine()
        engine.relationship_manager=manager
        monkeypatch.setattr(LiquidityEngine,"available_liquidity",lambda **kw: liquidity)
        context={"relationship_id":"partial-sim","action":"ENTRY","security_id":"conId:123",
            "parent_id":"p","child_id":"c","profile":"BULL_FLAG_MICRO_2R_V1"}
        request=BrokerOrderRequest(client_order_id="sim-entry",symbol="FIXTURE",direction="LONG",quantity=5,
            order_type="MKT",trader_type="MOMENTUM",strategy_name="RossMomentumStrategyV1",stop_loss_price=1.,relationship_context=context)
        # Use the real deterministic liquidity implementation, with its gateway accepted.
        broker=engine._provider.broker if hasattr(engine._provider,"broker") else engine._provider._broker
        if isinstance(liquidity,str):
            request=__import__('dataclasses').replace(request,attempt_number=99 if liquidity=="expired" else 1)
            monkeypatch.setattr(broker,"place_order",lambda req: broker._on_soft_reject(req,0))
        else:
            monkeypatch.setattr(broker,"place_order",lambda req: broker._execute_liquidity(req,0))
        releases=[]
        engine._release_capital_for_order=lambda *a,**kw: releases.append("capital")
        engine._release_strategy_allocation_for_order=lambda *a,**kw: releases.append("strategy")
        result=engine._route_order(request)
        expected_status={"expired":"EXPIRED","retry":"RETRY_SCHEDULED"}.get(liquidity,"SIMULATED" if liquidity else "NOT_FILLED")
        expected_filled=liquidity if isinstance(liquidity,int) else 0
        assert result.status==expected_status
        assert result.filled_quantity==expected_filled and result.remaining_quantity==5-expected_filled
        harness=SimpleNamespace(run_mode=RunMode.SIM,trade_management_engine=manager,
            trade_registry=engine.trade_registry,execution_engine=engine)
        CoreOrchestrator._apply_execution_results_to_trade_management(harness,[result])
        CoreOrchestrator._resolve_position_truth_cycle(harness,as_of=datetime.now(timezone.utc))
        plan=manager._relationship_plans["partial-sim"]
        assert plan.entry_terminal and plan.reconciled
        assert sorted(releases)==["capital","strategy"]
        if expected_filled:
            assert plan.e0>plan.original_stop
            assert milestone_for_plan(manager,plan).quantity==1
        else:
            assert plan.e0 is None and manager.snapshot_positions()=={}
    finally: set_config_overrides(None)


def milestone_for_plan(manager,plan):
    position=manager.snapshot_positions()[plan.symbol];position.current_price=plan.milestone_price
    return manager._relationship_milestone(position)


def test_protective_stop_callbacks_close_all_canonical_accounting_once():
    from types import SimpleNamespace
    from src.execution.execution_engine import ExecutionEngine
    from src.core.orchestrator import CoreOrchestrator
    from src.core.active_trade_registry import ActiveTrade
    from src.brokers.base_broker import BrokerOrderRequest
    from src.config.config_resolver import set_config_overrides
    set_config_overrides({"RUN_MODE":"PAPER","RUN_MODE_EFFECTIVE":"PAPER","EXECUTION_ENABLED":True,
        "EXECUTION_ENABLED_EFFECTIVE":True,"IBKR_READONLY_ENABLED":False})
    try:
        manager,_=opened(4);plan=manager._relationship_plans["r"]
        engine=ExecutionEngine();engine.relationship_manager=manager
        request=BrokerOrderRequest(client_order_id="entry",symbol="FIXTURE",direction="LONG",quantity=4,
            order_type="MKT",trader_type="MOMENTUM",strategy_name="RossMomentumStrategyV1",stop_loss_price=9.,
            relationship_context={"relationship_id":"r","action":"ENTRY"})
        plan.orders["entry"]["request"]=asdict(request)
        engine.post_fill_lifecycle.activate_trade_management_after_fill(trade_id="entry",symbol="FIXTURE",side="LONG",
            filled_qty=4,avg_fill_price=10.,strategy_id="RossMomentumStrategyV1",stop_loss_price=9.,preserve_selected_protection=True)
        life=engine.post_fill_lifecycle.get_trade("entry")
        plan.protection_trade_id="entry";plan.protection_broker_order_id=life.stop.broker_order_id
        engine.trade_registry.register_trade(ActiveTrade(symbol="FIXTURE",trader_type="MOMENTUM",entry_tick=0,
            entry_price=10.,direction="LONG",quantity=4,strategy_name="RossMomentumStrategyV1",stop_loss_price=9.))
        engine._convert_capital_for_fill(request,filled_quantity=4,fill_price=10.)
        engine._convert_strategy_allocation_for_fill(request,filled_quantity=4,fill_price=10.)
        facts={"status":"Submitted","filled":1,"remaining":3,"avgFillPrice":9.}
        engine._provider.cached_order_update=lambda order_id: dict(facts) if str(order_id)==str(plan.protection_broker_order_id) else {}
        modifications=[];engine._provider.modify_stop_order=lambda **kw: modifications.append(kw)
        manager._stop_update_callback=engine.post_fill_lifecycle.replace_stop
        def drain():
            result=engine.collect_relationship_updates()
            CoreOrchestrator._apply_execution_results_to_trade_management(SimpleNamespace(trade_management_engine=manager),result)
            return result
        assert len(drain())==1
        assert manager.snapshot_positions()["FIXTURE"].quantity==3
        assert engine.trade_registry.snapshot()[0].quantity==3 and life.filled_qty==3
        assert engine.capital_authority.symbol_exposure("FIXTURE")==pytest.approx(30.)
        assert modifications==[] and not plan.milestone_consumed
        assert drain()==[]
        facts.update(status="Filled",filled=4,remaining=0)
        assert len(drain())==1
        assert manager.snapshot_positions()=={} and engine.trade_registry.snapshot()==[]
        assert engine.capital_authority.symbol_exposure("FIXTURE")==pytest.approx(0.)
        assert engine.strategy_allocation_authority.strategy_used_exposure("RossMomentumStrategyV1")==pytest.approx(0.)
        assert life.filled_qty==0 and life.state.value=="EXITED" and plan.pending_stop_cancel is None
        assert drain()==[]
        assert manager.reconcile_relationship("r",confirmed_quantity=0,pending_orders={},complete=True)
    finally: set_config_overrides(None)


@pytest.mark.parametrize("resize_status",["Rejected","Submitted"])
def test_failed_stop_resize_blocks_exits_until_exact_quantity_confirmation(resize_status):
    from types import SimpleNamespace
    from src.execution.execution_engine import ExecutionEngine
    from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
    from src.core.active_trade_registry import ActiveTradeRegistry
    from src.core.orchestrator import CoreOrchestrator
    from src.brokers.base_broker import BrokerOrderRequest
    from src.models.execution_result import ExecutionResult
    from src.config.runtime_config import RunMode
    from test_post_fill_lifecycle_engine_v1 import _ProviderStub
    manager,store=opened(8);plan=manager._relationship_plans["r"]
    provider=_ProviderStub();engine=ExecutionEngine.__new__(ExecutionEngine)
    engine._native_orders={};engine._native_quarantined=False;engine._native_loaded=False
    engine.relationship_manager=manager;engine._provider=provider;engine.run_mode=RunMode.PAPER
    engine.post_fill_lifecycle=PostFillLifecycleEngine("PAPER",execution_provider=provider)
    engine.post_fill_lifecycle.activate_trade_management_after_fill(trade_id="entry",symbol="FIXTURE",side="LONG",
        filled_qty=8,avg_fill_price=10.,strategy_id="RossMomentumStrategyV1",stop_loss_price=9.,preserve_selected_protection=True)
    plan.protection_trade_id="entry";plan.protection_broker_order_id="STOP-1"
    engine.trade_registry=ActiveTradeRegistry();engine.position_records={};engine._failsafe_block_new_entries=False
    engine._record_order_stage=lambda *a,**kw: None;engine._execution_log=lambda *a,**kw: None
    engine.strategy_allocation_authority=SimpleNamespace(release_exposure=lambda **kw: None)
    engine.capital_authority=SimpleNamespace(release_exposure=lambda **kw: None)
    reduction=milestone(manager)
    request=BrokerOrderRequest(client_order_id=reduction.management_action_id,symbol="FIXTURE",direction="SELL",quantity=4,
        order_type="MKT",trader_type="MOMENTUM",strategy_name="RossMomentumStrategyV1",relationship_context={"relationship_id":"r","action":"REDUCE"})
    provider.modify_stop_order=lambda **kw: {"status":resize_status}
    result=ExecutionResult(symbol="FIXTURE",trader_type="MOMENTUM",attempted=True,status="Filled",rationale="offline",
        filled_quantity=4,remaining_quantity=0,average_fill_price=12.)
    engine._record_fill_and_position(request,result)
    CoreOrchestrator._apply_execution_results_to_trade_management(SimpleNamespace(trade_management_engine=manager),[result])
    assert not manager.reconcile_relationship("r",confirmed_quantity=4,pending_orders={},complete=True)
    assert manager._emit_exit_intent(manager.snapshot_positions()["FIXTURE"],qty=4,rationale="STOP_LOSS_BREAK",exit_type="STOP",stage="FINAL") is None
    restored=TradeManagementEngine(persistence_adapter=store);restored.restore_relationship_state()
    assert restored._relationship_plans["r"].pending_stop_resize
    provider.modify_stop_order=lambda **kw: {"status":"Submitted"}
    engine.collect_relationship_updates()
    assert plan.pending_stop_resize
    from src.execution.execution_providers import OrderSnapshot
    def snapshot(qty): return [OrderSnapshot(order_id="STOP-1",symbol="FIXTURE",status="Submitted",order_type="STP",
        metadata={"quantity":qty,"side":"SELL","stop_price":9.})]
    engine._run_protection_reconciliation(open_orders=snapshot(8),reason="offline_still_oversized")
    assert plan.pending_stop_resize and engine._failsafe_block_new_entries
    provider.get_open_orders=lambda: snapshot(4)
    engine.refresh_relationship_order_snapshot()
    assert not plan.pending_stop_resize and not engine._failsafe_block_new_entries
    assert manager.reconcile_relationship("r",confirmed_quantity=4,pending_orders={},complete=True)
    assert manager._emit_exit_intent(manager.snapshot_positions()["FIXTURE"],qty=4,rationale="STOP_LOSS_BREAK",exit_type="STOP",stage="FINAL").quantity==4


def _offline_exit_authority(engine, veto=None):
    from types import SimpleNamespace as NS
    from src.config.runtime_config import RunMode

    engine.run_mode = RunMode.PAPER
    engine._provider = NS(broker=NS(health=lambda: {"connected": True}))
    engine.execution_enabled = True
    engine.startup_recovery_complete = lambda: True
    engine.stop_controller = NS(is_breaker_tripped=lambda: veto == "breaker")
    engine._failsafe_block_new_entries = False
    engine._native_feedback_blocks_new_entries = lambda: False
    engine._execution_log = lambda *a, **kw: None
    engine.trade_registry = NS(get_trade=lambda *args: None)
    engine._blocked_execution_from_risk_decision = lambda decision, rationale: NS(rationale=rationale)
    recovery = NS(allows_existing_position_management=veto != "recovery",
                  recovery_status=NS(value="TEST"), rationale="offline")
    engine.autonomous_recovery_authority = NS(current_decision=lambda: recovery)


@pytest.mark.parametrize("veto", ["breaker", "recovery"])
@pytest.mark.parametrize("profit", [False, True])
def test_same_id_exit_respects_execution_veto_before_reservation(veto, profit):
    from types import SimpleNamespace as NS
    from src.execution.execution_engine import ExecutionEngine

    manager, _, plan, _, key, stop = protected_one_share()
    position = manager.snapshot_positions()["FIXTURE"]
    if profit:
        position.current_price = plan.milestone_price
        intent = manager._relationship_milestone(position)
    else:
        intent = manager._emit_exit_intent(position, qty=1, rationale="TIME_STOP", exit_type="TIME", stage="FINAL")
    engine = object.__new__(ExecutionEngine)
    engine.relationship_manager = manager
    _offline_exit_authority(engine, veto)
    engine._execute_trade = lambda *a: pytest.fail("unexpected generic route")
    engine._request_selected_unit_exit = lambda *a, **kw: pytest.fail("veto bypassed")
    result = engine.execute_trade(NS(symbol=position.symbol, direction="SELL", max_position_size=1,
        rationale=f"TRADE_MANAGEMENT:{intent.rationale}", trader_type="MANUAL",
        allowed=True, execution_blocked=False, decision_id="mgmt-exit",
        relationship_context={"relationship_id":"r","management_action_id":key,"action":"REDUCE"}))
    assert result.status == "BLOCKED" and not result.attempted
    assert result.relationship_context["coordination_preflight_blocked"]
    assert stop["close_role"] == "PROTECTION" and "unit_amendment" not in stop
