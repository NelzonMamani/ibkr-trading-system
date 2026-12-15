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
        "setup_metadata": {"structure_completed_at": start.isoformat()},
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
