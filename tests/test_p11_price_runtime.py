from dataclasses import replace
from datetime import timedelta
import pytest
from src.strategies.event_earnings_reaction.price_reactions import METHODS
from src.strategies.event_earnings_reaction.strategy import EarningsResearchCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_p11_fundamentals import earnings_facts
from test_p11_price_reactions import price_fixture, straddle_fixture
from test_earnings_reaction_replay import earnings_opening, measured_opening, _process


def make_price_input(earnings_opening,method):
    item,q,_=earnings_opening
    start=item.history.bars[0].timestamp
    bars=tuple(replace(b,timestamp=start+timedelta(minutes=i))
               for i,b in enumerate(price_fixture(method,previous_close=item.candidate.prev_close)))
    now=bars[-1].timestamp+timedelta(minutes=1,seconds=2)
    last=bars[-1].close
    history=replace(item.history,bars=bars,completed_at_utc=now.isoformat(),
                    request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat())
    quote=replace(q,last=last,bid=last-.001,ask=last+.001,asof_utc=now,
                  market_timestamp_utc=now-timedelta(seconds=1),bid_size=10,ask_size=10)
    return replace(item,history=history),quote,now


def p11_case(earnings_opening,price_method="GAP_DRIVE_LONG",fundamental_method="CONSENSUS_EPS_SURPRISE"):
    item,quote,now=make_price_input(earnings_opening,price_method)
    side=price_method.rsplit('_',1)[1]
    if price_method.startswith(('FAILED_GAP_', 'FAILED_IMPLIED_MOVE_', 'OPENING_TRAP_')):
        side='SHORT' if side=='LONG' else 'LONG'
    facts=earnings_facts(fundamental_method,item.release,side)
    event=replace(item.release,actual_eps=facts.metrics[0].actual,consensus_eps=facts.metrics[0].expected)
    research=EarningsResearchCandidate(item.candidate,item.history,item.target_r,item.maximum_hold,
                                    event,fundamental_method,facts,price_method)
    if '_IMPLIED_MOVE_' in price_method:
        research=replace(research,straddle=straddle_fixture(event,item.candidate.prev_close))
    return research,quote,now


@pytest.mark.parametrize('method',sorted(METHODS))
def test_directional_price_rule_reaches_normal_strategy_runner(earnings_opening,method):
    research,quote,now=p11_case(earnings_opening,method)
    runner=StrategyRunner()
    idea,=_process(runner,research,quote,now)
    assert idea.direction==method.rsplit('_',1)[1]
    assert _process(runner,research,quote,now)==[]
