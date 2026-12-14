from dataclasses import replace
from datetime import timedelta

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.range_bound_fade.fade_execution import RangeFadeStore
from test_range_bound_fade_replay import measured_fade, measured_opening, _dispatch


def get_order(measured_fade):
    row, _, quote, now = measured_fade
    idea, = _dispatch(StrategyRunner(), row, quote, now)
    q = replace(quote, asof_utc=now, market_timestamp_utc=now, bid_size=10, ask_size=10)
    return idea, q, now


def mark(q, now, bid, depth):
    return replace(q, bid=bid, last=bid, ask=bid+.01, bid_size=depth, ask_size=depth,
                   asof_utc=now, market_timestamp_utc=now)


def test_runner_fade_partial_midpoint_and_far_edge_survive_restart(measured_fade, tmp_path):
    idea, q, now = get_order(measured_fade)
    path = tmp_path / "ledger"
    book = RangeFadeStore(path, cash=10000)
    assert book.enter(idea, q, as_of=now, fee_per_share=.001, max_risk=20) == 10
    for i, (bid, depth, expect) in enumerate([(10.41, 2, 2), (10.35, 10, 3), (10.45, 10, 0),
                                               (10.81, 3, 3), (10.69, 10, 2)], 1):
        fresh = now + timedelta(seconds=i)
        book = RangeFadeStore(path, cash=10000)
        quote = mark(q, fresh, bid, depth)
        assert book.review(q.con_id, quote, as_of=fresh) == expect
        assert book.review(q.con_id, quote, as_of=fresh) == 0
    assert [r["qty"] for r in book.book()["fills"]] == [10, -2, -3, -3, -2]
    assert not book.book()["positions"]


def test_failed_range_and_timeout_require_fresh_executable_depth(measured_fade, tmp_path):
    idea, q, now = get_order(measured_fade)
    for case, bid, elapsed, reason in [("failed", 9.99, 2, "RANGE_LOST"),
                                       ("gap", 9.45, 2, "STOP"),
                                       ("time", 10.1, 245, "WINDOW_END")]:
        book = RangeFadeStore(tmp_path / case, cash=10000)
        assert book.enter(idea,q,as_of=now,fee_per_share=0,max_risk=20) == 10
        late = now + timedelta(seconds=elapsed)
        assert book.review(q.con_id,q,as_of=late + timedelta(seconds=30)) == 0
        # The account clock is monotonic. Supply the next fresh mark after the discarded quote.
        late += timedelta(seconds=31)
        assert book.review(q.con_id,mark(q,late,bid,2),as_of=late) == 2
        assert book.book()["positions"][0]["reason"] == reason
        later = late + timedelta(seconds=1)
        assert book.review(q.con_id,mark(q,later,10.15,10),as_of=later) == 8


def test_entry_cost_and_foreign_range_rejection(measured_fade,tmp_path):
    idea, q, now = get_order(measured_fade)
    book = RangeFadeStore(tmp_path/"ledger",cash=10000)
    assert book.enter(idea,q,as_of=now,fee_per_share=.20,max_risk=20) == 0
    broken = replace(idea, setup_metadata={**idea.setup_metadata, "range_upper":10.12})
    assert book.enter(broken,q,as_of=now,fee_per_share=0,max_risk=20) == 0
    assert not book.book()["fills"]


def test_moved_quote_cannot_fill_when_its_exit_side_already_lost_the_range(measured_fade, tmp_path):
    idea, q, now = get_order(measured_fade)
    q = replace(q, bid=9.99, ask=10.01, last=10.)
    store = RangeFadeStore(tmp_path/"ledger", cash=10000)
    assert store.enter(idea, q, as_of=now, fee_per_share=0, max_risk=20) == 0


def test_normal_runner_short_locate_partial_profit_then_timed_cover(measured_fade, tmp_path):
    from src.strategies.common.equity_replay_store import BorrowLocate
    from test_p09_edge_runner import edge_case

    row, quote, now, _ = edge_case(measured_fade, "BOUNDARY_REJECTION", "SHORT")
    idea, = _dispatch(StrategyRunner(), row, quote, now)
    q = replace(quote, market_timestamp_utc=now, asof_utc=now, ask_size=10, bid_size=10)
    path = tmp_path / "short"
    store = RangeFadeStore(path, cash=20000)
    opts = dict(max_risk=100, fee_per_share=.001, as_of=now)
    assert store.enter(idea, q, **opts) == 0
    opts["locate"] = BorrowLocate(q.con_id, q.symbol, now, now+timedelta(days=1), 8, .03, "SIM")
    assert store.enter(idea, q, **opts) == 8
    later = now + timedelta(seconds=1)
    target = idea.take_profit_price
    assert store.review(q.con_id, mark(q,later,target-.02,10),as_of=later) == 4
    late = now + row.maximum_hold + timedelta(seconds=2)
    store = RangeFadeStore(path, cash=20000)
    assert store.review(q.con_id, mark(q,late,target+.1,10),as_of=late) == 4
    assert [r["qty"] for r in store.book()["fills"]] == [-8, 4, 4]
    assert store.book()["fills"][-1]["borrow"] > 0
