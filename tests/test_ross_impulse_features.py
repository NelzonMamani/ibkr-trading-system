from datetime import datetime, timedelta, timezone
import json
import pytest
from src.strategies.ross_momentum.impulse_features import features

T = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)


def bar(i, o=None, c=None, v=10):
    start = T + timedelta(seconds=5 * i)
    if o is None:
        o = 100 + i
    if c is None:
        c = o + 1
    return dict(
        kind="TRADES_5S",
        connection_epoch=1,
        con_id=2,
        request_id=42,
        execution_allowed=False,
        symbol="A",
        start=str(int(start.timestamp())),
        received_utc=(start + timedelta(seconds=5.1)).isoformat(),
        volume=str(v),
        ohlc=[str(x / 100) for x in (o, max(o, c) + 1, min(o, c) - 1, c)],
    )


def now(n):
    return T + timedelta(seconds=n * 5 + 1)


def test_linear_path():
    x = features([bar(i) for i in range(35)], now(35), 5)
    assert x["bars"] == 35 and x["duration_s"] == 170
    assert not x["accelerating"] and x["velocity_r_s"] == pytest.approx(0.04)
    assert x["projected_r"] == pytest.approx(0.4)
    assert x["atr_cents"] == 3 and x["swing_low_cents"] == 131
    assert not x["below_vwap"] and not x["ema_break"] and not x["red_heavy"]
    assert "macd_fade" in x
    json.dumps(x, allow_nan=False)


def test_reversal():
    x = features([bar(i) for i in range(34)] + [bar(34, 134, 99, 11)], now(35), 3)
    assert x["red_heavy"] and x["ema_break"] and x["macd_fade"] and x["below_vwap"]
    assert x["duration_s"] == 0 and x["projected_r"] == -2


def test_acceleration_and_bound():
    rows = [bar(i) for i in range(4)] + [bar(4, 104, 160)]
    x = features(rows, now(5), 2)
    assert x["accelerating"] and x["projected_r"] == 2
    assert "below_vwap" not in x and "macd_fade" not in x


def test_exhaustion():
    rows = [bar(0, 105, 110), bar(1, 108, 109), dict(bar(2), ohlc=["1.08", "1.10", "1.07", "1.07"])]
    x = features(rows, now(3), 1)
    assert x["wick"] and x["stall"] and not x["red_heavy"]


def test_revision_as_of():
    rows = [bar(i) for i in range(5)]
    late = dict(bar(4), received_utc=now(5).isoformat(), volume="12")
    assert features(rows + [late], now(5), 1) == features(rows, now(5), 1)
    assert features(rows + [late], now(5) + timedelta(milliseconds=1), 1) == {}
    assert features(rows + [bar(4)], now(5), 1) == features(rows, now(5), 1)
    assert features(rows, now(7), 1) == {}


@pytest.mark.parametrize(
    "update",
    [
        dict(request_id=9),
        dict(connection_epoch=2),
        dict(con_id=4),
        dict(volume="0"),
        dict(volume="NaN"),
        dict(execution_allowed=True),
        dict(received_utc=T.isoformat()),
    ],
)
def test_no_bridge(update):
    rows = [bar(i) for i in range(5)]
    rows[2].update(update)
    x = features(rows, now(5), 1)
    assert x["bars"] == 2 and "velocity_r_s" not in x
    assert features(rows[:2] + rows[3:], now(5), 1) == x


def test_bad_args():
    for risk in (0, False, -2, 1.5):
        with pytest.raises(ValueError):
            features([], T, risk)
    with pytest.raises(ValueError):
        features([], T.replace(tzinfo=None), 1)
