from datetime import date, datetime, timezone
from dataclasses import replace
import pytest
from src.strategies.long_horizon_quality_compounder import quality_fundamentals, quality_growth
from src.strategies.long_horizon_quality_compounder.statement_exit import StatementThesis
from src.strategies.long_horizon_quality_compounder.quality_replay import open_quality, review_quality
from src.strategy.strategy_runner import StrategyRunner
from test_p19_compounder_watchlist import compounder, run
from test_p19_quality_fundamentals import statements
from test_p19_quality_growth import filings


def next_report(prior, year, facts):
    return replace(prior, period_start=date(year,1,1), period_end=date(year,12,31),
                   accession=f'0000000077-{year%100:02d}-000007',
                   known_at=datetime(year+1, 3, 10, tzinfo=timezone.utc), facts=tuple(facts.items()))


@pytest.mark.parametrize('method', sorted(quality_fundamentals.METHODS | quality_growth.METHODS))
def test_two_fully_evidenced_annual_failures_after_entry(compounder, method):
    row, q, now = compounder
    if method in quality_fundamentals.METHODS:
        history = tuple(replace(s,issuer_cik=row.issuer_cik) for s in statements())
    else:
        history = tuple(replace(s,facts=tuple(dict(y,diluted_shares=y['diluted_shares']/10).items()))
                        for s,y in zip(row.statements,filings()))
    idea, = run(StrategyRunner(),replace(row,statements=history,method=method),q,now)
    pos = open_quality(idea,q,as_of=now,cash=10000,max_risk=100,fee_per_share=.01)
    assert pos.method == method
    weak = dict(dict(history[-1].facts), revenue=1, net_income=-1, operating_cash_flow=-100,
                operating_income=-1, gross_profit=-1, total_debt=10000, cash=10, capex=500,
                invested_capital=10,nopat=-100,interest_expense=100,equity_issuance=5)
    newer = tuple(next_report(history[-1],year,weak) for year in (2026,2027))
    stamp = newer[-1].known_at
    def review(data):
        return review_quality(pos,replace(q, asof_utc=stamp,market_timestamp_utc=stamp),
                              as_of=stamp,thesis=StatementThesis(data))
    assert review(history+newer[:1]).shares == pos.shares
    assert review(history+(newer[0],replace(newer[1],facts=(('capex',500),)))).shares == pos.shares
    assert review(history+newer).exit_reason == 'METHOD_DETERIORATION'
    assert review(history+newer).shares == 0
