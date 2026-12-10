from dataclasses import replace
from datetime import timedelta
import pytest
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.event_earnings_reaction.intraday_release import TradeResumption
from src.strategies.event_earnings_reaction.call_tone import METHODS
from src.strategies.event_earnings_reaction.strategy import EarningsResearchCandidate
from test_earnings_reaction_replay import earnings_opening, measured_opening, _process
from test_p11_fundamentals import earnings_facts
from test_p11_call_tone import call_sample


@pytest.mark.parametrize('method',sorted(METHODS))
def test_public_call_qualifies_through_watchlist(earnings_opening,method):
    original,q,now=earnings_opening
    event=original.release
    panel=call_sample(method,symbol=original.symbol,con_id=event.con_id,
                      event_id=event.event_id,release_at=event.released_at, as_of=now)
    row=EarningsResearchCandidate(original.candidate,original.history,original.target_r,
           original.maximum_hold,event,method,panel,'OPENING_RANGE_LONG')
    q=replace(q,ask_size=10,bid_size=10)
    intent,=_process(StrategyRunner(),row,q,now)
    assert intent.setup_metadata['fundamental_method']==method
    withheld=replace(panel,current=replace(panel.current,observed_at=now+timedelta(minutes=1)))
    assert not _process(StrategyRunner(),replace(row,facts=withheld),q,now)


@pytest.mark.parametrize('method',['INTRADAY_RELEASE_BREAK','HALT_REOPEN_BREAK'])
def test_intraday_after_opening_phase_requires_observed_trades(earnings_opening,method):
    original,q,_=earnings_opening
    m=timedelta(minutes=1)
    release_at=original.history.bars[0].timestamp+120*m
    start=release_at if method=='INTRADAY_RELEASE_BREAK' else release_at+10*m
    now=start+6*m+timedelta(seconds=2)
    bars=tuple(replace(b,timestamp=start+i*m) for i,b in enumerate(original.history.bars))
    history=replace(original.history,bars=bars,completed_at_utc=now.isoformat(),
                    request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat())
    event=replace(original.release,released_at=release_at,observed_at=release_at,actual_eps=1.25)
    q=replace(q,ask_size=5,bid_size=5,asof_utc=now,market_timestamp_utc=now-timedelta(seconds=1))
    facts=earnings_facts('CONSENSUS_EPS_SURPRISE',event)
    resumption=None
    if method=='HALT_REOPEN_BREAK':
        resumption=TradeResumption(event.event_id,event.symbol,event.con_id,'listing exchange + first trade',
                                   release_at-m,start,start,10.20)
    row=EarningsResearchCandidate(original.candidate,history,original.target_r,original.maximum_hold,event,
                                  'CONSENSUS_EPS_SURPRISE',facts,method,resumption=resumption)
    def run(row):
        return StrategyRunner().process(strategy_key='event_earnings_reaction',watchlist=[row],
                            snapshots={row.symbol:q},mode=RunMode.SIM,session_label='RTH',
                            session_phase='RTH_MID',timestamp_utc=now.isoformat())
    idea,=run(row)
    assert idea.direction=='LONG' and idea.setup_metadata['price_method']==method
    assert not run(replace(row,candidate=replace(row.candidate,halted=True)))
    if resumption:
        assert not run(replace(row,resumption=replace(resumption,observed_at=now+m)))
