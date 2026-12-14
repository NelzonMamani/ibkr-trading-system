from dataclasses import replace
from datetime import timedelta

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.volatility_expansion.expansion_execution import ExpansionStore
from test_volatility_expansion_replay import _dispatch, expansion_evidence, measured_expansion, measured_opening


def _mark(q, stamp, bid, depth):
    return replace(q, bid=bid, ask=bid+.01, last=bid, ask_size=depth, bid_size=depth,
                   asof_utc=stamp, market_timestamp_utc=stamp)


def test_runner_expansion_scales_then_trails_across_restart(measured_expansion, tmp_path):
    replay, quote, now = measured_expansion
    intent, = _dispatch(StrategyRunner(), replay, quote, now)
    q = _mark(quote, now, quote.bid-.01, 10)
    path = tmp_path / "ledger"
    store = ExpansionStore(path, cash=20000)
    assert store.enter(intent, q, max_risk=20, fee_per_share=.001, as_of=now) == 10
    target = intent.take_profit_price
    # Partial target remains pending after a reversal; new confirmed higher low trails.
    for i, (bid, depth, expected) in enumerate([(target+.01, 2, 2), (target-.08, 10, 3),
            (target+.05, 10, 0), (target-.03, 10, 0), (target+.06, 10, 0),
            (target-.04, 2, 2), (target+.07, 10, 3)], 1):
        fresh = now+timedelta(seconds=i)
        store = ExpansionStore(path, cash=20000)
        mark = _mark(q, fresh, bid, depth)
        assert store.review(q.con_id, mark, as_of=fresh) == expected
        assert store.review(q.con_id, mark, as_of=fresh) == 0
    assert not store.book()["positions"]
    assert [r["qty"] for r in store.book()["fills"]] == [10, -2, -3, -2, -3]


def test_broken_entry_and_failed_break_exit(measured_expansion, tmp_path):
    replay, quote, now = measured_expansion
    intent, = _dispatch(StrategyRunner(), replay, quote, now)
    store = ExpansionStore(tmp_path/"ledger", cash=20000)
    trigger = intent.setup_metadata["prior_hod"]
    assert store.enter(intent,_mark(quote,now,trigger-.01,10),max_risk=20,fee_per_share=0,as_of=now) == 0
    assert store.enter(intent,_mark(quote,now,quote.bid,10),max_risk=20,fee_per_share=.12,as_of=now) == 0
    assert store.enter(intent,_mark(quote,now,quote.bid-.01,10),max_risk=20,fee_per_share=.001,as_of=now) == 10
    for i,(price,expected) in enumerate([(trigger-.01,5),(trigger-.01,0),(intent.stop_loss_price-.02,5)],1):
        t = now+timedelta(seconds=i)
        assert store.review(quote.con_id,_mark(quote,t,price,10),as_of=t) == expected


def test_short_expansion_needs_locate_then_covers_on_expiry_after_restart(measured_expansion, tmp_path):
    from src.strategies.common.equity_replay_store import BorrowLocate
    from test_p08_level_expansion import _case

    replay, quote, now = _case(measured_expansion, "WIDE_RANGE_VOLUME_BREAK", "SHORT")
    intent, = _dispatch(StrategyRunner(), replay, quote, now)
    q = _mark(quote, now, quote.bid, 10)
    path = tmp_path / "short"
    store = ExpansionStore(path, cash=20000)
    opts = dict(max_risk=20, fee_per_share=.001, as_of=now)
    assert store.enter(intent, q, **opts) == 0
    expiry = now + timedelta(seconds=4)
    opts["locate"] = BorrowLocate(q.con_id, q.symbol, now, expiry, 8, .03, "SIM")
    assert store.enter(intent, q, **opts) == 8
    first = now + timedelta(seconds=1)
    target = intent.take_profit_price
    assert store.review(q.con_id, _mark(q, first, target-.02, 10), as_of=first) == 4
    store = ExpansionStore(path, cash=20000)
    assert store.review(q.con_id, _mark(q, expiry, target-.02, 2), as_of=expiry) == 2
    assert store.book()["positions"][0]["reason"] == "BORROW_EXPIRY"
    fresh = expiry + timedelta(seconds=1)
    assert store.review(q.con_id, _mark(q, fresh, target+.1, 10), as_of=fresh) == 2
    fills = store.book()["fills"]
    assert [r["qty"] for r in fills] == [-8, 4, 2, 2]
    assert fills[-1]["borrow"] > 0
