from datetime import datetime, timedelta, timezone

from tools.ross.capture_quality import MinuteAudit, selection
from tools.ross.first_touch import FirstTouch

T = datetime(2026, 12, 23, 21, tzinfo=timezone.utc)


def test_zero_volume_requires_owned_complete_minute():
    m = MinuteAudit()
    key = dict(symbol="AAA", con_id=1, request_id=4, connection_epoch=7)
    slots = [dict(key, kind="TRADES_5S", start=int(T.timestamp())-i, volume="0",
                  received_utc=(T-timedelta(seconds=i-5)).isoformat()) for i in range(60,0,-5)]
    blocked = dict(key, kind="REVIEW_BLOCKED", detail="missing current 1m",
                   bar_close_utc=T.isoformat(), finished_utc=T.isoformat())
    m.review(slots[:-1])
    assert m.review([slots[-1], blocked]) == {"complete_zero_volume":1}
    assert m.review([dict(blocked, connection_epoch=8)]) == {"incomplete_or_ambiguous":1, "missing_stream_prefix":1}
    assert m.review([slots[-1], blocked]) == {"incomplete_or_ambiguous":1, "missing_with_prior_stream":1}


def test_cache_must_match_exact_decision():
    r = dict(symbol="XYZ", con_id=1, request_id=3, decision_utc=T.isoformat(), lane="E1_SELECTION")
    e = dict(r, frozen_utc=T.isoformat(), connection_epoch=1, catalyst=dict(status="UNKNOWN"),
             cached_float_by_source={"A":19000000, "B":21000000})
    assert selection([r], [e], 1)["float_straddles_20m"] == 1
    for refs in ([e,e], [dict(e,connection_epoch=2)], [dict(e,request_id=1)]):
        assert selection([r], refs, 1) == {"decisions":1,"unbound_or_duplicate":1}


def test_initial_coverage_is_independent_of_later_gaps():
    for delay, state in ((None,"UNOBSERVED"), (2,"TIMELY"), (2.001,"LATE")):
        tracker = FirstTouch(T, 100, 95)
        if delay:
            tracker.bid(T+timedelta(seconds=delay), 101)
            tracker.bid(T+timedelta(seconds=8), 110)
        report = tracker.snapshot()
        assert report["initial_coverage"] == state and report["first_bid_s"] == delay
        assert report["horizons"]["10"]["2"]["state"] != "TARGET"


def test_after_receipt_excludes_pre_buy_size_wrong_stream_and_sale():
    from tools.ross.paper_bid_review import receipt_coverage
    bound = dict(con_id=41, request=2, epoch=7)
    def tick(t, **changes):
        now = T+timedelta(seconds=t)
        d = dict(bound, continuous=True, feed=1, confirmed=True, received_at=now.isoformat(),
                 requested_at=T.isoformat(), feed_at=T.isoformat(), field="bid", tick_type=1, value=10)
        return 1, now, dict(d, **changes)
    tape = [tick(.1, received_at=T.isoformat()), tick(.2, field="bid_size"),
            tick(.3, request=3), tick(2.1)]
    assert receipt_coverage(bound, tape, T, T+timedelta(seconds=2.1))["state"] == "UNOBSERVED"
    assert receipt_coverage(bound, tape, T, T+timedelta(seconds=3))["state"] == "LATE"
    assert receipt_coverage(bound, [tick(.2)], T, T+timedelta(seconds=1))["first_bid_s"] == .2


def test_owned_receipt_report_starts_at_buy(tmp_path):
    import json
    from test_ross_receipt_review import simulate
    from tools.ross.paper_experiments import review
    assert simulate(tmp_path)["receipt_review"]["after_buy_receipt"]["state"] == "NO_BOUND_STREAM"
    path, = tmp_path.glob("*.jsonl")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    stream = dict(con_id=41, request=2, epoch=7)
    rows[1]["data"]["streams"] = {"AAA":stream}
    pos = next(i for i,r in enumerate(rows) if r["event"]=="EXECUTION_OBSERVED" and r["data"]["side"]=="BOT")
    rows.insert(pos+1, dict(rows[pos], event="QUOTE_FIELD", data=dict(stream, symbol="AAA",
        continuous=True, feed=1, confirmed=True, requested_at=T.isoformat(), feed_at=T.isoformat(),
        field="bid", tick_type=1, value=10)))
    for i,r in enumerate(rows):
        r["received"] = (T+timedelta(seconds=i/10)).isoformat()
    rows[pos+1]["data"]["received_at"] = rows[pos+1]["received"]
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    assert review(path)["receipt_review"]["after_buy_receipt"] == dict(state="TIMELY", first_bid_s=.1, source="bid")


def test_decision_context_waits_for_volume_and_adv_clocks(monkeypatch):
    from tools.ross.capture_quality import decision_context
    from src.strategies.ross_momentum import volume_review
    from types import SimpleNamespace
    point = dict(symbol="ABC", con_id=41, through_utc=T.isoformat(), closed_minutes=10,
                 phase_available_utc=(T+timedelta(seconds=1)).isoformat(),
                 available_utc=(T+timedelta(seconds=3)).isoformat(), phase_volume="500",
                 rvol="5", adv20="100", at_least_5x=True)
    monkeypatch.setattr(volume_review, "review", lambda z: {"points":[point]})
    monkeypatch.setattr("tools.ross.worker_review.workers", lambda meta: {"rows":[]})
    at = decision_context(SimpleNamespace(read=lambda name: b"[]"), {"connection_epoch":1})
    assert not at(point,T)
    assert at(point,T+timedelta(seconds=2)) == {"closed_phase_volume":1,"phase_under_120s":1}
    assert at(point,T+timedelta(seconds=3))["closed_rth_5x"] == 1
    assert not at(dict(point,con_id=42), T+timedelta(seconds=4))


def test_focus_rotation_uses_free_slot_before_retiring_more():
    from collections import deque
    from types import SimpleNamespace
    from unittest.mock import Mock
    from src.strategies.ross_momentum.observation_feed import FocusBars
    api = Mock(epoch=7)
    feed = FocusBars(api, deque(), prepare=True)
    def group(start):
        return {i:(i-start+1,SimpleNamespace(symbol="SYM"+str(i),conId=i,exchange="NASDAQ"))
                for i in range(start,start+7)}
    try:
        for i in range(7):
            feed.step(group(1), i)
        feed.step(group(11), 7)
        assert len(feed.active)==6
        feed.step(group(11), 8)
        assert len(feed.active)==7
        assert 11 in [s.con_id for s in feed.active.values()]
        assert api.cancelRealTimeBars.call_count == 1
        assert api.reqRealTimeBars.call_count == 8
    finally:
        feed.close()
