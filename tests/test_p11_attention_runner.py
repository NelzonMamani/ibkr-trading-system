from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import json
import pytest
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.event_earnings_reaction.attention import METHODS, AttentionEvidence, OtherRelease
from src.strategies.event_earnings_reaction.strategy import EarningsResearchCandidate
from test_earnings_reaction_replay import earnings_opening, measured_opening, _process
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay
from test_p11_fundamentals import earnings_facts


@pytest.mark.parametrize('method', sorted(METHODS-{'MARKET_MOVING_DAY_UNDERREACTION'}))
def test_limited_attention_requires_matching_release_and_later_executable_break(earnings_opening,monkeypatch,method):
    base,q,now=earnings_opening
    configure_measured_replay(monkeypatch,'event_earnings_reaction',
        MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-11-02','2026-11-13')))
    zone=ZoneInfo('America/New_York')
    start=datetime(2026,11,6,16,tzinfo=zone)
    release=start+timedelta(minutes=3)
    end=datetime(2026,11,9,16,tzinfo=zone)
    event=replace(base.release,released_at=release,observed_at=release+timedelta(seconds=30),
                  consensus_observed_at=start-timedelta(hours=6),actual_eps=1.25)
    other=tuple(OtherRelease(str(i),f'x{i}',release,release) for i in range(10))
    obs=AttentionEvidence(event.con_id,'issuer',event.event_id,release,52,start,end,end,10,10.1,100,100,'fixture',other)
    kind='CONSENSUS_EPS_SURPRISE'
    row=EarningsResearchCandidate(base.candidate,base.history,base.target_r,base.maximum_hold,event,
                                  kind,earnings_facts(kind,event),'OPENING_RANGE_LONG',method,obs)
    quote=replace(q,bid_size=10,ask_size=10)
    intent,=_process(StrategyRunner(),row,quote,now)
    assert intent.setup_metadata['drift_method']==method
    assert not _process(StrategyRunner(),replace(row,drift=replace(obs,stock_end=9.9)),quote,now)

@pytest.mark.parametrize('market_end',[97,103])
def test_market_moving_day_negative_surprise(earnings_opening,monkeypatch,market_end):
    from test_p11_price_runtime import p11_case
    base,q,now=p11_case(earnings_opening,price_method='OPENING_RANGE_SHORT')
    configure_measured_replay(monkeypatch,'event_earnings_reaction',
        MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-11-02','2026-11-13')))
    zone=ZoneInfo('America/New_York')
    start=datetime(2026,11,6,16,tzinfo=zone)
    end=datetime(2026,11,9,16,tzinfo=zone)
    release=end-timedelta(hours=7)
    event=replace(base.release,released_at=release,observed_at=release+timedelta(seconds=30),
                  consensus_observed_at=start-timedelta(hours=6))
    obs=AttentionEvidence(event.con_id,'issuer',event.event_id,release,756733,start,end,end,100,
                          market_end-1,100,market_end,'sim:adjusted-closes',benchmark_symbol='SPY')
    method='MARKET_MOVING_DAY_UNDERREACTION'
    row=replace(base,release=event,facts=earnings_facts(base.fundamental_method,event,'SHORT'),
                drift=obs,drift_method=method)
    idea,=_process(StrategyRunner(),row,q,now)
    assert idea.direction=='SHORT' and idea.setup_metadata['drift_method']==method
    for changes in (dict(benchmark_end=100,stock_end=99),dict(benchmark_symbol='XLE'),
                    dict(benchmark_con_id=42),dict(stock_end=market_end+1)):
        assert not _process(StrategyRunner(),replace(row,drift=replace(obs,**changes)),q,now)
