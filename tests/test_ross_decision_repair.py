import csv
from datetime import datetime, timezone
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.strategies.ross_momentum import observation_feed as feed
from src.strategies.ross_momentum.observation_reports import trigger_files
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream
from src.strategies.ross_momentum.observer_news_bridge import _headline_route
from src.core.paper_release import _consistent_stop_quantities
from tools.ross.focus_decisions import VolumeTimeline


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def stream():
    s = ClosedTradeStream("ABC", 2, 3, 4)
    for t in (120, 125):
        s.push(3, 4, t, 2, 3, 1, 2, 100, iso(t+5))
    return s


def history():
    return dict(symbol="ABC", con_id=2, kind="minute", state="COMPLETE", bar_size="1 min",
                what="TRADES", format_date=2, use_rth=0, connection_epoch=4,
                requested_utc=iso(121), ended_utc=iso(125),
                items=[dict(date="60", received_utc=iso(124), ohlc=[2,3,1,2], volume="100")])


@pytest.mark.parametrize("bad", [dict(connection_epoch=5), dict(con_id=3), dict(ended_utc=iso(132)),
                                  dict(requested_utc=iso(119)), dict(use_rth=1), dict(state="EMPTY")])
def test_warmup_must_be_closed_and_available(bad):
    assert not stream().prepare_minute([dict(history(), **bad)], iso(131))


def test_context_is_isolated_and_conflicts_block():
    s = stream()
    h = history()
    other = dict(h, items=[dict(h["items"][0], volume="200")])
    assert not s.prepare_minute([h, other], iso(131))
    snapshot = s.snapshot()
    assert snapshot.prepare_minute([h], iso(131))
    assert snapshot.frames_at(iso(131))["1m"][-1].volume == 100
    with pytest.raises(ValueError, match="missing current 1m"):
        s.frames_at(iso(131))


def test_history_study_never_arms_stream():
    api = Mock(epoch=4, context={1:history()}, lock=feed.RLock())
    f = feed.FocusBars(api, [])
    s = stream()
    f.active[3] = s
    event = dict(event_id="ABCD", bar_close_utc=iso(130))
    try:
        with patch.object(feed, "utc", return_value=iso(131)), patch.object(
                s, "review", return_value=dict(triggers=[event], risk_off=[], decision_utc=iso(131))):
            f.evaluate(s, event)
        assert f.events[-1]["kind"] == "HISTORY_CONTEXT_REVIEW"
        assert not f.waiting
    finally:
        f.close()


def test_deferred_release_preserves_clocks_and_prevents_duplicate():
    f = feed.FocusBars(Mock(epoch=4), [])
    f.active[3] = ClosedTradeStream("ABC", 2, 3, 4)
    f.progress[3] = None, 0
    try:
        with patch.object(feed, "Timer"), patch.object(feed, "utc", return_value=iso(125.002)):
            f.bar(3, 120, 2, 3, 1, 2, 100, iso(124.95))
            payload = f.held[3][1]
            assert [r["kind"] for r in f.events] == ["EARLY_5S"]
            f._release(3, payload)
            f._release(3, payload)
            assert len(f.events) == 2
            assert f.events[-1]["transport_utc"] == iso(124.95)
            assert f.events[-1]["received_utc"] == iso(125.002)
    finally:
        f.close()


def test_hold_conflict_and_excessive_lead():
    f = feed.FocusBars(Mock(epoch=4), [])
    f.active[3] = ClosedTradeStream("ABC", 2, 3, 4)
    try:
        with patch.object(feed, "Timer"):
            f.bar(3, 120, 2, 3, 1, 2, 100, iso(124))
            assert f.events[-1]["kind"] == "INVALID_BAR"
            f.bar(3, 120, 2, 3, 1, 2, 100, iso(124.95))
            f.bar(3, 120, 2, 3, 1, 2, 120, iso(124.98))
            assert not f.held and f.retry[3] == "CONFLICT"
    finally:
        f.close()


def test_volume_no_future_or_stale_corroboration():
    t = VolumeTimeline()
    key = ("1","ABC","2",iso(1))
    row = dict(stream_id="1", symbol="ABC", con_id="2", requested_utc=iso(1), raw_volume="120")
    clock = lambda n: datetime.fromisoformat(iso(n))
    t.observe(key, clock(2), "raw_volume", Decimal(120))
    t.observe(key, clock(3), "rt_volume", Decimal(120))
    assert t.compare(row, clock(2)) == "UNPAIRED"
    assert t.compare(row, clock(3)) == "MATCH_REVIEW_ONLY"
    assert t.compare(row, clock(5)) == "STALE"
    assert t.compare(dict(row, stream_id="2"), clock(3)) == "NO_STATE"
    t.observe(key, clock(6), None, None)
    assert t.compare(row, clock(6)) == "UNPAIRED"


def test_issuer_routes_preserve_market_and_financing_warnings():
    assert _headline_route("ABC enters into a distribution agreement") == "CORPORATE_REVIEW"
    assert _headline_route("ABC resumed trading") == "MARKET_STATUS"
    assert _headline_route("ABC public offering and distribution agreement") == "CAPITAL_STRUCTURE_REVIEW"


def test_output_retains_underlying_state():
    row = dict(lane="E1_SELECTION", state="SELECTION_EVIDENCE_MISSING", symbol="ABC", con_id=2,
               ross_preferences=dict(evidence_states=dict(float_status="CONFLICT")),
               pillars=dict(float_shares=dict(status="UNKNOWN")))
    data = trigger_files(json.dumps(row))["engine1_selection.csv"]
    item, = csv.DictReader(data.splitlines())
    assert item["float_shares_status"] == "UNKNOWN" and item["evidence_float_status"] == "CONFLICT"


@pytest.mark.parametrize("filled,remaining", [(0,1), (Decimal("NaN"), Decimal(1)),
                                             (Decimal(0),None), (Decimal(1),Decimal(0))])
def test_inconsistent_one_share_receipt(filled, remaining):
    assert not _consistent_stop_quantities(SimpleNamespace(filled_quantity=filled, remaining_quantity=remaining))


def test_idle_history_prepares_mid_round_promotion_without_duplicate():
    from tools.ross.build_mdc7_focus import FOCUS_CONTEXT
    scope = {}
    exec(FOCUS_CONTEXT, scope)
    api = SimpleNamespace(pending=[], round=1, context={}, prepared_ids={7}, targets={1:"XYZ", 7:"ABC"})
    leaders = [(7, SimpleNamespace(conId=7, symbol="ABC")), (2, SimpleNamespace(conId=1, symbol="XYZ"))]
    for _ in range(2):
        scope["standby_minute"](api, leaders, 75, iso(75))
    assert len(api.pending) == 1 and api.pending.pop()[1].conId == 1
    api.context[1] = dict(kind="minute", con_id=1, state="COMPLETE")
    scope["standby_minute"](api, leaders, 78, iso(78))
    assert api.pending[0][1].conId == 7


def test_cache_needs_local_availability():
    from tools.ross.review_sessions import float_context
    event = dict(symbol="ABC", con_id=2)
    receipt = dict(event, requested_utc=iso(5), received_utc=iso(7), available_utc=iso(15),
                   cached=True, shares=1000, provider="FINVIZ", display="1000",
                   url="https://finviz.com/stock?t=ABC", page_sha256="b"*64)
    assert not float_context([receipt], event, datetime.fromisoformat(iso(14)))["providers"]
    assert float_context([receipt], event, datetime.fromisoformat(iso(15)))["providers"]["FINVIZ"]["cached"]


def test_late_or_duplicate_receipts_cannot_rearm():
    w = stream()
    assert w.push(3, 4, 125, 2, 3, 1, 2, 100, iso(135)) is None
    with pytest.raises(ValueError, match="conflicting"):
        w.push(3, 4, 125, 2, 3, 1, 2, 110, iso(135))
    assert w.conflicted


def test_projection_reuses_only_original_price_and_never_volume():
    from src.strategies.ross_momentum.observation_windows import _history_identity
    from src.strategies.ross_momentum.observation_selection import remember_closes
    at = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    now = at.timestamp()
    epoch = int(now-100)*10**9
    source = dict(request_id=1, symbol="ABC", con_id=2, state="COMPLETE", kind="daily",
                  bar_size="1 day", what="TRADES", use_rth=1, format_date=1,
                  requested_utc=iso(now-5), ended_utc=iso(now-2),
                  items=[dict(date="20261222", ohlc=[2,3,1,2], volume="100", received_utc=iso(now-4))])
    cache, seen = {}, {}
    remember_closes(cache, [source], "20261222", at, epoch)
    price, = cache.values()
    for row in (source, price, price):
        _history_identity(seen, row, epoch, "20261222", at)
    for bad in (source, dict(price, source_epoch=epoch+1),
                dict(price, items=source["items"]),
                dict(price, items=[dict(price["items"][0], ohlc=[2,3,1,3])])):
        with pytest.raises(ValueError):
            _history_identity(seen, bad, epoch, "20261222", at)


def test_repeated_window_and_bundle_have_one_copy(tmp_path):
    import hashlib
    from zipfile import ZipFile
    from tools.ross.review_sessions import ordered_archives
    window = tmp_path/"window.zip"
    with ZipFile(window, "w") as z:
        z.writestr("metadata.json", json.dumps(dict(capture_start_utc=iso(60))))
    data = window.read_bytes()
    bundle = tmp_path/"bundle.zip"
    with ZipFile(bundle, "w") as z:
        z.writestr("window.zip", data)
        z.writestr("coverage.json", json.dumps(dict(files=[
            dict(name="window.zip", sha256=hashlib.sha256(data).hexdigest())])))
    assert len(ordered_archives([bundle, window])) == 1


@pytest.mark.parametrize("offset, copies, expected", [
    (0, 1, "SELECTION_EVIDENCE_MISSING"),
    (0.000001, 1, "NO_BOUND_COMPLETE_QUOTE"),
    (0, 2, "NO_BOUND_COMPLETE_QUOTE"),
])
def test_handoff_compares_instants_without_rounding_or_ambiguity(offset, copies, expected):
    from src.strategies.ross_momentum.observation_handoff import stream_outcomes
    scope = dict(symbol="ABC", con_id=2, request_id=3, connection_epoch=4, execution_allowed=False)
    journal = [dict(scope, kind="REQUEST")]
    journal.extend(dict(scope, kind="TRADES_5S", start=str(t), ohlc=[2,3,1,2],
                        volume=10, received_utc=iso(t+5)) for t in range(60, 120, 5))
    event = dict(event_id="abc", bar_close_utc=iso(120), family="ABCD")
    journal.append(dict(scope, kind="CHART_REVIEW", bar_close_utc=iso(120), risk_off=[],
                        decision_utc=iso(120.1), finished_utc=iso(120.2), triggers=[event]))
    journal.append(dict(scope, kind="FRESH_BOOK_STUDY", event_id="abc", quote_id=7,
                        frozen_utc=iso(121.022+offset), bid_cents=201, ask_cents=202))
    q = dict(scope, stream_id="7", rank=1, connection_start_utc=iso(0), requested_utc=iso(1),
             frozen_utc="1970-01-01T00:02:01.022+00:00", bid=2.01, ask=2.02, last_trade_epoch=121,
             market_data_type=1, market_data_type_received_utc=iso(2),
             last_trade_epoch_received_utc=iso(121), bid_received_utc=iso(121), ask_received_utc=iso(121))
    result, = stream_outcomes("ABC", 2, journal, [dict(scope, first_complete=q, rank=1)]*copies,
                              [], [], "19691231")
    assert result["state"] == expected and not result["execution_allowed"]


def test_empty_optional_primary_columns_do_not_discard_other_receipts():
    from src.strategies.ross_momentum.observation_windows import _without_empty_primary_clocks
    row = dict(primary_bid="", primary_bid_received_utc="", primary_ask="2.50",
               primary_ask_received_utc="", bid_received_utc="", last_received_utc=iso(120))
    q = _without_empty_primary_clocks(row)
    assert "primary_bid_received_utc" not in q and "primary_bid_received_utc" in row
    assert q["primary_ask_received_utc"] == q["bid_received_utc"] == ""
    assert q["last_received_utc"] == iso(120)
