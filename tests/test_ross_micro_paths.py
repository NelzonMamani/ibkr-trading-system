from datetime import datetime, timezone
import pytest
from tools.ross.micro_paths import study


def sample():
    def stamp(s):
        return datetime.fromtimestamp(s, timezone.utc).isoformat()
    rows = [dict(kind="CLOSE_10S", source="TRADES_5S", execution_allowed=False,
                 symbol="TEST", con_id=1, connection_epoch=1, request_id=2,
                 bar_close_utc=stamp(t), received_utc=stamp(t + .5),
                 ohlc=[10, 11, 9, 10], volume=100) for t in range(10, 61, 10)]
    rows[0]["ohlc"] = [9, 11, 9, 10]
    rows[1]["ohlc"] = [10, 10, 9, 9.5]
    rows[2].update(ohlc=[9.5, 12, 9, 11.5], volume=110, pullback_at_10s="CLOSED_ABOVE",
                   first_pullback_probe=dict(red_bars=1, held_above_at_5s=True, pullback_low=9))
    rows[3]["ohlc"] = [10, 90, 1, 10]
    return rows


def test_receipt_time_and_future_isolation():
    rows = sample()
    item, = study(rows + rows)
    assert item["comparison"] == "FULL_BREAK" and item["volume_expanded"]
    assert item["low_delta_cents"] == -250 and not item["below_base"]
    rows[-1]["ohlc"][2] = 8
    changed, = study(rows)
    assert changed["below_base"] and changed["comparison"] == item["comparison"]
    rows[2]["ohlc"][3] = 11
    assert next(study(rows))["comparison"] == "RED_HIGH_ONLY"


@pytest.mark.parametrize("change", ["missing", "replace", "conflict", "late"])
def test_unknown_path(change):
    rows = sample()
    if change == "missing":
        rows.pop(3)
    if change == "replace":
        rows[-1]["request_id"] += 1
    if change == "conflict":
        rows.append(dict(rows[-1], volume=500))
    if change == "late":
        rows[-2]["received_utc"] = rows[-1]["received_utc"]
    assert next(study(rows))["path"] == "UNKNOWN"


def test_rejected_cross_is_never_an_entry():
    rows = sample()
    rows[2]["pullback_at_10s"] = "REJECTED"
    item, = study(rows)
    assert item["comparison"] == "NO_CONFIRMATION" and not item["execution_allowed"]
    rows[2]["execution_allowed"] = True
    with pytest.raises(ValueError):
        list(study(rows))
