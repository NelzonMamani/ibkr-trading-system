from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.power_hour.power_execution import PowerHourStore
from test_p08_funded_execution import _mark
from test_power_hour_replay import _replay, _run, measured_opening


@pytest.mark.parametrize("early", [False, True])
def test_session_clock_restored_partial_exits_after_outage(measured_opening, monkeypatch, tmp_path, early):
    entry, quote, now, close = _replay(measured_opening, monkeypatch, early_close=early,
                                        minutes_before_close=4)
    intent, = _run(StrategyRunner(), entry, quote, now)
    path = tmp_path / "ledger"
    store = PowerHourStore(path, cash=20000)
    q = _mark(quote, now, quote.bid-.01, 10)
    opts = dict(max_risk=20, fee_per_share=.001, as_of=now)
    wrong = replace(intent, setup_metadata={**intent.setup_metadata, "window_end": (close+timedelta(hours=1)).isoformat()})
    assert store.enter(wrong, q, **opts) == 0
    assert store.enter(intent, q, **opts) == 10
    target = intent.take_profit_price
    partial = now+timedelta(seconds=1)
    assert store.review(q.con_id, _mark(q,partial,target+.01,2), as_of=partial) == 2

    store = PowerHourStore(path, cash=20000)
    assert store.review(q.con_id,q,as_of=close) == 0
    assert store.book()["positions"][0]["qty"] == 8
    for minutes,depth,expected in [(1,3,3),(2,10,5)]:
        stamp = close+timedelta(minutes=minutes)
        fresh = _mark(q,stamp,target+.02,depth)
        assert store.review(q.con_id,fresh,as_of=stamp) == expected
        assert store.review(q.con_id,fresh,as_of=stamp) == 0
    assert not store.book()["positions"]
    assert [r["qty"] for r in store.book()["fills"]] == [10,-2,-3,-5]


def test_shorter_hold_expires_inside_session(measured_opening, monkeypatch, tmp_path):
    entry,q,now,_ = _replay(measured_opening, monkeypatch)
    intent, = _run(StrategyRunner(),replace(entry,maximum_hold=timedelta(seconds=4)),q,now)
    store = PowerHourStore(tmp_path/"ledger",cash=20000)
    q = _mark(q,now,q.bid-.01,10)
    assert store.enter(intent,q,max_risk=20,fee_per_share=.001,as_of=now) == 10
    stamp = now+timedelta(seconds=4)
    assert store.review(q.con_id,_mark(q,stamp,q.bid,4),as_of=stamp) == 4
    assert store.book()["positions"][0]["reason"] == "WINDOW_END"


def test_research_short_funds_only_with_locate_and_closes_at_expiry(measured_opening, monkeypatch, tmp_path):
    from src.strategies.common.equity_replay_store import BorrowLocate
    from test_p07_late_levels import _case

    row, quote, now = _case(measured_opening,monkeypatch,"LATE_BREAK_AND_RETEST","SHORT",early=True)
    intent, = _run(StrategyRunner(),row,quote,now)
    path = tmp_path / "short"
    store = PowerHourStore(path,cash=20000)
    q = _mark(quote,now,quote.bid,10)
    kwargs = dict(max_risk=20,fee_per_share=.001,as_of=now)
    assert store.enter(intent,q,**kwargs) == 0
    limit = now+timedelta(seconds=5)
    kwargs["locate"] = BorrowLocate(q.con_id,q.symbol,now,limit,8,.03,"SIM")
    assert store.enter(intent,q,**kwargs) == 8
    first = now+timedelta(seconds=1)
    target = intent.take_profit_price
    assert store.review(q.con_id,_mark(q,first,target-.02,10),as_of=first) == 4
    store = PowerHourStore(path,cash=20000)
    assert store.review(q.con_id,_mark(q,limit,target-.02,2),as_of=limit) == 2
    assert store.book()["positions"][0]["reason"] == "BORROW_EXPIRY"
    stamp = limit+timedelta(seconds=1)
    assert store.review(q.con_id,_mark(q,stamp,target+.1,10),as_of=stamp) == 2
    assert [r["qty"] for r in store.book()["fills"]] == [-8,4,2,2]
