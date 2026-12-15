from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.core.engines.trigger_engine import TriggerEngine
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.triggers.trigger_cup_handle import evaluate_cup_handle_trigger
from src.strategies.common.triggers.trigger_ema_pullback import evaluate_ema_pullback_trigger
from src.strategies.common.triggers.trigger_key_level_break import evaluate_key_level_break_trigger
from src.strategies.common.triggers.trigger_momentum_reclaim import evaluate_momentum_reclaim_trigger
from src.strategies.common.triggers.trigger_stair_step import evaluate_stair_step_trigger
from src.strategies.common.triggers.trigger_vwap_pullback import evaluate_vwap_pullback_trigger


@pytest.mark.parametrize("family,trigger_type", [
    ("PREMARKET_HIGH_BREAK", "XL_PREMARKET_HIGH_BREAK"),
    ("HOD_BREAK", "XL_HOD_BREAK"),
    ("KEY_LEVEL_BREAK", "XL_KEY_LEVEL_BREAK"),
    ("CUP_HANDLE", "XL_CUP_HANDLE_BREAK"),
])
@pytest.mark.parametrize("timeframe,seconds", [("10s", 10), ("1m", 60), ("5m", 300)])
def test_native_trigger_requires_adjacent_candles_for_its_cross(family, trigger_type, timeframe, seconds):
    start = datetime(2026, 10, 20, 14, 15, tzinfo=timezone.utc)
    step = timedelta(seconds=seconds)
    previous = Candle(9.95, 10.00, 9.91, 9.97, 900, timestamp=start - step)
    current = Candle(10.02, 10.14, 10.01, 10.10, 1200, timestamp=start)
    setup = {
        "source": "canonical_pattern_result",
        "setup_family_id": family,
        "setup_detected": True,
        "required_trigger_types": [trigger_type],
        "trigger_level": 10.0,
        "stop_level": 9.80,
        "invalidation_level": 9.80,
        "execution_stream": {
            "observed_at_utc": (start + timedelta(seconds=3)).isoformat(),
            "stream_provenance": "PRESENT",
            "execution_trigger_timeframe": timeframe,
        },
    }

    def evaluate(candles):
        return TriggerEngine().evaluate_triggers(symbol="TEST", candles=candles, setups=[setup],
            levels={"rvol": 2.0}, structure={})[0]

    earlier = replace(previous, timestamp=start - 5 * step)
    assert evaluate([earlier, previous, current])["trigger_ready_now"]
    previous = replace(previous, timestamp=start - 2 * step)
    result = evaluate([previous, current])
    assert not result["trigger_ready_now"]
    assert result["trigger_reason"].endswith("execution_cross_history_missing")

    if family == "PREMARKET_HIGH_BREAK":
        current = replace(current, low=9.99)
        result = evaluate([previous, current])
        assert result["trigger_ready_now"]
        assert result["trigger_reason"] == "pmh_reclaim_confirmed"


@pytest.mark.parametrize("evaluate,prefix", [
    (evaluate_cup_handle_trigger, "cup_handle_"),
    (evaluate_key_level_break_trigger, "key_level_break_"),
    (evaluate_ema_pullback_trigger, "ema_pullback_"),
    (evaluate_vwap_pullback_trigger, "vwap_pullback_"),
    (evaluate_stair_step_trigger, "stair_step_"),
    (evaluate_momentum_reclaim_trigger, "momentum_reclaim_"),
])
@pytest.mark.parametrize("occurrence,reason", [
    ({"canonical_result_index": 0}, "invalid_execution_context"),
    ({"canonical_result_index": True}, "invalid_occurrence"),
    ({"canonical_result_index": -1}, "invalid_occurrence"),
    ({"canonical_result_index": 0, "source": "legacy_detector"}, "invalid_occurrence"),
])
def test_indexed_trigger_cannot_lose_native_timing_authority(evaluate, prefix, occurrence, reason):
    start = datetime(2026, 10, 20, 14, 15, tzinfo=timezone.utc)
    candles = [
        Candle(9.95, 10.00, 9.91, 9.97, 900, timestamp=start - timedelta(minutes=1)),
        Candle(10.02, 10.14, 10.01, 10.10, 1200, timestamp=start),
    ]
    payload = {
        "source": "canonical_pattern_result",
        "trigger_level": 10.0,
        "stop_level": 9.80,
        "invalidation_level": 9.80,
        **occurrence,
    }
    result = evaluate(payload, {"candles": candles, "rvol": 2.0})
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_ready_now"] is False
    assert result["trigger_reason"] == prefix + reason


@pytest.mark.parametrize("evaluate,prefix", [
    (evaluate_cup_handle_trigger, "cup_handle_"),
    (evaluate_key_level_break_trigger, "key_level_break_"),
    (evaluate_ema_pullback_trigger, "ema_pullback_"),
    (evaluate_vwap_pullback_trigger, "vwap_pullback_"),
    (evaluate_stair_step_trigger, "stair_step_"),
    (evaluate_momentum_reclaim_trigger, "momentum_reclaim_"),
])
@pytest.mark.parametrize("minutes,ready", [(1, True), (2, False)])
def test_indexed_trigger_retains_valid_and_stale_cadence(evaluate, prefix, minutes, ready):
    start = datetime(2026, 10, 20, 14, 15, tzinfo=timezone.utc)
    candles = [
        Candle(9.95, 10.00, 9.91, 9.97, 900, timestamp=start - timedelta(minutes=minutes)),
        Candle(10.02, 10.14, 10.01, 10.10, 1200, timestamp=start),
    ]
    payload = {
        "source": "canonical_pattern_result",
        "canonical_result_index": 0,
        "setup_metadata": {"structure_completed_at": start.isoformat()},
        "trigger_level": 10.0,
        "stop_level": 9.80,
        "invalidation_level": 9.80,
        "execution_stream": {
            "observed_at_utc": (start + timedelta(seconds=3)).isoformat(),
            "stream_provenance": "PRESENT",
            "execution_trigger_timeframe": "1m",
        },
    }
    result = evaluate(payload, {"candles": candles, "rvol": 2.0})
    assert result["trigger_ready_now"] is ready
    if not ready:
        assert result["trigger_reason"] == prefix + "execution_cross_history_missing"


@pytest.mark.parametrize("evaluate", [
    evaluate_cup_handle_trigger,
    evaluate_key_level_break_trigger,
    evaluate_ema_pullback_trigger,
    evaluate_vwap_pullback_trigger,
    evaluate_stair_step_trigger,
    evaluate_momentum_reclaim_trigger,
])
def test_unindexed_legacy_trigger_keeps_no_stream_compatibility(evaluate):
    start = datetime(2026, 10, 20, 14, 15, tzinfo=timezone.utc)
    candles = [
        Candle(9.95, 10.00, 9.91, 9.97, 900, timestamp=start - timedelta(minutes=1)),
        Candle(10.02, 10.14, 10.01, 10.10, 1200, timestamp=start),
    ]
    result = evaluate({
        "trigger_level": 10.0,
        "stop_level": 9.80,
        "invalidation_level": 9.80,
    }, {"candles": candles, "rvol": 2.0})
    assert result["trigger_ready_now"] is True


def _evaluate_batch(setups, *, low=10.05, close=10.10):
    candles = [Candle(9.95, 10.00, 9.91, 9.97, 900),
               Candle(10.06, 10.14, low, close, 1200)]
    return TriggerEngine().evaluate_triggers(symbol="TEST", candles=candles,
        setups=setups, levels={}, structure={})


@pytest.mark.parametrize("field", ["trigger_level", "stop_level", "invalidation_level"])
@pytest.mark.parametrize("bad", [True, float("inf"), float("nan"), 10**400, -1, 0])
def test_bad_cup_occurrence_does_not_consume_a_valid_peer(field, bad):
    peer, candles = _indexed_cup()
    invalid = dict(peer, canonical_result_index=0, **{field: bad})
    rejected, fired = TriggerEngine().evaluate_triggers(symbol="TEST", setups=[invalid, peer],
        candles=candles, levels={}, structure={})
    assert rejected["trigger_state"] == "BLOCKED"
    assert not rejected["trigger_ready_now"] and not rejected["trigger_event_emitted"]
    assert fired["trigger_state"] == "FIRED" and fired["canonical_result_index"] == 1
    assert (fired["stop_price_reference"], fired["invalidation_price_reference"]) == (9.8, 9.9)


def test_native_invalidation_survives_trigger_handoff_after_recovery():
    setup = dict(setup_family_id="MOMENTUM_RECLAIM", trigger_level=10.,
                 invalidation_level=9.9, stop_level=9.9)
    result, = _evaluate_batch([setup], low=9.88)
    assert result["trigger_state"] == "INVALIDATED"
    assert result["trigger_reason"] == "shakeout_low_lost"
    assert not result["trigger_event_emitted"] and not result["trigger_ready_now"]


def test_blocked_setup_cannot_emit_a_ready_trigger_or_mask_its_peer():
    setup = dict(setup_family_id="CUP_HANDLE", trigger_level=10., stop_level=9.8)
    blocked, peer = _evaluate_batch([dict(setup, quality_flags=["BLOCKED"]), setup])
    assert blocked["trigger_state"] == "BLOCKED"
    assert not blocked["trigger_ready_now"] and not blocked["trigger_event_emitted"]
    assert "FIRED" not in blocked["trigger_quality_flags"]
    assert peer["trigger_ready_now"] and peer["trigger_event_emitted"]


def test_cup_witness_must_follow_completed_handle_even_if_later_read():
    from test_cup_handle_pattern import _inputs, _valid_cup_handle
    from src.strategies.common.patterns.pattern_cup_handle import detect_cup_handle

    end = datetime(2026, 10, 20, 15, 15, tzinfo=timezone.utc)
    bars = [replace(bar, timestamp=end-timedelta(minutes=14-i))
            for i, bar in enumerate(_valid_cup_handle())]
    observed = end + timedelta(seconds=2)
    result = detect_cup_handle(replace(_inputs(bars), timeframe="1m", observed_at_utc=observed))
    assert result.detected and result.setup_metadata["structure_completed_at"] == end.isoformat()
    setup = dict(source="canonical_pattern_result", setup_family_id=result.setup_family_id,
                 trigger_level=result.trigger_level, stop_level=result.stop_level,
                 invalidation_level=result.invalidation_level, setup_metadata=result.setup_metadata,
                 execution_stream=dict(observed_at_utc=observed.isoformat(),
                                       execution_trigger_timeframe="10s", stream_provenance="PRESENT"))

    def cross(start):
        candles = [Candle(10.49, 10.51, 10.47, 10.50, 900, start-timedelta(seconds=10)),
                   Candle(10.50, 10.56, 10.50, 10.55, 1200, start)]
        return TriggerEngine().evaluate_triggers(symbol="TEST", setups=[setup], candles=candles,
                                                  levels={}, structure={})[0]

    setup["canonical_result_index"] = 0
    assert cross(end)["trigger_event_emitted"]
    assert cross(end - timedelta(seconds=10))["trigger_reason"] == "cup_handle_unconfirmed_structure"
    setup.pop("setup_metadata")
    assert cross(end)["trigger_state"] == "BLOCKED"
    for stamp in ("bad", end.replace(tzinfo=None).isoformat(), None):
        setup["setup_metadata"] = {"structure_completed_at": stamp}
        assert cross(end)["trigger_state"] == "BLOCKED"


@pytest.mark.parametrize("field,bad", [
    ("spread", True), ("spread", float("nan")), ("spread", -0.01),
    ("rvol", True), ("rvol", float("inf")), ("rvol", "bad"), ("rvol", 10**400),
])
def test_bad_liquidity_cannot_supply_a_native_cup_trigger(field, bad):
    from test_cup_handle_pattern import _inputs, _valid_cup_handle
    from src.strategies.common.patterns.pattern_cup_handle import detect_cup_handle

    data = _inputs(_valid_cup_handle())
    invalid = replace(data.liquidity_context, **{field: bad})
    result = detect_cup_handle(replace(data, liquidity_context=invalid))
    assert not result.detected and result.trigger_level is None


@pytest.mark.parametrize("flags", ["BLOCKED", True, [None], [["BLOCKED"]], [" blocked "]])
def test_bad_or_blocking_setup_flags_never_authorize_breakout(flags):
    setup = dict(setup_family_id="ABCD", trigger_level=10., stop_level=9.8)
    blocked, peer = _evaluate_batch([dict(setup, quality_flags=flags), setup])
    assert blocked["trigger_state"] == "BLOCKED" and not blocked["trigger_event_emitted"]
    assert peer["trigger_ready_now"]


def test_engine_preserves_invalidated_close_after_intrabar_high_and_discards_false_detection():
    setup = dict(setup_family_id="OPENING_DRIVE", trigger_level=10., stop_level=9.8,
                 invalidation_level=9.9)
    result, = _evaluate_batch([dict(setup, setup_detected="false"), setup], low=9.83, close=9.89)
    assert result["trigger_state"] == "INVALIDATED" and not result["trigger_event_emitted"]
    assert result["trigger_reason"] == "at_or_below_invalidation"
    assert "FIRED" not in result["trigger_quality_flags"]


def test_contradictory_registered_trigger_cannot_emit_event(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: {
        "trigger_state": "BLOCKED", "trigger_ready_now": True})
    result, = _evaluate_batch([dict(setup_family_id="CUP_HANDLE", trigger_level=10.)])
    assert result["trigger_state"] == "BLOCKED" and not result["trigger_ready_now"]
    assert result["trigger_reason"] == "registered_trigger_state_conflict"


def _indexed_cup():
    start = datetime(2026, 10, 20, 15, 15, tzinfo=timezone.utc)
    setup = dict(source="canonical_pattern_result", canonical_result_index=1,
                 setup_family_id="CUP_HANDLE", trigger_level=10., stop_level=9.8,
                 invalidation_level=9.9, setup_metadata={"structure_completed_at": start.isoformat()},
                 execution_stream=dict(observed_at_utc=(start + timedelta(seconds=2)).isoformat(),
                                       execution_trigger_timeframe="10s", stream_provenance="PRESENT"))
    candles = [Candle(9.95, 10., 9.91, 9.97, 900, start - timedelta(seconds=10)),
               Candle(10.06, 10.14, 10.05, 10.10, 1200, start)]
    return setup, candles


@pytest.mark.parametrize("fault", [
    "stream", "missing", "nested", "event", "stop", "flags", "flag_item", "flag_number",
    "index", "veto", "enriched", "boolean_stop",
    "trigger", "null_trigger", "invalidation", "null_invalidation",
])
def test_indexed_evaluator_cannot_rewrite_occurrence(monkeypatch, fault):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    peer, candles = _indexed_cup()
    peer["execution_stream"]["scope"] = {"id": 1}
    damaged = dict(peer, canonical_result_index=0)
    if fault in ("enriched", "boolean_stop"):
        damaged["stop_level"] = 1
    original = TRIGGER_EVALUATOR_REGISTRY["CUP_HANDLE"]

    def evaluate(setup, inputs):
        result = original(setup, inputs)
        if setup["canonical_result_index"] == 1:
            return result
        stream = setup["execution_stream"]
        if fault == "nested":
            stream["scope"]["id"] = True
            return dict(result, execution_stream=stream)
        return result | {
            "stream": dict(execution_stream=dict(stream, execution_trigger_timeframe="1m")),
            "missing": dict(execution_stream=None),
            "event": dict(trigger_event_emitted=False),
            "stop": dict(stop_level=9.2),
            "boolean_stop": dict(stop_price_reference=True),
            "trigger": dict(trigger_level=11.0),
            "null_trigger": dict(trigger_price_reference=None),
            "invalidation": dict(invalidation_price_reference=-1),
            "null_invalidation": dict(invalidation_price_reference=None),
            "flags": dict(trigger_quality_flags="BLOCKED"),
            "flag_item": dict(trigger_quality_flags=[None]),
            "flag_number": dict(trigger_quality_flags=1),
            "index": dict(canonical_result_index=False),
            "veto": dict(quality_flags=["BLOCKED"]),
            "enriched": dict(execution_stream=dict(stream, current_volume=1200)),
        }[fault]

    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", evaluate)
    first, second = TriggerEngine().evaluate_triggers(
        symbol="TEST", setups=[damaged, peer], candles=candles, levels={}, structure={})
    assert second["trigger_event_emitted"] is True
    assert type(peer["execution_stream"]["scope"]["id"]) is int
    if fault == "enriched":
        assert first["trigger_event_emitted"] and first["execution_stream"]["current_volume"] == 1200
    else:
        assert first["trigger_state"] == "BLOCKED" and not first["trigger_event_emitted"]
        assert first["execution_stream"] == peer["execution_stream"]


@pytest.mark.parametrize("changes", [{"execution_stream": None}, {"source": None},
                                     {"canonical_result_index": False}, {"canonical_result_index": -1}])
def test_indexed_cup_cannot_lose_native_timing_authority(changes):
    peer, candles = _indexed_cup()
    damaged = dict(peer, canonical_result_index=0) | changes
    damaged = {key: value for key, value in damaged.items() if value is not None}
    blocked, peer = TriggerEngine().evaluate_triggers(symbol="TEST", setups=[damaged, peer],
        candles=candles, levels={}, structure={})
    assert blocked["trigger_state"] == "BLOCKED" and not blocked["trigger_event_emitted"]
    assert peer["trigger_event_emitted"] and peer["canonical_result_index"] == 1


@pytest.mark.parametrize("family", ["HOD_BREAK", "BULL_FLAG", "PREMARKET_HIGH_BREAK"])
@pytest.mark.parametrize("fault", ["source", "stream", "index", "alias", "provenance"])
def test_indexed_dispatch_cannot_fall_back_to_generic_breakout(family, fault):
    peer, candles = _indexed_cup()
    damaged = dict(peer, canonical_result_index=0, setup_family_id=family)
    if fault == "source":
        damaged["source"] = "legacy_detector"
    elif fault == "stream":
        del damaged["execution_stream"]
    elif fault == "index":
        damaged["canonical_result_index"] = True
    elif fault == "alias":
        damaged["setup_family_id"] = "P_" + family
    else:
        damaged["execution_stream"] = dict(peer["execution_stream"], stream_provenance=[])
    blocked, valid = TriggerEngine().evaluate_triggers(
        symbol="TEST", setups=[damaged, peer], candles=candles, levels={"rvol": 2.0}, structure={})
    assert blocked["trigger_state"] == "BLOCKED"
    assert blocked["trigger_event_emitted"] is False
    assert valid["trigger_event_emitted"] and valid["canonical_result_index"] == 1


def test_missing_indexed_evaluator_result_cannot_fire_generic_trigger(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_cup()
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: None)
    result, = TriggerEngine().evaluate_triggers(
        symbol="TEST", setups=[setup], candles=candles, levels={}, structure={})
    assert result["trigger_reason"] == "indexed_trigger_mapping_missing"
    assert result["trigger_event_emitted"] is False
