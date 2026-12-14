"""Price and volume evidence must survive the registered key-level trigger."""
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.common.triggers.trigger_registry import resolve_trigger_evaluator


def evaluate(*, canonical=False, change=None, **levels):
    now = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
    bars = [
        dict(open=.97, high=.99, low=.96, close=.98, volume=900, timestamp=now-timedelta(minutes=2)),
        dict(open=.98, high=1.05, low=.97, close=1.04, volume=1100, timestamp=now-timedelta(minutes=1)),
    ]
    if change:
        index, name, value = change
        bars[index][name] = value
    payload = {"trigger_level": 1., **levels}
    if canonical:
        payload.update(source="canonical_pattern_result", execution_stream={
            "observed_at_utc": now, "execution_trigger_timeframe": "1MIN",
        })
    return resolve_trigger_evaluator("KEY_LEVEL_BREAK")(payload, {"candles": bars})


@pytest.mark.parametrize("field", ["trigger_level", "stop_level", "invalidation_level"])
@pytest.mark.parametrize("bad", [True, float("inf"), float("nan"), 10**400, -1, 0])
def test_bad_supplied_level_blocks_even_with_confirmed_candles(field, bad):
    result = evaluate(canonical=True, **{field: bad})
    assert result["trigger_state"] == "BLOCKED"
    assert not result["trigger_ready_now"]


@pytest.mark.parametrize("change", [
    (0, "close", 0), (1, "close", float("inf")), (1, "high", 1.01),
    (0, "volume", -1), (1, "volume", float("inf")), (1, "volume", "unknown"),
])
def test_bad_minimal_cross_cannot_fire(change):
    assert not evaluate(change=change)["trigger_ready_now"]


@pytest.mark.parametrize("canonical", [False, True])
def test_valid_key_break_preserves_optional_levels_and_volume_gate(canonical):
    result = evaluate(canonical=canonical)
    assert result["trigger_ready_now"] and result["invalidation_price_reference"] == 1.
    assert not evaluate(canonical=canonical, change=(1, "volume", 899))["trigger_ready_now"]
