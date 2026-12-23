from datetime import datetime, timezone, timedelta
from dataclasses import replace
import sqlite3
import pytest
from src.strategies.regime_adaptive_meta_allocator.sleeve_book import (
    SleeveMark, SleeveBook, persist_rebalance, rebalance,
)

NOW = datetime(2026,1,1,15,tzinfo=timezone.utc)
LATER = NOW+timedelta(days=1)


def mark(s,nav,available,t=NOW,pnl=0):
    return SleeveMark(s,nav,available,t,s,pnl)


def test_limited_transfer_costs_and_forced_liquidation():
    old = SleeveBook(100,(('P01',900),))
    marks = [mark('P01',900,200),mark('P02',0,0)]
    new,moves = rebalance(old,{'P02':.3},marks,as_of=NOW,forced_exit=('P01',),turnover_limit=.1,cost_bps=10)
    assert [(t.sleeve,t.amount) for t in moves] == [('P01',-200),('P02',100)]
    assert new.cash == pytest.approx(199.7)
    assert new.fees == pytest.approx(.3)
    assert new.cash+sum(dict(new.balances).values())+new.fees == pytest.approx(1000)


def test_preexisting_unrealized_returns_and_drift():
    old=SleeveBook(700,(('P01',300),))
    b,m=rebalance(old,{'P01':.305},[mark('P01',307,20,pnl=7)],as_of=NOW)
    assert not m and b.balances == (('P01',307),)
    with pytest.raises(ValueError):
        rebalance(old,{'P01':.305},[mark('P01',307,20)],as_of=NOW)


@pytest.mark.parametrize('bad',[
    lambda m: replace(m,owner='EXTERNAL'),lambda m: replace(m,as_of=LATER),
    lambda m: replace(m,nav=50),lambda m: replace(m,available=-1),
    lambda m: replace(m,sleeve='P20'),lambda m: replace(m,pnl=5,nav=5),
])
def test_bad_marks_and_ownership(bad):
    with pytest.raises(ValueError):
        rebalance(SleeveBook(100),{'P01':.1},[bad(mark('P01',0,0))],as_of=NOW)


def test_realized_costs_and_no_borrowing_at_full_investment():
    old=SleeveBook(1000)
    targets={'P01':.5,'P02':.5}
    new,_=rebalance(old,targets,[mark(s,0,0) for s in targets],as_of=NOW,
                    cost_bps=100,sleeve_cap=.5,turnover_limit=1)
    assert new.cash >= 0
    nav = new.cash+sum(dict(new.balances).values())
    assert all(v <= nav*.5+1e-8 for _,v in new.balances)
    assert nav+new.fees == pytest.approx(1000)


def test_restarts_duplicate_and_conflict_rollback(tmp_path):
    path=tmp_path/'book.db'
    initial=SleeveBook(1000)
    first, transfers = persist_rebalance(path,'one',initial,{'P01':.2},[mark('P01',0,0)],as_of=NOW)
    assert first.balances == (('P01',200),)
    marks=[mark('P01',202,202,LATER,2)]
    out,moves=persist_rebalance(path,'two',initial,{},marks,as_of=LATER,forced_exit=('P01',))
    assert not out.balances and out.cash == 1002
    assert (out,moves)==persist_rebalance(path,'two',initial,{},marks,as_of=LATER,forced_exit=('P01',))
    with pytest.raises(ValueError):
        persist_rebalance(path,'two',initial,{'P01':.1},marks,as_of=LATER)
    with sqlite3.connect(path) as db:
        assert db.execute('select count(*) from p20_receipt').fetchone()==(2,)


@pytest.mark.parametrize(
    ("field", "reason"),
    [("cash", "invalid or out-of-sequence budget decision"),
     ("nav", "unreconciled or conflicting sleeve mark")],
)
def test_unrepresentable_amount_uses_existing_refusal(field, reason):
    book = SleeveBook(1000)
    sleeve = mark("P19", 0, 0)
    state, moves = rebalance(book, {"P19": .2}, [sleeve], as_of=NOW)
    assert state.cash == 800
    assert [(move.sleeve, move.amount) for move in moves] == [("P19", 200)]

    if field == "cash":
        book = replace(book, cash=10**400)
    else:
        sleeve = replace(sleeve, nav=10**400)
    with pytest.raises(ValueError, match=reason):
        rebalance(book, {"P19": .2}, [sleeve], as_of=NOW)
