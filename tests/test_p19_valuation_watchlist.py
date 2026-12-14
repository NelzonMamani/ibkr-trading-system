from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategies.long_horizon_quality_compounder.valuation import METHODS, ValuationReference
from src.strategy.strategy_runner import StrategyRunner
from test_p19_compounder_watchlist import compounder, run


@pytest.mark.parametrize("method", sorted(METHODS))
def test_qualified_business_can_enter_at_a_disciplined_price(compounder, method):
    row, quote, now = compounder
    reference_time = now - timedelta(days=30)
    ref = ValuationReference(42, row.statements[-1].accession, reference_time, reference_time, 25,
                             share_basis_verified=True)
    # Favorable three-year cash and profit records, known before the opening.
    facts = tuple((k, 300 if k in {"operating_cash_flow", "net_income"} else v)
                  for k,v in row.statements[-1].facts) + (("reported_maintenance_capex", 20),)
    statements = tuple(replace(s, facts=facts) for s in row.statements)
    row = replace(row, statements=statements, method=method, valuation_reference=ref)
    idea, = run(StrategyRunner(), row, quote, now)
    assert (idea.pattern_name, idea.setup_family_id) == (method, row.family)

    # Same earnings, cash and price. Enlarge the capital base, remove gross
    # profitability and supply no reinvestment evidence: quality thesis fails.
    weak = tuple((k, 100000 if k == "total_assets" else 0 if k == "gross_profit" else v) for k,v in facts)
    cheap = replace(row, statements=tuple(replace(s, facts=weak) for s in statements))
    assert run(StrategyRunner(), cheap, quote, now) == []
