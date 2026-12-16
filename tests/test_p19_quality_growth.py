import pytest
from src.strategies.long_horizon_quality_compounder.quality_growth import METHODS, detect


def filings():
    return [dict(revenue=100*1.1**i, gross_profit=50*1.1**i, nopat=10+2*i,
                 invested_capital=60+5*i, capex=6., depreciation=4.,
                 noncash_working_capital=10+2*i, net_income=8*1.1**i,
                 diluted_shares=100-2*i, operating_cash_flow=20*1.1**i,
                 repurchases=2., dividends_paid=3*1.1**i) for i in range(4)]


@pytest.mark.parametrize('method', sorted(METHODS))
def test_four_year_screen(method):
    assert detect(method, filings())
    assert not detect(method, filings()[:-1])
    assert not detect(method, [{}, *filings()[1:]])


@pytest.mark.parametrize('method,changes', [
    ('INCREMENTAL_ROIC', {'invested_capital':59}),
    ('PRODUCTIVE_REINVESTMENT', {'capex':0}),
    ('DURABLE_REVENUE_GROWTH', {'revenue':120}),
    ('EPS_PER_SHARE_COMPOUNDING', {'diluted_shares':160}),
    ('FCF_PER_SHARE_COMPOUNDING', {'capex':18}),
    ('MARGIN_RESILIENCE', {'gross_profit':45}),
    ('FUNDED_SHARE_RETIREMENT', {'repurchases':100}),
    ('COVERED_DIVIDEND_GROWTH', {'dividends_paid':100}),
])
def test_failure_cases(method, changes):
    rows = filings()
    rows[-1].update(changes)
    assert not detect(method, rows)


def test_buybacks_cannot_substitute_for_growing_aggregate_earnings():
    rows = filings()
    for i, r in enumerate(rows):
        r.update(net_income=8, diluted_shares=100-12*i)
    assert not detect('EPS_PER_SHARE_COMPOUNDING', rows)


def test_revenue_growth_refuses_an_integer_outside_float_range():
    rows = filings()
    assert detect("DURABLE_REVENUE_GROWTH", rows)
    rows[-1]["revenue"] = 10**400

    assert not detect("DURABLE_REVENUE_GROWTH", rows)


@pytest.mark.parametrize("method", [
    "EPS_PER_SHARE_COMPOUNDING",
    "FCF_PER_SHARE_COMPOUNDING",
    "COVERED_DIVIDEND_GROWTH",
])
def test_growth_refuses_nonfinite_per_share_results(method):
    rows = filings()
    assert detect(method, rows)
    rows[-1]["diluted_shares"] = 5e-324

    assert not detect(method, rows)


def test_fcf_growth_refuses_a_per_share_conversion_that_overflows():
    rows = filings()
    rows[0].update(operating_cash_flow=-(10**308), capex=10**308, diluted_shares=1)

    assert not detect("FCF_PER_SHARE_COMPOUNDING", rows)
