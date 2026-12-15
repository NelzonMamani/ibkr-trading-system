from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
import json
from zoneinfo import ZoneInfo
import pytest

from src.config.runtime_config import RunMode
from src.domain.market_snapshot import MarketSnapshot
from src.market_data.candidate_identity import CandidateIdentity
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_quality_compounder.quality_signal import CompounderCandidate, QualityClose
from src.strategies.long_horizon_quality_compounder.industry_scope import IssuerSector
from src.strategies.long_horizon_quality_compounder.quality_replay import open_quality, review_quality
from src.strategies.long_horizon_quality_compounder.statements import Statement
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay


@pytest.fixture
def compounder(monkeypatch):
    configure_measured_replay(monkeypatch, 'long_horizon_quality_compounder',
        MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-09-01', '2026-11-03')),
        MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set())
    now = datetime(2026, 11, 2, 14, 35, tzinfo=timezone.utc)
    statements = tuple(Statement(77, f'0000000077-{year%100:02d}-000001', date(year,1,1),
            date(year,12,31), datetime(year+1,2,1,tzinfo=timezone.utc),
            (('total_assets',1000),('gross_profit',400),('net_income',150),
             ('operating_cash_flow',220),('capex',50),('diluted_shares',100)))
        for year in range(2022,2026))
    identity = CandidateIdentity('TEST', con_id=42, currency='USD')
    known = statements[-1].known_at
    d = date(2026,10,1)
    closes = []
    while d < date(2026,11,1):
        if d.weekday() < 5:
            stamp = datetime.combine(d, time(16), ZoneInfo('America/New_York'))
            closes.append(QualityClose(42,stamp,stamp,20.0))
        d += timedelta(days=1)
    candidate = CompounderCandidate(identity,77,known,statements,'GROSS_PROFITABILITY',
                    'SF_LONG_TERM_ACCUMULATION',tuple(closes),IssuerSector(77,42,45,known,date(2025,1,1),'fixture'),1.0,'ordinary share mapping')
    quote = MarketSnapshot('TEST',20.5,20.52,20.51,now,con_id=42,bid_size=10,ask_size=10,
                           snapshot_complete=True,market_timestamp_utc=now)
    return candidate,quote,now


def run(runner,row,q,now,mode=RunMode.SIM):
    return runner.process(strategy_key='long_horizon_quality_compounder', watchlist=[row],
                          snapshots={row.symbol:q}, mode=mode, session_label='RTH',
                          session_phase='RTH_OPEN', timestamp_utc=now.isoformat())


@pytest.mark.parametrize('family,trigger',[
    ('SF_LONG_TERM_ACCUMULATION','XL_MEASURED_MOVE'),('SF_DAILY_TREND_PULLBACK','XL_EMA_RECLAIM'),
    ('SF_MACRO_REGIME_SHIFT','XL_RANGE_BREAK')])
def test_family_through_trade(compounder,family,trigger):
    row, quote, now = compounder
    benchmark = tuple(replace(m,con_id=333,price=(21 if m == row.closes[-1] else 20)) for m in row.closes)
    row = replace(row,family=family,benchmark=benchmark)
    runner = StrategyRunner()
    idea, = run(runner,row,quote,now)
    assert (idea.trigger_id,idea.setup_family_id)==(trigger,family)
    assert run(runner,row,quote,now) == []
    held = open_quality(idea,quote,cash=10000,max_risk=100,fee_per_share=.01,as_of=now)
    assert held.shares == 10
    for i,depth in enumerate((3,7),1):
        stamp = now+timedelta(seconds=i)
        sale = replace(quote,bid=19,ask=19.02,bid_size=depth,asof_utc=stamp,market_timestamp_utc=stamp)
        held = review_quality(held,sale,as_of=stamp)
    assert held.shares == 0 and held.cash-10000 == pytest.approx(held.net_realized)


@pytest.mark.parametrize('fault',['wrong_cik','too_expensive','future_binding','foreign_quote','lost_close',
                                    'weak_business','weak_cheap','bad_ratio','bank','PAPER','READ_ONLY','LIVE'])
def test_bad_fundamental_or_price_cannot_enter(compounder,fault):
    row,q,now = compounder
    if fault == 'wrong_cik':
        row=replace(row,issuer_cik=99)
    elif fault == 'too_expensive':
        q=replace(q,bid=100,ask=100.1)
    elif fault == 'future_binding':
        row=replace(row,binding_known_at=now+timedelta(seconds=1))
    elif fault == 'foreign_quote':
        q=replace(q,con_id=43)
    elif fault == 'lost_close':
        row=replace(row,closes=row.closes[:-1])
    elif fault == 'bad_ratio':
        row=replace(row,ordinary_shares_per_unit=.1)
    elif fault == 'bank':
        row=replace(row,sector=replace(row.sector,gics_sector=40))
    elif fault in ('weak_business','weak_cheap'):
        if fault == 'weak_cheap':
            row=replace(row,method='NORMALIZED_FCF_YIELD')
        row=replace(row,statements=tuple(replace(s,facts=tuple((k,0 if k=='gross_profit' else 1 if k=='net_income' else v)
                    for k,v in s.facts)) for s in row.statements))
    mode=RunMode[fault] if fault in ('PAPER','READ_ONLY','LIVE') else RunMode.SIM
    assert run(StrategyRunner(),row,q,now,mode)==[]


def test_conflicting_contract_or_filing_blocks_double_interpretation(compounder):
    row, quote, now = compounder
    changed = replace(row, statements=tuple(replace(s,facts=tuple(
        (k,v+1 if k=='total_assets' else v) for k,v in s.facts)) for s in row.statements))
    result = StrategyRunner().process(strategy_key='long_horizon_quality_compounder',
        watchlist=[row,changed],snapshots={row.symbol:quote},mode=RunMode.SIM,session_label='RTH',
        session_phase='RTH_OPEN',timestamp_utc=now.isoformat())
    assert result == []


@pytest.mark.parametrize("variant", ["revised_first", "revised_last", "agreeing"])
def test_same_decision_requires_agreement_before_consuming_contract(compounder, variant):
    row, quote, now = compounder
    changed = replace(row, closes=(*row.closes[:-1], replace(row.closes[-1], price=19.95)))
    variants = {
        "revised_first": [changed, row],
        "revised_last": [row, changed],
        "agreeing": [row, row],
    }[variant]

    peer_identity = replace(row.identity, symbol="PEER", con_id=43)
    peer = replace(
        row,
        identity=peer_identity,
        closes=tuple(replace(close, con_id=43) for close in row.closes),
        sector=replace(row.sector, con_id=43),
    )
    peer_quote = replace(quote, symbol=peer.symbol, con_id=peer_identity.con_id)
    runner = StrategyRunner()
    proposals = runner.process(
        strategy_key="long_horizon_quality_compounder", watchlist=[*variants, peer],
        snapshots={row.symbol: quote, peer.symbol: peer_quote}, mode=RunMode.SIM,
        session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=now.isoformat(),
    )
    if variant == "agreeing":
        assert [intent.symbol for intent in proposals] == [row.symbol, peer.symbol]
    else:
        assert [intent.symbol for intent in proposals] == [peer.symbol]
        intent, = run(runner, row, quote, now)
        assert intent.stop_loss_price == 20.0
    assert run(runner, row, quote, now) == []


@pytest.mark.parametrize("conflict", [False, True])
def test_lower_ranked_p19_setup_cannot_replace_a_conflicting_winner(compounder, conflict):
    row, quote, now = compounder
    preferred = replace(row, family="SF_DAILY_TREND_PULLBACK")
    watchlist = [row, preferred]
    if conflict:
        revised = replace(preferred, closes=(*preferred.closes[:-1], replace(preferred.closes[-1], price=19.95)))
        watchlist.append(revised)
    intents = StrategyRunner().process(
        strategy_key="long_horizon_quality_compounder", watchlist=watchlist, snapshots={row.symbol: quote},
        mode=RunMode.SIM, session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=now.isoformat(),
    )
    if conflict:
        assert intents == []
    else:
        assert [intent.setup_family_id for intent in intents] == ["SF_DAILY_TREND_PULLBACK"]
