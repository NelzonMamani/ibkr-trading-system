from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.core.engines.trigger_engine import TriggerEngine
from src.strategies.common.candles.candle_types import Candle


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
