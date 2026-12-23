from datetime import datetime, timezone
import io, json, zipfile
from src.strategies.ross_momentum.setup_progress import review


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def run(prices, extra=(), end=60):
    meta = dict(
        execution_allowed=False, connection_epoch=1, capture_start_utc=utc(0), capture_end_utc=utc(end)
    )
    common = dict(symbol="ABC", con_id=1, request_id=1, connection_epoch=1, execution_allowed=False)
    trigger = dict(event_id="id", family="ABCD", bar_close_utc=utc(0), trigger_cents=100, stop_cents=90)
    rows = [
        dict(
            common,
            kind="CHART_REVIEW",
            risk_off=[],
            bar_close_utc=utc(0),
            decision_utc=utc(1),
            triggers=[trigger],
        )
    ]
    for i, p in enumerate(prices):
        rows.append(
            dict(
                common,
                kind="TRADES_5S",
                start=str(i * 5),
                received_utc=utc(i * 5 + 5),
                ohlc=[p or 0.5] * 4,
                volume="1" if p else "0",
            )
        )
    for i, changes in extra:
        rows.append(dict(rows[i], **changes))
    with zipfile.ZipFile(io.BytesIO(), "w") as z:
        z.writestr("metadata.json", json.dumps(meta))
        z.writestr("focus_bars.jsonl", "\n".join(map(json.dumps, rows)))
        return review(z)["events"][0]


def test_back_below_and_reclaim():
    r = run([0.9, 0, 1.1, 1.1] + [0] * 8, [(1, {}), (1, dict(request_id=3, volume="100"))])
    assert r["state"] == "COMPLETE" and r["traded_10s"] == 2
    assert r["first_stop_touch_s"] == r["first_back_below_s"] == 10
    assert r["first_reclaim_s"] == 20


def test_partial_gap_and_silence():
    assert run([0] * 12)["state"] == "NO_TRADES"
    assert run([1.2] * 2, end=10)["state"] == "WINDOW_END"
    assert run([1.2] * 2)["state"] == "GAP"
    assert run([1.2] * 12, [(1, dict(volume="2"))])["state"] == "UNVERIFIED_BAR"
    assert run([1.2] * 12, [(1, dict(received_utc=utc(4)))])["state"] == "UNVERIFIED_BAR"
