"""Synthetic inputs; no production stop policy is supplied by these controls."""
from dataclasses import replace
from datetime import timedelta

import pytest

from src.setup_engine.registry import build_tradeable_patterns
from src.setup_engine.setup_families.ross_families import GapGoPattern
from src.strategies.ross_momentum.decision_policy import validate_entry_contract
from src.strategies.ross_momentum.patterns.pattern_registry import RossPatternRegistry
from src.strategies.ross_momentum_strategy_v1 import RossMomentumStrategyV1 as V1
from src.core.engines.trigger_engine import TriggerEngine
from test_key_level_break_production_handoff import forbid_io
from test_gap_go_pipeline_activation import _pattern_inputs


def source(variant="PMH_BREAK"):
    data = _pattern_inputs(rvol=2.0, spread=0.01)
    keys = {"PULLBACK_HIGH": 9.9, "PULLBACK_LOW": 4.0}
    pmh, hod = 5.7, 6.0
    if variant == "HOD_BREAK": pmh = None
    if variant == "BREAK_AND_HOLD":
        pmh = hod = None
        keys["OPENING_RANGE_HIGH"] = 5.8
    if variant == "undefined": pmh = hod = None
    return replace(data, timeframe="1m", primary_timeframe="1m",
        levels=replace(data.levels, premarket_high=pmh, hod=hod, key_levels=keys),
        observed_at_utc=data.candles[-1].timestamp+timedelta(minutes=1),
        timeframe_provenance={"1m":"PRESENT"})


@pytest.mark.parametrize("variant,reference", [("PMH_BREAK",5.7),("HOD_BREAK",6.0),("BREAK_AND_HOLD",5.8)])
def test_measured_reference_not_generic_anchor(variant, reference):
    result = GapGoPattern().evaluate(source(variant))
    assert result.detected
    assert result.trigger_type == variant
    assert result.trigger_level == reference
    assert result.stop_level is None and result.invalidation_level is None
    assert result.setup_metadata["entry_contract_block_reason"] == "gap_go_structural_stop_authority_missing"
    assert validate_entry_contract(result)[0] is False


def test_prior_close_pressure_without_named_reference_is_blocked():
    result = GapGoPattern().evaluate(source("undefined"))
    assert not result.detected
    assert result.rejection_reason == "GAP_GO_TRIGGER_REFERENCE_UNDEFINED"


def synthetic_complete(result):
    """Plumbing ONLY: invented test stop is not production policy or certification."""
    metadata = dict(result.setup_metadata)
    metadata.pop("entry_contract_block_reason")
    metadata["synthetic_stop_for_plumbing_only"] = True
    return replace(result, stop_level=5.0, invalidation_level=5.1, setup_metadata=metadata)


def bridge(result):
    return V1._canonical_pattern_trigger_candidates(V1.__new__(V1), [result],
        symbol="GAPX", existing_triggers=[])


def test_unmodified_production_contract_remains_blocked():
    result = GapGoPattern().evaluate(source())
    assert validate_entry_contract(result) == (False, "gap_go_structural_stop_authority_missing")
    assert bridge(result) == []


@pytest.mark.parametrize("variant,reference", [("PMH_BREAK",5.7),("HOD_BREAK",6.0),("BREAK_AND_HOLD",5.8)])
@pytest.mark.parametrize("state", ["touch", "below", "above"])
def test_synthetic_contract_uses_special_dispatch_exact_reference(monkeypatch, variant, reference, state):
    data = source(variant)
    result = synthetic_complete(GapGoPattern().evaluate(data))
    setup = bridge(result)[0]
    clock = data.observed_at_utc
    setup["execution_stream"] = {"observed_at_utc": clock.isoformat(),
        "execution_trigger_timeframe":"10s", "stream_provenance":"PRESENT"}
    price = reference + {"touch":0.0,"below":-0.01,"above":0.01}[state]
    candles = [replace(data.candles[-1], timestamp=clock-timedelta(seconds=i),
        open=price, high=price, low=price, close=price) for i in (20,10)]
    seen = []
    original = TriggerEngine._evaluate_gap_go_trigger
    def observed(self, **kwargs):
        seen.append(kwargs)
        return original(self, **kwargs)
    monkeypatch.setattr(TriggerEngine,"_evaluate_gap_go_trigger",observed)
    out = TriggerEngine().evaluate_triggers(symbol="GAPX", candles=candles,
        setups=[setup], levels={"premarket_high":999.,"hod":999.}, structure={})[0]
    assert len(seen) == 1
    assert seen[0]["trigger_price_reference"] == reference
    assert seen[0]["levels"] == {}  # No unrelated level map can override selection.
    assert out["trigger_ready_now"] == (state != "below")
    assert out["canonical_result_index"] == 0
    assert out["stop_price_reference"] == 5.0
    assert out["invalidation_price_reference"] == 5.1


@pytest.mark.parametrize("field", ["open","high","low","close","volume"])
@pytest.mark.parametrize("bad", [float("nan"),float("inf")])
def test_source_nonfinite_rejects(field,bad):
    data=source(); bars=list(data.candles); bars[0]=replace(bars[0], **{field:bad})
    result=GapGoPattern().evaluate(replace(data,candles=bars))
    assert not result.detected
    assert "INVALID_CANDLE_DATA" in result.rejection_reason


def test_completed_source_boundary_excludes_newer_pressure():
    data=source()
    # Earlier four bars are below PMH; last bar cannot create context until closed.
    earlier=[replace(c,open=5.2,high=5.3,low=5.1,close=5.2) for c in data.candles[:-1]]
    bars=earlier+[data.candles[-1]]
    before=replace(data,candles=bars,observed_at_utc=data.observed_at_utc-timedelta(microseconds=1))
    assert not GapGoPattern().evaluate(before).detected
    result=GapGoPattern().evaluate(replace(data,candles=bars))
    assert result.detected and result.trigger_level == 5.7
    assert result.setup_metadata["completed_bar_count"] == 5


def actual_v1(monkeypatch,tmp_path,*,synthetic=False,state="ready"):
    from src.config.runtime_config import RunMode
    from test_pr1082_trigger_to_intent_terminal_semantics import (
        _base_strategy,_candles,_watchlist_row,_snapshot)
    strategy=_base_strategy(monkeypatch,tmp_path,state="ready")
    rows=[(9.5+i*.011,9.53+i*.011,9.48+i*.011,9.52+i*.011,900+i*20) for i in range(50)]
    data={tf:_candles(rows,step_seconds=step) for tf,step in (("1m",60),("5m",300),("10s",10))}
    if state=="missing": data["10s"]=[]
    if state=="stale": data["10s"]=[replace(c,timestamp=c.timestamp-timedelta(minutes=10)) for c in data["10s"]]
    if state=="stale_source": data["1m"]=[replace(c,timestamp=c.timestamp-timedelta(minutes=10)) for c in data["1m"]]
    if state=="malformed": data["1m"][0]=replace(data["1m"][0],low=float("nan"))
    monkeypatch.setattr("src.strategies.ross_momentum.patterns.pattern_trace.get_intraday_bars",
        lambda *,timeframe="1m",**kw:data[timeframe])
    registry=RossPatternRegistry()
    registry._patterns=build_tradeable_patterns(["GAP_GO","GAP_CONTINUATION"])
    if synthetic:
        original=registry._patterns[0].evaluate
        def completed(inputs):
            result=original(inputs)
            if not result.detected: return result
            metadata=dict(result.setup_metadata)
            metadata.pop("entry_contract_block_reason")
            metadata["synthetic_stop_for_plumbing_only"]=True
            return replace(result,stop_level=9.7,invalidation_level=9.75,setup_metadata=metadata)
        monkeypatch.setattr(registry._patterns[0],"evaluate",completed)
    captured=[]; original_run=registry.run
    def observed(*args,**kwargs):
        values=original_run(*args,**kwargs); captured.extend(values); return values
    monkeypatch.setattr(registry,"run",observed)
    strategy._pattern_registry=registry
    seen=[]; original_trigger=TriggerEngine._evaluate_gap_go_trigger
    def record(self,**kwargs):
        seen.append(kwargs); return original_trigger(self,**kwargs)
    monkeypatch.setattr(TriggerEngine,"_evaluate_gap_go_trigger",record)
    row={**_watchlist_row(),"premarket_high":10.,"last_price":10.03,"bid":10.02,"ask":10.04}
    snap=replace(_snapshot(),last=10.03,bid=10.02,ask=10.04)
    intents=strategy.process_watchlist(watchlist=[row],snapshots={"UPC":snap},
        session_label="RTH_OPEN",session_phase="RTH_OPEN",timestamp_utc="synthetic-gap-go",mode=RunMode.READ_ONLY)
    return strategy,intents,captured,seen


def test_actual_v1_unmodified_detector_retains_explicit_policy_block(monkeypatch,tmp_path):
    _,intents,results,seen=actual_v1(monkeypatch,tmp_path)
    assert len(results)==1 and results[0].detected
    assert results[0].setup_metadata["requested_setup_ids"]==["GAP_CONTINUATION","GAP_GO"]
    assert validate_entry_contract(results[0])==(False,"gap_go_structural_stop_authority_missing")
    assert intents==[] and seen==[]


@pytest.mark.parametrize("state",["ready","missing","stale","malformed","stale_source"])
def test_actual_v1_synthetic_stop_plumbing_only(monkeypatch,tmp_path,state):
    _,intents,results,seen=actual_v1(monkeypatch,tmp_path,synthetic=True,state=state)
    if state=="ready":
        assert len(intents)==len(seen)==1
        intent=intents[0]
        assert intent.stop_loss_price==9.7 and intent.invalidation_level==9.75
        assert intent.take_profit_price is None
        assert intent.setup_metadata["canonical_result_index"]==0
        metadata=intent.setup_metadata["source_metadata"]
        assert metadata["synthetic_stop_for_plumbing_only"] is True
        assert metadata["requested_setup_ids"]==["GAP_CONTINUATION","GAP_GO"]
        results[0].setup_metadata["requested_setup_ids"].clear()
        assert metadata["requested_setup_ids"]==["GAP_CONTINUATION","GAP_GO"]
    else:
        assert intents==[]


@pytest.mark.parametrize("state",["future","missing_clock","bad_interval"])
def test_source_clock_and_interval_reject(state):
    data=source()
    if state=="future":
        bars=list(data.candles); bars[-1]=replace(bars[-1],timestamp=data.observed_at_utc+timedelta(microseconds=1))
        data=replace(data,candles=bars)
    if state=="missing_clock": data=replace(data,observed_at_utc=None)
    if state=="bad_interval": data=replace(data,timeframe="unknown")
    assert not GapGoPattern().evaluate(data).detected


def test_duplicate_occurrences_cannot_borrow_trigger_or_contract():
    results=[synthetic_complete(GapGoPattern().evaluate(source(v))) for v in ("PMH_BREAK","HOD_BREAK")]
    setups=V1._canonical_pattern_trigger_candidates(V1.__new__(V1),results,symbol="GAPX",existing_triggers=[])
    assert len(setups)==2
    assert V1._select_trigger_candidate(setup_family_id="GAP_GO",trigger_candidates=setups) is None
    for i in (0,1):
        chosen=V1._select_trigger_candidate(setup_family_id="GAP_GO",trigger_candidates=setups,selected_candidate_index=i)
        assert chosen is setups[i]
        assert chosen["trigger_level"]==results[i].trigger_level
        assert V1._resolve_selected_contract(decision={"selected_pattern_id":"P_GAP_GO","selected_candidate_index":i},pattern_results=results) is results[i]
    assert V1._select_trigger_candidate(setup_family_id="GAP_GO",trigger_candidates=setups,selected_candidate_index=2) is None


@pytest.mark.parametrize("change",["nan","future","reference_mismatch","close_at_invalidation"])
def test_canonical_special_dispatch_fail_closed(change):
    data=source(); setup=bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    clock=data.observed_at_utc
    setup["execution_stream"]={"observed_at_utc":clock.isoformat(),"execution_trigger_timeframe":"10s","stream_provenance":"PRESENT"}
    candle=replace(data.candles[-1],timestamp=clock-timedelta(seconds=10))
    if change=="nan": candle=replace(candle,high=float("nan"))
    if change=="future": candle=replace(candle,timestamp=clock+timedelta(microseconds=1))
    if change=="reference_mismatch": setup["trigger_level"]=5.6
    if change=="close_at_invalidation": candle=replace(candle,open=5.1,low=5.0,close=5.1)
    out=TriggerEngine().evaluate_triggers(symbol="GAPX",candles=[candle],setups=[setup],levels={},structure={})[0]
    assert not out["trigger_ready_now"]


@pytest.mark.parametrize("field",["rvol","spread","float_millions"])
def test_nonfinite_liquidity_rejects(field):
    data=source()
    data=replace(data,liquidity_context=replace(data.liquidity_context,**{field:float("nan")}))
    assert not GapGoPattern().evaluate(data).detected


def test_contract_block_cannot_be_bypassed_by_filling_generic_levels():
    result=GapGoPattern().evaluate(source())
    result=replace(result,stop_level=5.,invalidation_level=5.1)
    assert validate_entry_contract(result)==(False,"gap_go_structural_stop_authority_missing")
    assert bridge(result)==[]


def test_canonical_hold_requires_previous_completed_close():
    data=source("BREAK_AND_HOLD")
    setup=bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    clock=data.observed_at_utc
    setup["execution_stream"]={"observed_at_utc":clock.isoformat(),"execution_trigger_timeframe":"10s","stream_provenance":"PRESENT"}
    bars=[replace(data.candles[-1],timestamp=clock-timedelta(seconds=20),open=5.7,low=5.7,close=5.7),
          replace(data.candles[-1],timestamp=clock-timedelta(seconds=10))]
    out=TriggerEngine().evaluate_triggers(symbol="GAPX",candles=bars,setups=[setup],levels={},structure={})[0]
    assert not out["trigger_ready_now"]
    assert out["trigger_reason"]=="gap_go_break_and_hold_not_confirmed"


def test_malformed_metadata_fails_contract_without_exception():
    result=synthetic_complete(GapGoPattern().evaluate(source()))
    assert validate_entry_contract(replace(result,setup_metadata="invalid"))==(False,"gap_go_invalid_contract_metadata")


def test_reference_kind_cannot_be_relabelled_as_another_trigger():
    result=synthetic_complete(GapGoPattern().evaluate(source("PMH_BREAK")))
    changed=replace(result,trigger_type="HOD_BREAK")
    assert validate_entry_contract(changed)==(False,"gap_go_trigger_reference_mismatch")
    assert bridge(changed)==[]


def test_old_source_clock_cannot_admit_a_new_execution_context():
    data=source()
    setup=bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    later=data.observed_at_utc+timedelta(minutes=1)
    setup["execution_stream"]={"observed_at_utc":later.isoformat(),"execution_trigger_timeframe":"10s","stream_provenance":"PRESENT"}
    bars=[replace(data.candles[-1],timestamp=later-timedelta(seconds=10))]
    out=TriggerEngine().evaluate_triggers(symbol="GAPX",candles=bars,setups=[setup],levels={},structure={})[0]
    assert not out["trigger_ready_now"]
    assert out["trigger_reason"]=="gap_go_observation_context_mismatch"


def test_existing_intrabar_execution_policy_remains_available():
    """Synthetic stop only; a valid in-progress10s bar need not close to trigger."""
    data=source()
    setup=bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    clock=data.observed_at_utc
    setup["execution_stream"]={"observed_at_utc":clock.isoformat(),"execution_trigger_timeframe":"10s","stream_provenance":"PRESENT"}
    candle=replace(data.candles[-1],timestamp=clock-timedelta(seconds=1))
    out=TriggerEngine().evaluate_triggers(symbol="GAPX",candles=[candle],setups=[setup],levels={},structure={})[0]
    assert out["trigger_ready_now"]
    assert out["trigger_reason"]=="gap_go_pmh_break"


@pytest.mark.parametrize("field,value", [
    ("invalidation_level", None),
    ("invalidation_level", "malformed"),
    ("invalidation_level", True),
    ("invalidation_level", 5.7),
    ("stop_level", True),
    ("stop_level", 6.2),
])
def test_canonical_gap_go_requires_its_own_valid_price_geometry(field, value):
    """A malformed serialized candidate cannot inherit geometry from its candle."""
    data = source()
    setup = bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    clock = data.observed_at_utc
    setup["execution_stream"] = {"observed_at_utc": clock.isoformat(),
        "execution_trigger_timeframe": "10s", "stream_provenance": "PRESENT"}
    setup[field] = value
    candle = replace(data.candles[-1], timestamp=clock-timedelta(seconds=1))
    result = TriggerEngine().evaluate_triggers(symbol="GAPX", candles=[candle],
        setups=[setup], levels={}, structure={})[0]

    assert result["trigger_reason"] == "gap_go_invalid_canonical_contract"
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_event_emitted"] is False
    if field == "invalidation_level" and value in (None, "malformed"):
        assert result["invalidation_price_reference"] is None


@pytest.mark.parametrize("malformed",["malformed",["malformed"],1,[],0,None])
def test_malformed_execution_stream_is_an_explicit_block(malformed):
    data=source()
    setup=bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    setup["execution_stream"]=malformed
    out=TriggerEngine().evaluate_triggers(symbol="GAPX",candles=data.candles,
        setups=[setup],levels={},structure={})[0]
    assert not out["trigger_ready_now"]
    assert out["trigger_state"]=="BLOCKED"
    assert out["trigger_reason"]=="gap_go_invalid_execution_stream"


def test_timeless_component_input_retains_unknown_timestamps_and_entry_block():
    data = source()
    timeless = replace(data, observed_at_utc=None, timeframe_provenance={},
        candles=[replace(candle, timestamp=None) for candle in data.candles[-4:]])
    result = GapGoPattern().evaluate(timeless)
    assert result.detected
    assert result.setup_metadata["source_timestamps"] == [None]*4
    assert result.setup_metadata["observed_at_utc"] is None
    assert result.stop_level is None and result.invalidation_level is None
    assert validate_entry_contract(result)==(False,"gap_go_structural_stop_authority_missing")
    assert bridge(result)==[]


def test_missing_timestamp_with_runtime_clock_remains_rejected():
    data=source(); bars=list(data.candles); bars[0]=replace(bars[0],timestamp=None)
    result=GapGoPattern().evaluate(replace(data,candles=bars))
    assert not result.detected
    assert result.rejection_reason == "GAP_GO_INVALID_CANDLE_TIMESTAMPS"


@pytest.mark.parametrize("separation", [1, 9, 10, 11, 20, 60])
def test_gap_go_hold_requires_adjacent_witnesses_but_allows_intrabar_execution(separation):
    data = source("BREAK_AND_HOLD")
    clock = data.observed_at_utc
    setup = bridge(synthetic_complete(GapGoPattern().evaluate(data)))[0]
    setup["execution_stream"] = {"observed_at_utc": clock.isoformat(),
                                 "execution_trigger_timeframe": "10s", "stream_provenance": "PRESENT"}
    current = replace(data.candles[-1], timestamp=clock-timedelta(seconds=1))
    previous = replace(current, timestamp=current.timestamp-timedelta(seconds=separation))
    out, = TriggerEngine().evaluate_triggers(symbol="GAPX", candles=[previous, current],
        setups=[setup], levels={}, structure={})
    assert out["trigger_event_emitted"] is (separation == 10)
    if separation != 10:
        assert out["trigger_state"] == "BLOCKED"
        assert out["trigger_reason"] == "gap_go_execution_cross_history_missing"


@pytest.mark.parametrize("field,alias", [
    ("premarket_high", "PREMARKET_HIGH"), ("hod", "HOD"), ("prior_close", "PRIOR_CLOSE"),
])
@pytest.mark.parametrize("invalid", [True, False, 0, "bad", 10**400])
def test_gap_go_rejects_malformed_supplied_reference_even_with_valid_alias(field, alias, invalid):
    data = source()
    levels = replace(data.levels, **{field: invalid}, key_levels={alias: getattr(data.levels, field)})
    result = GapGoPattern().evaluate(replace(data, levels=levels))
    assert not result.detected and result.rejection_reason == "GAP_GO_INVALID_LEVEL_CONTEXT"


@pytest.mark.parametrize("field,invalid", [
    ("rvol", True), ("spread", False), ("float_millions", True),
    ("float_millions", "bad"), ("rvol", 10**400),
])
def test_gap_go_rejects_malformed_supplied_liquidity(field, invalid):
    data = source()
    liquidity = replace(data.liquidity_context, **{field: invalid})
    result = GapGoPattern().evaluate(replace(data, liquidity_context=liquidity))
    assert not result.detected and result.rejection_reason == "GAP_GO_INVALID_LIQUIDITY_CONTEXT"


@pytest.mark.parametrize("bad", [False, 0, "invalid", 10**400])
def test_invalid_opening_reference_cannot_fall_back_to_generic_range(bad):
    data = source("BREAK_AND_HOLD")
    levels = replace(data.levels, key_levels={"OPENING_RANGE_HIGH": bad, "BREAKOUT_RANGE_UPPER": 5.8})
    result = GapGoPattern().evaluate(replace(data, levels=levels))
    assert not result.detected and result.rejection_reason == "GAP_GO_INVALID_LEVEL_CONTEXT"


def test_gap_go_absent_reference_can_still_use_alias_without_granting_entry():
    data = source()
    levels = replace(data.levels, premarket_high=None, key_levels={"PREMARKET_HIGH": 5.7})
    result = GapGoPattern().evaluate(replace(data, levels=levels))
    assert result.detected and result.trigger_type == "PMH_BREAK" and result.trigger_level == 5.7
    assert validate_entry_contract(result) == (False, "gap_go_structural_stop_authority_missing")
    assert bridge(result) == []


@pytest.mark.parametrize("family", ["GAP_CONTINUATION", " gap_go ", " gap_continuation "])
def test_alias_cannot_escape_structural_veto_in_intent_policy(family):
    from src.strategies.ross_momentum.decision_policy import build_trade_intents
    from src.strategies.ross_momentum.patterns.pattern_evaluator import PatternEvaluationSummary

    result = replace(GapGoPattern().evaluate(source()), setup_family_id=family)
    summary = PatternEvaluationSummary([result], result, None, False, "", [])
    assert build_trade_intents("ROSS", "GAPX", summary, trigger_ready_now=True) == []
    assert validate_entry_contract(result) == (False, "gap_go_structural_stop_authority_missing")


@pytest.mark.parametrize("metadata", [
    {"canonical_setup_id": "GAP_GO"},
    {"requested_setup_ids": ["ORB", "gap-continuation"]},
])
def test_serialized_gap_identity_cannot_inherit_other_family_permission(metadata):
    from dataclasses import asdict
    result = replace(GapGoPattern().evaluate(source()), setup_family_id="ORB",
                     pattern_name="ORB", setup_id="P_ORB", setup_metadata=metadata)
    assert validate_entry_contract(asdict(result)) == (False, "gap_go_structural_stop_authority_missing")


def test_gap_display_name_with_conflicting_orb_ids_is_still_blocked():
    result = replace(GapGoPattern().evaluate(source()), setup_family_id="ORB",
                     setup_id="P_ORB", setup_metadata={})
    assert result.pattern_name == "Gap & Go"
    assert validate_entry_contract(result) == (False, "gap_go_structural_stop_authority_missing")


@pytest.mark.parametrize("name", ["trend_up", "impulse_active", "consolidation_active",
                                  "compression_active", "continuation_pressure"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, 0.1, 2, "unknown", []])
def test_bad_structure_flag_cannot_enable_gap_or_fall_back_to_candles(name, value):
    for context in ({name: value}, {"trend_up": True, name: value}):
        result = GapGoPattern().evaluate(replace(source(), news_context=context))
        assert not result.detected
        assert result.rejection_reason == "GAP_GO_INVALID_STRUCTURE_CONTEXT"


@pytest.mark.parametrize("value", [True, 1, 1.0, " active ", "YES", "true"])
def test_explicit_gap_structure_preserves_supported_true_values(value):
    assert GapGoPattern().evaluate(replace(source(), news_context={"trend_up": value})).detected


@pytest.mark.parametrize("value", [False, 0, 0.0, "inactive", "no", "false"])
def test_explicit_negative_gap_structure_prevents_candle_fallback(value):
    result = GapGoPattern().evaluate(replace(source(), news_context={"trend_up": value}))
    assert not result.detected and result.rejection_reason == "WEAK_STRUCTURE"


@pytest.mark.parametrize("name", ["ema9", "vwap"])
@pytest.mark.parametrize("value", [True, -1, 0, "bad", float("nan"), 10**400])
def test_gap_invalid_trend_reference_rejected_before_tags_or_fallback(name, value):
    data = source()
    indicators = replace(data.indicators, **{name: value})
    for context in ({}, {"trend_up": True}):
        result = GapGoPattern().evaluate(replace(data, indicators=indicators, news_context=context))
        assert not result.detected and result.rejection_reason == "GAP_GO_INVALID_INDICATOR_CONTEXT"


@pytest.mark.parametrize("remove,changes", [
    (("source",), {}),
    ((), {"source": "legacy"}),
    (("source", "quality_flags", "stop_level", "invalidation_level"), {}),
    (("source", "canonical_result_index"), {}),
    (("source", "canonical_result_index", "quality_flags", "invalidation_level", "stop_level"), {}),
    (("source", "canonical_result_index", "quality_flags", "execution_stream"), {}),
    (("source", "canonical_result_index", "quality_flags", "setup_metadata"), {}),
    ((), {"required_trigger_types": True}),
    ((), {"required_trigger_types": ["CONFIDENCE_GATE"]}),
    (("canonical_result_index",), {}),
    ((), {"canonical_result_index": -1}),
    ((), {"canonical_result_index": False}),
    ((), {"canonical_result_index": "0"}),
    ((), {"setup_family_id": "GAP_CONTINUATION"}),
    ((), {"setup_family_id": "P_GAP_GO"}),
    ((), {"setup_family_id": "Gap & Go"}),
    ((), {"setup_family_id": "gap-continuation"}),
    ((), {"setup_family_id": "PREMARKET_HIGH_BREAK"}),
    (("required_trigger_types",), {}),
    ((), {"required_trigger_types": []}),
    ((), {"required_trigger_types": ["PMH_BREAK", "HOD_BREAK"]}),
    ((), {"quality_flags": True}),
    ((), {"quality_flags": 1}),
    (("source", "canonical_result_index"), {"quality_flags": [[]]}),
])
def test_gap_occurrence_cannot_downgrade_to_legacy_trigger(remove, changes):
    data = source()
    result = synthetic_complete(GapGoPattern().evaluate(data))
    setup = bridge(result)[0]
    clock = data.observed_at_utc
    setup["execution_stream"] = {"observed_at_utc": clock.isoformat(),
                                 "execution_trigger_timeframe": "10s", "stream_provenance": "PRESENT"}
    for field in remove:
        setup.pop(field)
    setup.update(changes)
    candle = replace(data.candles[-1], timestamp=clock-timedelta(seconds=1))
    out, = TriggerEngine().evaluate_triggers(symbol="GAPX", candles=[candle],
        setups=[setup], levels={"premarket_high": 5.7}, structure={})
    assert out["trigger_event_emitted"] is False
    assert out["trigger_state"] == "BLOCKED"
    assert out["trigger_reason"] == "gap_go_invalid_occurrence"
    assert V1.__new__(V1)._candidate_trigger_readiness(0, result, [out])[0] is False
    if "invalidation_level" in remove:
        assert out["invalidation_price_reference"] is None


@pytest.mark.parametrize("change", [
    {"trigger_price_reference": 5.8}, {"trigger_price_reference": None, "trigger_level": 5.7},
    {"stop_price_reference": 4.95}, {"stop_price_reference": None},
    {"stop_price_reference": True}, {"invalidation_price_reference": 5.0},
])
def test_gap_selected_trade_preserves_all_three_prices(change):
    data = source()
    result = synthetic_complete(GapGoPattern().evaluate(data))
    if change.get("stop_price_reference") is True:
        result = replace(result, stop_level=1.0)
    payload = dict(trigger_price_reference=result.trigger_level,
                   stop_price_reference=result.stop_level,
                   invalidation_price_reference=result.invalidation_level)
    assert V1._build_trade_from_pattern(result, data, selected_contract=result,
        selected_trigger=payload) == (5.7, result.stop_level)
    reasons = []
    assert V1._build_trade_from_pattern(result, data, selected_contract=result,
        selected_trigger=payload | change, rejection_reasons=reasons) is None
    assert reasons == ["selected_level_authority_mismatch"]


def test_gap_selected_trade_requires_own_contract_even_with_complete_trigger():
    data = source()
    result = GapGoPattern().evaluate(data)
    payload = dict(trigger_price_reference=5.7, stop_price_reference=5.0,
                   invalidation_price_reference=5.1)
    for contract in (None, result):
        assert V1._build_trade_from_pattern(result, data, selected_contract=contract,
            selected_trigger=payload) is None


@pytest.mark.parametrize("variant", ["PMH_BREAK", "HOD_BREAK", "BREAK_AND_HOLD"])
def test_one_dollar_reference_cannot_be_a_boolean(variant):
    contract = synthetic_complete(GapGoPattern().evaluate(source(variant)))
    metadata = dict(contract.setup_metadata, trigger_reference_level=1.0)
    valid = replace(contract, trigger_level=1.0, stop_level=.92,
                    invalidation_level=.95, setup_metadata=metadata)
    assert validate_entry_contract(valid) == (True, "ok")
    spoofed = replace(valid, setup_metadata=dict(metadata, trigger_reference_level=True))
    assert validate_entry_contract(spoofed) == (False, "gap_go_trigger_reference_mismatch")


def test_gap_log_reports_final_quality_veto(capsys):
    data = source("BREAK_AND_HOLD")
    clock = data.observed_at_utc
    setup, = bridge(synthetic_complete(GapGoPattern().evaluate(data)))
    setup["execution_stream"] = {"observed_at_utc": clock.isoformat(),
                                 "execution_trigger_timeframe": "10s", "stream_provenance": "PRESENT"}
    current = replace(data.candles[-1], timestamp=clock-timedelta(seconds=1))
    previous = replace(current, timestamp=current.timestamp-timedelta(seconds=10))
    for blocked in (False, True):
        item = dict(setup, quality_flags=["BLOCKED"]) if blocked else setup
        result, = TriggerEngine().evaluate_triggers(symbol="GAPX", candles=[previous, current],
            setups=[item], levels={}, structure={})
        assert result["trigger_event_emitted"] is not blocked
        logs = [line for line in capsys.readouterr().out.splitlines() if "[TRIGGER][GAP_GO]" in line]
        assert len(logs) == 1 and logs[0].endswith(f"fired={not blocked}")
