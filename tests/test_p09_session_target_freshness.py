"""P09 must still have room to its nearer midpoint after the recovery bar."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.strategies.range_bound_fade import session_level_fades as fades


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("length,method", [
    (5, "OPENING_FIVE_MINUTE_FAILED_EXTENSION"),
    (60, "INITIAL_BALANCE_FAILED_EXTENSION"),
])
@pytest.mark.parametrize("reach", [10.89, 10.90, 10.95])
def test_session_recovery_must_not_already_touch_nearer_target(monkeypatch, side, length, method, reach):
    start = datetime(2026, 12, 14, 14, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(fades, "covered_regular_session_window",
                        lambda _: SimpleNamespace(current_open=start))

    def bar(i, op, high, low, close):
        if side == "SHORT":
            op, high, low, close = 22-op, 22-low, 22-high, 22-close
        return SimpleNamespace(timestamp=start + timedelta(minutes=i), volume=500,
                               open=op, high=high, low=low, close=close)

    bars = [bar(i, 11, 12, 10, 11) for i in range(length)]
    bars += [bar(length, 10.1, 10.15, 9.8, 9.9),
             bar(length+1, 9.95, reach, 9.9, 10.2)]
    rails = (10, 11.8) if side == "LONG" else (10.2, 12)
    result = fades.detect_session(method, side, bars, [rails]*len(bars), None,
                                  start + timedelta(minutes=len(bars)))
    if reach >= 10.90:
        assert result is None
    else:
        assert result == pytest.approx((10, 9.8, 10.9) if side == "LONG" else (12, 12.2, 11.1))
