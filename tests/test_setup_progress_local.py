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


def test_delayed_reconstruction_never_arms_a_repeat():
    from src.strategies.ross_momentum.setup_progress import historical_comparison
    event = dict(symbol="ABC", con_id=22, event_id="E", source="E2_HISTORICAL_ONLY",
                 execution_allowed=False, bar_close_utc=utc(10), decision_utc=utc(131),
                 family="ABCD", trigger_cents=200, stop_cents=190)
    blocked = dict(symbol="ABC", con_id=22, connection_epoch=5, execution_allowed=False,
                   kind="REVIEW_BLOCKED", detail="missing current 1m", bar_close_utc=utc(10))
    meta = dict(connection_epoch=5, execution_allowed=False)

    def check(charts, second):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("engine2_triggers.jsonl", "\n".join(map(json.dumps, [event, second])))
            z.writestr("focus_bars.jsonl", "\n".join(map(json.dumps, charts)))
        with zipfile.ZipFile(data) as z:
            row, = historical_comparison(z, meta)
        assert row["historical_delay_s"] == 121 and not row["execution_allowed"]
        return row["state"]

    assert check([blocked], event) == "MISSING_CURRENT_1M"
    assert check([dict(blocked, connection_epoch=6)], event) == "NO_SAME_CLOSE_REVIEW"
    assert check([blocked], dict(event, trigger_cents=201)) == "REVISED_LEVELS"
    assert check([dict(blocked, kind="CHART_REVIEW", decision_utc=utc(11), triggers=[])],
                 event) == "REVIEWED_WITHOUT_EVENT"


def test_reclaims_distinguish_stop_and_idle():
    r = run([1, 1, 1.01, 1.02, .95, .98, .89, 1.02, .96, .98, 1.03, 1.03])
    assert [(x["elapsed_s"], x["stop_touched_by_close"]) for x in r["reclaim_reviews"]] == [
        (20, False), (40, True), (60, True)]
    assert not any(x["execution_allowed"] for x in r["reclaim_reviews"])
    assert not run([1, 1, 0, 0] + [1.1]*8)["reclaim_reviews"]
