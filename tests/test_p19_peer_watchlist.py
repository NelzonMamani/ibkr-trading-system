from dataclasses import replace
from datetime import datetime, date, timezone
import pytest

from test_p19_compounder_watchlist import compounder, run
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_quality_compounder.peer_quality import METHODS, PeerYear, PeerFirm, PeerUniverse


@pytest.mark.parametrize('method', sorted(METHODS))
def test_qualified_peer_filing_through_runner(compounder, method):
    row, quote, now = compounder
    template = row.statements[-1]
    members = []
    for i in range(5):
        history = []
        for j,y in enumerate(range(2020,2026)):
            stamp = datetime(y+1,2,1,tzinfo=timezone.utc)
            history.append(PeerYear(77+i, date(y,12,31),stamp,
                    f'{77+i:010d}-{y%100:02d}-000001',150-10*i,500,40+10*i,
                    (1.1**j if i==0 else 1+j%2*.25*i),300+(20-i)*j,1000,130,500))
        members.append(PeerFirm(42+i,77+i,'45',tuple(history)))
    snapshot = PeerUniverse('45',row.binding_known_at,row.binding_known_at,
            frozenset(f.con_id for f in members),tuple(members))
    statements=[]
    for p in members[0].filings:
        facts=dict(template.facts)
        facts.update(net_income=p.net_income, book_equity=p.equity, total_debt=p.debt,
                     diluted_eps=p.eps, gross_profit=p.gross_profit,total_assets=p.assets,
                     cash=p.cash,total_liabilities=p.liabilities)
        statements.append(replace(template,period_start=date(p.end.year,1,1),period_end=p.end,
                accession=p.accession,known_at=p.available_at,facts=tuple(facts.items())))
    row=replace(row,statements=tuple(statements), method=method,peer_snapshot=snapshot)
    idea, = run(StrategyRunner(),row,quote,now)
    assert idea.pattern_name == method
    altered=replace(members[0].filings[-1],equity=499)
    spoofed=replace(members[0],filings=(*members[0].filings[:-1],altered))
    assert run(StrategyRunner(), replace(row,peer_snapshot=replace(snapshot,
           firms=(spoofed,*members[1:]))),quote,now) == []
