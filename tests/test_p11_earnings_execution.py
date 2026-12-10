from dataclasses import replace
from datetime import datetime,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
import pytest
from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent
from src.strategies.event_earnings_reaction.earnings_execution import EarningsStore, BorrowLocate, EventCorrection

T=datetime(2026,12,10,14,35,tzinfo=timezone.utc)
S=timedelta(seconds=1)


def idea(short=False,cid=1):
    return TradeIntent('TEST','SHORT' if short else 'LONG','EventEarningsReactionStrategy',.5,'test',synthetic=True,
                       decision_id=f'P11/{cid}', stop_loss_price=11 if short else 9,take_profit_price=8 if short else 12,
                       setup_metadata={'con_id':cid,'earnings_event_id':'earnings-1',
                                       'decision_at':T.isoformat(),'window_end':(T+timedelta(days=3)).isoformat()})


def q(t,bid=10,ask=10.01,depth=8,cid=1):
    return MarketSnapshot('TEST',bid,ask,bid,t,con_id=cid,bid_size=depth,ask_size=depth,
                          snapshot_complete=True,market_timestamp_utc=t)


def buy(store,**opts):
    args=dict(intent=idea(),quote=q(T),as_of=T,max_risk=20,fee_per_share=.01)
    return store.enter(**(args|opts))


def test_long_gap_partial_stop_restart_ownership_and_settlement(tmp_path):
    path=tmp_path/'book.db'
    s=EarningsStore(path,cash=10000)
    assert buy(s)==8
    t=T+S
    assert s.review(1,q(t,7.99,8.,3),as_of=t,settles_at=T+10*S)==3
    s=EarningsStore(path,cash=10000)
    assert buy(s)==0
    assert s.review(1,q(t,7.99,8.,3),as_of=t)==0
    t+=S
    assert s.review(1,q(t,10.05,10.06,5),as_of=t,settles_at=T+10*S)==5
    assert s.book()['positions']==[]
    assert [r['qty'] for r in s.book()['fills']]==[8,-3,-5]
    assert s.book()['unsettled']==pytest.approx(3*(7.99-.01)+5*(10.05-.01))
    s.review(1,None,as_of=T+10*S)
    assert s.book()['unsettled']==0
    assert s.book()['cash']==pytest.approx(10000-8*10.02+3*7.98+5*10.04)


def test_two_concurrent_entries_cannot_double_fill(tmp_path):
    s=EarningsStore(tmp_path/'book',cash=1000)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _:buy(s),range(2)))==[0,7]


def test_short_locate_collateral_borrow_and_gap(tmp_path):
    s=EarningsStore(tmp_path/'book',cash=10000)
    locate=BorrowLocate(1,'TEST',T,T+timedelta(days=2),6,.365,'paper lender')
    assert buy(s,intent=idea(True))==0
    assert buy(s,intent=idea(True),locate=replace(locate,known_at=T+S))==0
    assert buy(s,intent=idea(True),locate=locate)==6
    assert s.book()['cash']==pytest.approx(10000-6*(15+.01))
    t=T+timedelta(days=1)
    assert s.review(1,q(t,12.99,13.,6),as_of=t,settles_at=t+S)==6
    assert s.book()['fills'][-1]['borrow']==pytest.approx(.06)
    s.review(1,None,as_of=t+S)
    assert s.book()['cash']==pytest.approx(10000-6*3-12*.01-.06)


def test_correction_latches_without_quote_but_cannot_fill_before_publication(tmp_path):
    s=EarningsStore(tmp_path/'book',cash=1000)
    assert buy(s)==7
    t=T+3*S
    revision=EventCorrection(1,'earnings-1',t,'issuer filing','WITHDRAWN')
    assert s.review(1,None,as_of=t,revision=revision)==0
    assert s.review(1,q(t-S),as_of=t)==0
    assert s.review(1,q(t),as_of=t)==7


@pytest.mark.parametrize('bad',['late','wrong','spread','risk','unowned_event','not_sim'])
def test_bad_entry(tmp_path,bad):
    s=EarningsStore(tmp_path/'book',cash=1000)
    opts={}
    if bad=='late': opts.update(as_of=T+6*S,quote=q(T+6*S))
    if bad=='wrong': opts.update(quote=q(T,cid=2))
    if bad=='spread': opts.update(quote=q(T,10,10.5))
    if bad=='risk': opts.update(max_risk=.5)
    if bad=='unowned_event': opts.update(intent=replace(idea(),setup_metadata={}))
    if bad=='not_sim': opts.update(intent=replace(idea(),synthetic=False))
    assert buy(s,**opts)==0


def test_pure_daily_opening_mark_and_latched_loss_without_new_order(tmp_path):
    s=EarningsStore(tmp_path/'book',cash=1000)
    assert buy(s)==7
    next_open=T+timedelta(days=1,minutes=-5)
    assert s.mark([q(next_open)],as_of=next_open)==pytest.approx(999.86)
    deep=next_open+S
    assert s.mark([q(deep,bid=5,ask=5.01)],as_of=deep) is None
    recovered=deep+S
    assert s.mark([q(recovered)],as_of=recovered) is None
    assert s.review(1,q(recovered,8.0,8.02),as_of=recovered)==7


def test_followup_earnings_requires_new_owned_event_and_strictly_subsequent_quote(tmp_path):
    from src.strategies.event_earnings_reaction.earnings_execution import SubsequentEarnings
    s=EarningsStore(tmp_path/'book',cash=1000)
    assert buy(s)==7
    t=T+3*S
    new=SubsequentEarnings(1,'TEST','earnings-1','earnings-2',T+S,t,'issuer')
    assert s.review(1,q(t),revision=replace(new,event_id='earnings-1'),as_of=t)==0
    assert s.review(1,None,revision=new,as_of=t)==0
    assert s.book()['positions'][0]['reason']=='NEXT_EARNINGS'
    assert s.review(1,q(t+S),as_of=t+S)==7


def test_reconcile_unknown_settlement_after_restart_requires_owned_fill_and_amount(tmp_path):
    path=tmp_path/'book'
    s=EarningsStore(path,cash=1000)
    assert buy(s)==7
    t=T+S
    assert s.review(1,q(t,13,13.01),as_of=t)==7
    s=EarningsStore(path,cash=1000)
    amount=s.book()['unsettled']
    later=t+timedelta(days=1)
    assert not s.confirm_settlement('foreign',t,amount=amount,as_of=later)
    assert not s.confirm_settlement('P11/1',t,amount=amount+1,as_of=later)
    assert s.confirm_settlement('P11/1',t,amount=amount,as_of=later)
    assert not s.confirm_settlement('P11/1',t,amount=amount,as_of=later)
    assert s.book()['cash']==pytest.approx(1000+7*(13-10.01-.02))
    assert s.book()['unsettled']==0
