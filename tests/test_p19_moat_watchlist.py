from dataclasses import replace
import pytest
from test_p19_compounder_watchlist import compounder, run
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_quality_compounder.moats import CapitalHurdle, MoatObservation


@pytest.mark.parametrize('method,values', [
    ('MOAT_COST_ADVANTAGE', (8., 10.)),
    ('MOAT_SWITCHING_COSTS', (.94, .72)),
    ('MOAT_NETWORK_EFFECT', (.15, .09)),
    ('MOAT_INTANGIBLE_ASSETS', (.66, 7)),
    ('MOAT_EFFICIENT_SCALE', (.89, .61)),
])
def test_watchlist_requires_evidenced_advantage_and_fundamental_return(compounder, method, values):
    row, quote, now = compounder
    filings = tuple(replace(s, facts=s.facts + (('nopat', 17.), ('invested_capital', 100.)))
                    for s in row.statements)
    evidence = tuple(MoatObservation(row.issuer_cik, method, s.period_end, s.known_at,
                                     s.accession, *values) for s in filings[-2:])
    hurdle = CapitalHurdle(row.issuer_cik, filings[-1].known_at, 'dated model', .10)
    row = replace(row, statements=filings, moats=evidence, method=method, hurdle=hurdle)
    idea, = run(StrategyRunner(), row, quote, now)
    assert idea.pattern_name == method
    assert not run(StrategyRunner(), replace(row, moats=evidence[:1]), quote, now)
    assert not run(StrategyRunner(), replace(row, hurdle=replace(hurdle,wacc=.18)), quote, now)
