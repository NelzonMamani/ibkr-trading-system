from dataclasses import replace
from datetime import timedelta
import json
from src.strategies.event_earnings_reaction.earnings_execution import EarningsStore, SubsequentEarnings
from test_opening_drive_strategy_modes import configure_measured_replay
from test_next_session_catalyst import receipt
import pytest
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.event_earnings_reaction.strategy import EarningsResearchCandidate
from src.strategies.event_earnings_reaction.post_earnings_drift import METHODS, DriftHoldingPlan
from test_earnings_reaction_replay import earnings_opening, measured_opening, _process
from test_p11_fundamentals import earnings_facts
from test_p11_drift_signals import configure, drift_fixture


def drift_case(earnings_opening,monkeypatch,method):
    configure(monkeypatch)
    original,quote,now=earnings_opening
    e=drift_fixture(method)
    event=replace(original.release,actual_eps=e.eps,consensus_eps=e.forecast_eps,event_id=e.event_id,
                  released_at=e.released_at,observed_at=e.actual_known_at,consensus_observed_at=e.forecast_known_at)
    facts=earnings_facts("CONSENSUS_EPS_SURPRISE",event)
    metrics=tuple(replace(m,actual=e.eps) if m.metric in ('EPS','GAAP_EPS') else
                  replace(m,actual=e.revenue) if m.metric=='REVENUE' else m for m in facts.metrics)
    candidate=EarningsResearchCandidate(original.candidate,original.history,original.target_r,
                  original.maximum_hold,event,'CONSENSUS_EPS_SURPRISE',replace(facts,metrics=metrics),
                  'OPENING_RANGE_LONG',method,e)
    q=replace(quote,ask_size=10,bid_size=10)
    return candidate,q,now


@pytest.mark.parametrize('method', sorted(METHODS))
def test_delayed_signal_needs_current_price_confirmation(earnings_opening,monkeypatch,method):
    candidate,q,now=drift_case(earnings_opening,monkeypatch,method)
    e=candidate.drift
    intent,=_process(StrategyRunner(),candidate,q,now)
    assert intent.setup_metadata['drift_method']==method and intent.direction=='LONG'
    bad=replace(candidate,drift=replace(e,con_id=43))
    assert _process(StrategyRunner(),bad,q,now)==[]
    assert not _process(StrategyRunner(),replace(candidate,drift=replace(e,eps=e.eps+.2)),q,now)
    assert not _process(StrategyRunner(),replace(candidate,drift=replace(e,actual_known_at=e.actual_known_at+timedelta(seconds=1))),q,now)


@pytest.mark.parametrize('scenario',['horizon','overnight_gap','next_earnings'])
def test_funded_pead_holds_past_first_close_and_exits_at_available_bid(earnings_opening,monkeypatch,tmp_path,scenario):
    method='PEAD_ANALYST_SURPRISE'
    row,q,now=drift_case(earnings_opening,monkeypatch,method)
    configure_measured_replay(monkeypatch,'event_earnings_reaction',
        MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-11-02','2026-11-24')),
        MARKET_HOLIDAYS=set(),MARKET_HALF_DAYS=set())
    event=row.release
    friday=row.drift.decision_close
    monday=friday+timedelta(days=3)
    tuesday=monday+timedelta(days=1)
    plan=DriftHoldingPlan(event.event_id,event.con_id,method,event.released_at-timedelta(days=1),
                          'frozen pre-release schedule',(friday,monday,tuesday))
    for invalid in [replace(plan,closes=(friday,tuesday)),replace(plan,known_at=event.released_at)]:
        assert not _process(StrategyRunner(),replace(row,holding_plan=invalid),q,now)
    idea,=_process(StrategyRunner(),replace(row,holding_plan=plan),q,now)
    assert idea.setup_metadata['window_end']==tuesday.isoformat()
    def quote(t,**price):
        return replace(q,asof_utc=t,market_timestamp_utc=t,**price)
    s=EarningsStore(tmp_path/'book',cash=10000)
    filled=now+timedelta(seconds=1)
    assert s.enter(idea,quote(filled),as_of=filled,max_risk=100,fee_per_share=.01)==10
    assert s.review(event.con_id,quote(friday),as_of=friday)==0
    s=EarningsStore(tmp_path/'book',cash=10000)
    morning=monday-timedelta(hours=6,minutes=30)
    revision=None
    if scenario=='next_earnings':
        revision=SubsequentEarnings(event.con_id,event.symbol,event.event_id,'next-release',morning,morning,'issuer')
    if scenario=='horizon':
        assert s.review(event.con_id,quote(morning),as_of=morning)==0
        assert s.review(event.con_id,None,as_of=tuesday)==0
        exit_at=tuesday+timedelta(seconds=1)
    else:
        exit_at=morning
    bid=8.50 if scenario=='overnight_gap' else q.bid
    exit_quote=quote(exit_at,bid=bid,ask=bid+.01)
    assert s.review(event.con_id,exit_quote,as_of=exit_at,revision=revision)==10
    assert s.book()['positions']==[]
    assert s.book()['fills'][-1]['price']==bid
