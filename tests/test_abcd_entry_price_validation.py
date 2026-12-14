"""ABCD entry prices must be physically possible even in the minimal payload path."""
import pytest

from src.strategies.common.triggers.trigger_abcd_continuation import evaluate_abcd_continuation_trigger


@pytest.mark.parametrize("level", [True, False, 0, -0.5, "0", "-1", 10**400])
def test_bad_level_cannot_fire_with_timestamped_bar(level):
    from datetime import datetime, timezone

    stamp = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
    bar = dict(timestamp=stamp, open=1.1, high=1.4, low=1.05, close=1.3, volume=100)
    result = evaluate_abcd_continuation_trigger(
        dict(trigger_level=level, execution_stream={"observed_at_utc": stamp}), {"candles": [bar]}
    )
    assert result["trigger_state"] == "BLOCKED"
    assert result["trigger_ready_now"] is False


@pytest.mark.parametrize("high,close", [(1.1, 1.2), (True, 0.9), (1.2, True), (10**400, 1.1)])
def test_bad_minimal_prices_never_fire(high, close):
    result = evaluate_abcd_continuation_trigger(
        {"trigger_level": 0.8}, {"candles": [{"high": high, "close": close}]}
    )
    assert result["trigger_ready_now"] is False


@pytest.mark.parametrize("close,state", [(1.0, "ARMED"), (1.1, "FIRED")])
def test_valid_abcd_break_requires_strict_close(close, state):
    result = evaluate_abcd_continuation_trigger(
        {"trigger_level": 1.0}, {"candles": [{"high": 1.1, "close": close}]}
    )
    assert result["trigger_state"] == state
