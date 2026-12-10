from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import pytest
from src.strategies.regime_adaptive_meta_allocator.consensus import ConsensusEvidence, classify
from src.strategies.regime_adaptive_meta_allocator.macro_regimes import MacroObservation
from test_p20_latent import sample
from test_p20_market_regimes import market_fixture


def consensus_fixture(monkeypatch, breadth, credit, shock):
    vol, now = sample(monkeypatch, shock)
    market, _ = market_fixture('BREADTH_PARTICIPATION', breadth, as_of=now)
    vol = replace(vol, con_id=market.benchmark_id,
                  closes=tuple(replace(c,con_id=market.benchmark_id) for c in vol.closes))
    dates = (date(2026,10,23), date(2026,10,30))
    levels = (350,300) if credit == 'RISK_ON' else (300,350)
    obs = tuple(MacroObservation('HY_OAS_WEEKLY_BPS', d, datetime.combine(d,datetime.min.time(),ZoneInfo('America/New_York'))+timedelta(days=1), v,'source')
                for d,v in zip(dates,levels))
    return ConsensusEvidence(market,obs,vol),now


@pytest.mark.parametrize('m,b,c,shock,desired',[
    ('CONSENSUS_RISK_ON','RISK_ON','RISK_ON',0,'RISK_ON'),
    ('CONSENSUS_RISK_OFF','RISK_OFF','RISK_OFF',-.08,'RISK_OFF'),
    ('CONSENSUS_DISAGREEMENT','RISK_ON','RISK_OFF',0,'NEUTRAL')])
def test_three_measured_voters(monkeypatch,m,b,c,shock,desired):
    e,t=consensus_fixture(monkeypatch,b,c,shock)
    assert classify(m,e,as_of=t) == desired
    assert classify(m,replace(e,credit=e.credit[-1:]),as_of=t) is None
    assert classify(m,replace(e,volatility=replace(e.volatility,con_id=55)),as_of=t) is None
