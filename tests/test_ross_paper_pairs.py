import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from test_ross_paper_focus import focus, row, IbkrClient, supervised_recording
from test_ross_paper_experiments import journal, stamp, START, review
from test_ross_internal_study import bind
from src.core.ross_paper_pairs import invalidate


def test_owned_pair(tmp_path):
    with supervised_recording(tmp_path) as log:
        client, pool = focus(log)
        sent, stopped = [], []
        client.reqTickByTickData = lambda *args: sent.append(args)
        client.cancelTickByTickData = stopped.append
        pool.refresh([row(0)])
        t, = pool.active.values()
        assert sent == [(22, t.contract, "BidAsk", 0, False)]
        now = datetime.now(timezone.utc)
        t.requestStartedAt = now - timedelta(seconds=5)
        client._ross_pairs[22]["sent"] = (now-timedelta(seconds=4)).isoformat()
        t.marketDataTypeReceivedAt = now-timedelta(seconds=3)
        def emit(offset=0):
            IbkrClient.tickByTickBidAsk(client, 22, int(now.timestamp())+offset, 10, 10.01,
                                       20, 30, NS(bidPastLow=False, askPastHigh=False))
        emit()
        t.marketDataTypeConfirmed, t.marketDataType = True, 1
        emit(-3)
        emit()
        assert not t.fieldReceivedAt
        invalidate(client, 22)
        emit()
        pool.refresh([])
        emit()
        assert stopped == [22] and client.cancelled == [21]
        pool.refresh([row(0)])
        assert len(sent) == 1
    events = [json.loads(line) for line in log.path.read_text().splitlines()]
    quote, = [e["data"] for e in events if e["event"] == "QUOTE_FIELD"]
    assert quote["pair_request"] == 22 and quote["request"] == 21


def test_paired_stop(tmp_path):
    def change(rows):
        bind(rows)
        for r in rows[3:-1]:
            r["data"]["requested_at"] = stamp(-1)
        tick = json.loads(json.dumps(rows[5]))
        tick["received"] = stamp(2.005)
        tick["data"].update(received_at=stamp(2.005), field="paired_book", tick_type="BidAsk",
            pair_request=22, value=dict(id=22, symbol="AAA", con_id=41, stream=1, epoch=1,
            sent=stamp(0), received=stamp(2.005), second=int(START.timestamp())+2,
            bid="9.94", ask="9.95", bid_size="10", ask_size="10"))
        rows.insert(6, tick)
    decision, = review(journal(tmp_path, mutate=change))["decisions"]
    assert decision["state"] == "PROTECTION_DIVERGED", decision["bid_review"]
    assert decision["bid_review"]["paired_updates"] == 1
    assert decision["bid_review"]["first_post_entry_bid_s"] == .975
    assert not decision["bid_review"]["fill_inferred"]


def test_unsupported_pair_leaves_primary_active(tmp_path):
    with supervised_recording(tmp_path) as log:
        client, pool = focus(log)
        def unavailable(*args):
            raise RuntimeError("unavailable")
        client.reqTickByTickData = client.cancelTickByTickData = unavailable
        pool.refresh([row(0)])
        assert not pool.disabled and client.paper_focus_current(pool.active["AAA", 41])
        assert client._ross_pairs[22]["invalid"]
        pool.refresh([])
        assert client.cancelled == [21] and not pool.disabled


def test_pair_recovers_after_primary_rotates_inside_cooldown(tmp_path, monkeypatch):
    now = [0]
    for module in ("ross_paper_pairs", "ross_paper_focus"):
        monkeypatch.setattr("src.core."+module+".monotonic", lambda: now[0])
    with supervised_recording(tmp_path) as log:
        client, pool = focus(log)
        sent, stopped = [], []
        client.reqTickByTickData = lambda rid, *args: sent.append(rid)
        client.cancelTickByTickData = stopped.append
        for now[0] in (0, 10, 15.99):
            pool.refresh([row(0)])
        assert sent == [22] and stopped == [22]
        for now[0] in (16, 17, 90):
            pool.refresh([row(0)])
        assert sent == [22, 24]
        assert client._ross_pairs[24]["parent"] is pool.active["AAA",41]
        assert not pool.disabled


def test_pinned_stream_retained_through_startup_timeout(tmp_path, monkeypatch):
    now = [0]
    monkeypatch.setattr("src.core.ross_paper_focus.monotonic", lambda: now[0])
    with supervised_recording(tmp_path) as log:
        client, pool = focus(log)
        pool.refresh([row(0)])
        pool.pin("AAA",41)
        now[0] = 11
        pool.refresh([row(0)])
        assert not client.cancelled
        pool.active["AAA",41].brokerErrors.append("failed")
        pool.refresh([row(0)])
        assert client.cancelled == [21] and not pool.active
