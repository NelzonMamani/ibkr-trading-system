from datetime import timedelta
from dataclasses import replace
import pytest
from src.strategies.event_earnings_reaction.earnings_execution import EarningsStore, BorrowLocate
from src.strategy.strategy_runner import StrategyRunner
from test_p11_price_runtime import p11_case, earnings_opening, measured_opening, _process


@pytest.mark.parametrize('side',['LONG','SHORT'])
def test_funded_measured_earnings_runner_through_partial_exit_restart(earnings_opening,tmp_path,side):
    item,quote,now=p11_case(earnings_opening,'GAP_DRIVE_'+side)
    idea,=_process(StrategyRunner(),item,quote,now)
    db=tmp_path/'book.db'
    s=EarningsStore(db,cash=10000)
    fill_at=now+timedelta(seconds=1)
    quote=replace(quote,asof_utc=fill_at,market_timestamp_utc=fill_at)
    controls=dict(max_risk=100,fee_per_share=.01,as_of=fill_at)
    if side=='SHORT':
        assert s.enter(idea,quote,**controls)==0
        controls['locate']=BorrowLocate(quote.con_id,quote.symbol,now,now+timedelta(days=1),10,.03,'sim-lender')
    assert s.enter(idea,quote,**controls)==10
    stop=idea.stop_loss_price
    for i,depth in enumerate((3,7),1):
        t=fill_at+timedelta(seconds=i)
        q=replace(quote,asof_utc=t,market_timestamp_utc=t,bid=stop-.001,ask=stop+.001,
                  bid_size=depth,ask_size=depth)
        s=EarningsStore(db,cash=10000)
        assert s.review(quote.con_id,q,as_of=t,settles_at=t+timedelta(days=1))==depth
        assert s.review(quote.con_id,q,as_of=t)==0
    assert s.book()['positions']==[]
    assert s.book()['unsettled']>0
    assert [abs(f['qty']) for f in s.book()['fills']]==[10,3,7]
