"""All statement-only screens pass through the normal SIM watchlist."""
from dataclasses import replace
import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.long_horizon_quality_compounder import quality_fundamentals, quality_growth
from test_p19_compounder_watchlist import compounder, run
from test_p19_quality_fundamentals import statements
from test_p19_quality_growth import filings


@pytest.mark.parametrize('method', sorted(quality_fundamentals.METHODS | quality_growth.METHODS))
def test_financial_screen_to_confirmed_watchlist_intent(compounder, method):
    row, quote, now = compounder
    if method in quality_fundamentals.METHODS:
        history = tuple(replace(s, issuer_cik=row.issuer_cik) for s in statements())
    else:
        # Keep the earnings/FCF growth path and set shares to the fixture's price scale.
        years = [dict(y, diluted_shares=y['diluted_shares']/10) for y in filings()]
        history = tuple(replace(s, facts=tuple(y.items())) for s,y in zip(row.statements, years))
    row = replace(row, statements=history, method=method)
    idea, = run(StrategyRunner(), row, quote, now)
    assert (idea.pattern_name, idea.setup_family_id, idea.trigger_id) == (
        method, 'SF_LONG_TERM_ACCUMULATION', 'XL_MEASURED_MOVE')
    assert idea.setup_metadata['accession'] == history[-1].accession
    assert idea.setup_metadata['max_price'] >= quote.ask
