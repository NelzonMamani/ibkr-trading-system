"""Offline plumbing only. The detector still has no authorised GAP_GO stop."""
from dataclasses import replace
from datetime import timedelta

import pytest

from src.core.engines.trigger_engine import TriggerEngine
from src.setup_engine.setup_families.ross_families import GapGoPattern
from test_gap_go_structural_handoff import bridge, source, synthetic_complete


@pytest.mark.parametrize("variant", ["PMH_BREAK", "HOD_BREAK", "BREAK_AND_HOLD"])
@pytest.mark.parametrize("close", [5.10, 5.09, 5.00, 4.99, None],
                         ids=["at-invalidation", "between-invalidation-and-stop",
                              "at-stop", "below-stop", "valid-close-control"])
def test_gap_go_invalidating_close_overrides_breakout_high(variant, close):
    inputs = source(variant)
    contract = synthetic_complete(GapGoPattern().evaluate(inputs))
    setup, = bridge(contract)
    clock = inputs.observed_at_utc
    setup["execution_stream"] = {
        "observed_at_utc": clock.isoformat(),
        "execution_trigger_timeframe": "10s",
        "stream_provenance": "PRESENT",
    }
    reference = contract.trigger_level
    previous = replace(inputs.candles[-1], timestamp=clock - timedelta(seconds=20),
                       open=reference, high=reference, low=reference, close=reference)
    final = reference if close is None else close
    current = replace(previous, timestamp=clock - timedelta(seconds=10),
                      high=reference + 0.02, low=final, close=final)
    result, = TriggerEngine().evaluate_triggers(
        symbol="GAPX", candles=[previous, current], setups=[setup],
        levels={"premarket_low": 4.0}, structure={},
    )
    assert result["trigger_price_reference"] == reference
    assert result["stop_price_reference"] == 5.00
    assert result["invalidation_price_reference"] == 5.10
    assert result["trigger_ready_now"] is (close is None)
    assert result["trigger_event_emitted"] is (close is None)
    if close is not None:
        assert result["trigger_reason"] == "at_or_below_invalidation"
        assert "NEAR_INVALIDATION" in result["trigger_quality_flags"]
