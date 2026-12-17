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
        "canonical_result_index": 0,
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


def _indexed_setup(index=1):
    start = datetime(2026, 10, 20, 15, 15, tzinfo=timezone.utc)
    setup = {
        "source": "canonical_pattern_result",
        "ross_occurrence_authority": True,
        "canonical_result_index": index,
        "setup_family_id": "CUP_HANDLE",
        "setup_detected": True,
        "trigger_level": 10.0,
        "stop_level": 9.8,
        "invalidation_level": 9.8,
        "execution_stream": {
            "observed_at_utc": (start + timedelta(seconds=2)).isoformat(),
            "execution_trigger_timeframe": "10s",
            "stream_provenance": "PRESENT",
            "scope": {"id": 1},
        },
    }
    candles = [
        Candle(9.95, 10.0, 9.91, 9.97, 900, start - timedelta(seconds=10)),
        Candle(10.06, 10.14, 10.05, 10.10, 1200, start),
    ]
    return setup, candles


def _evaluate_batch(setups, candles=None):
    if candles is None:
        _, candles = _indexed_setup()
    return TriggerEngine().evaluate_triggers(
        symbol="TEST", setups=setups, candles=candles, levels={}, structure={})


def test_detection_and_registered_readiness_are_literal(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_setup()
    false_detection = dict(setup, setup_detected="true", canonical_result_index=0)
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: {
        "trigger_state": "FIRED", "trigger_ready_now": "true",
        "trigger_event_emitted": True,
    })
    result, = _evaluate_batch([false_detection, setup], candles)
    assert result["canonical_result_index"] == 1
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_ready_now"] is False
    assert result["trigger_event_emitted"] is False


@pytest.mark.parametrize("field", ["trigger_level", "stop_level", "invalidation_level"])
@pytest.mark.parametrize("bad", [True, float("inf"), float("nan"), 10**400, -1, 0])
def test_bad_indexed_level_cannot_consume_valid_peer(field, bad):
    peer, candles = _indexed_setup()
    damaged = dict(peer, canonical_result_index=0, **{field: bad})
    blocked, valid = _evaluate_batch([damaged, peer], candles)
    assert blocked["trigger_state"] == "BLOCKED"
    assert blocked["trigger_ready_now"] is False
    assert blocked["trigger_event_emitted"] is False
    assert valid["trigger_state"] == "FIRED"
    assert valid["canonical_result_index"] == 1


@pytest.mark.parametrize("changes", [
    {"execution_stream": None},
    {"source": "legacy_detector"},
    {"canonical_result_index": None},
    {"canonical_result_index": True},
    {"canonical_result_index": -1},
])
def test_indexed_setup_cannot_lose_occurrence_authority(changes):
    peer, candles = _indexed_setup()
    damaged = dict(peer, canonical_result_index=0)
    damaged.update(changes)
    damaged = {key: value for key, value in damaged.items() if value is not None}
    blocked, valid = _evaluate_batch([damaged, peer], candles)
    assert blocked["trigger_state"] == "BLOCKED"
    assert blocked["trigger_event_emitted"] is False
    assert valid["trigger_event_emitted"] is True
    assert valid["canonical_result_index"] == 1


def test_missing_registered_event_is_synthesized_for_ready_native_evaluator(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_setup()
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: {
        "trigger_state": "FIRED",
        "trigger_ready_now": True,
    })
    result, = _evaluate_batch([setup], candles)
    assert result["trigger_state"] == "FIRED"
    assert result["trigger_ready_now"] is True
    assert result["trigger_event_emitted"] is True


@pytest.mark.parametrize("state,ready,emitted", [
    ("BLOCKED", True, True),
    ("INVALIDATED", True, True),
    ("FIRED", True, False),
    ("FIRED", False, True),
])
def test_contradictory_registered_state_cannot_emit(monkeypatch, state, ready, emitted):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_setup()
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: {
        "trigger_state": state,
        "trigger_ready_now": ready,
        "trigger_event_emitted": emitted,
    })
    result, = _evaluate_batch([setup], candles)
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_ready_now"] is False
    assert result["trigger_event_emitted"] is False
    assert result["trigger_reason"] == "registered_trigger_state_conflict"


@pytest.mark.parametrize("fault", [
    "source", "index", "stream", "event", "trigger", "stop", "invalidation",
])
def test_indexed_evaluator_cannot_rewrite_selected_occurrence(monkeypatch, fault):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    peer, candles = _indexed_setup()
    peer["canonical_result_index"] = 0
    original_stream = peer["execution_stream"]

    def evaluate(*_):
        payload = {
            "trigger_state": "FIRED",
            "trigger_ready_now": True,
            "trigger_event_emitted": True,
            "source": peer["source"],
            "setup_family_id": peer["setup_family_id"],
            "canonical_result_index": peer["canonical_result_index"],
            "execution_stream": original_stream,
            "trigger_price_reference": peer["trigger_level"],
            "stop_price_reference": peer["stop_level"],
            "invalidation_price_reference": peer["invalidation_level"],
        }
        payload.update({
            "source": {"source": "legacy_detector"},
            "index": {"canonical_result_index": 99},
            "stream": {"execution_stream": dict(original_stream, execution_trigger_timeframe="1m")},
            "event": {"trigger_event_emitted": False},
            "trigger": {"trigger_price_reference": 0},
            "stop": {"stop_price_reference": -1},
            "invalidation": {"invalidation_price_reference": float("nan")},
        }[fault])
        return payload

    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", evaluate)
    result, = _evaluate_batch([peer], candles)
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_ready_now"] is False
    assert result["trigger_event_emitted"] is False
    assert peer["execution_stream"] is original_stream
    assert peer["execution_stream"]["scope"] == {"id": 1}


def test_blocked_or_invalidated_setup_vetoes_ready_receipt():
    peer, candles = _indexed_setup()
    blocked, invalidated, valid = _evaluate_batch([
        dict(peer, canonical_result_index=0, quality_flags=["BLOCKED"]),
        dict(peer, canonical_result_index=2, quality_flags=["NEAR_INVALIDATION"]),
        peer,
    ], candles)
    assert blocked["trigger_state"] == "BLOCKED"
    assert invalidated["trigger_state"] == "INVALIDATED"
    assert not blocked["trigger_event_emitted"] and not invalidated["trigger_event_emitted"]
    assert valid["trigger_event_emitted"] is True


def test_incomplete_canonical_tuple_precedes_missing_last_close():
    setup, _ = _indexed_setup()
    del setup["canonical_result_index"]
    result, = _evaluate_batch([setup], candles=[])
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_reason"] == "invalid_occurrence"
    assert result["trigger_event_emitted"] is False


def test_non_ross_canonical_stream_without_index_keeps_legacy_compatibility(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_setup()
    setup.pop("canonical_result_index")
    setup.pop("ross_occurrence_authority")
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: {
        "trigger_state": "FIRED",
        "trigger_ready_now": True,
        "trigger_event_emitted": True,
        "trigger_price_reference": 10.0,
        "stop_price_reference": 9.8,
        "invalidation_price_reference": 9.8,
    })
    result, = _evaluate_batch([setup], candles)
    assert result["trigger_state"] == "FIRED"
    assert result["trigger_ready_now"] is True
    assert result["trigger_event_emitted"] is True


def test_missing_indexed_evaluator_result_never_falls_back(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_setup()
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: None)
    result, = _evaluate_batch([setup], candles)
    assert result["trigger_reason"] == "indexed_trigger_mapping_missing"
    assert result["trigger_ready_now"] is False
    assert result["trigger_event_emitted"] is False


def test_unindexed_legacy_registered_trigger_remains_supported(monkeypatch):
    from src.strategies.common.triggers.trigger_registry import TRIGGER_EVALUATOR_REGISTRY

    setup, candles = _indexed_setup()
    setup = {key: value for key, value in setup.items()
             if key not in {"ross_occurrence_authority", "canonical_result_index",
                                "source", "execution_stream"}}
    monkeypatch.setitem(TRIGGER_EVALUATOR_REGISTRY, "CUP_HANDLE", lambda *_: {
        "trigger_state": "FIRED",
        "trigger_ready_now": True,
        "trigger_event_emitted": True,
        "trigger_price_reference": 10.0,
        "stop_price_reference": 9.8,
        "invalidation_price_reference": 9.9,
    })
    result, = _evaluate_batch([setup], candles)
    assert result["trigger_state"] == "FIRED"
    assert result["trigger_event_emitted"] is True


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
    ({"canonical_result_index": 0, "execution_stream": None}, "invalid_execution_context"),
    ({"ross_occurrence_authority": True}, "invalid_occurrence"),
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
