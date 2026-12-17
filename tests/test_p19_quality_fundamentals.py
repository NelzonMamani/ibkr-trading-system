from datetime import date, datetime, timezone
from dataclasses import replace
import pytest
from src.strategies.long_horizon_quality_compounder.quality_fundamentals import METHODS, detect
from src.strategies.long_horizon_quality_compounder.statements import Statement, validated_years

ASOF = datetime(2026,6,1,tzinfo=timezone.utc)

def statements():
    history = []
    for i,year in enumerate(range(2020,2026)):
        revenue = 600+50*i
        net = 90*1.07**i
        values = dict(revenue=revenue, gross_profit=revenue*(.6+i*.01), net_income=net,
                      total_assets=1000, common_equity=500, diluted_shares=60, operating_income=.21*revenue,
                      operating_cash_flow=net+10, capex=25, total_debt=130, cash=50, interest_expense=5,
                      cost_of_goods_sold=.4*revenue, selling_general_admin=.2*revenue, book_equity=500, minority_interest=0,
                      long_term_debt=110-i, current_assets=160+i, current_liabilities=80, equity_issuance=0)
        history.append(Statement(42, f'0000000042-{year%100:02d}-000001',date(year,1,1),
                          date(year,12,31), datetime(year+1,3,1,tzinfo=timezone.utc),tuple(values.items())))
    return history

@pytest.mark.parametrize('method', sorted(METHODS))
def test_qualified_history_and_rejection(method):
    years = validated_years(statements(),issuer_cik=42,as_of=ASOF)
    assert detect(method,years)
    assert not detect(method,years[:-1]+({},))

def test_high_score_requires_eight_and_missing_facts_block():
    years = validated_years(statements(),issuer_cik=42,as_of=ASOF)
    base = years[-1]
    assert detect('PIOTROSKI_STRENGTH', (*years[:-1],dict(base,equity_issuance=3)))
    assert not detect('PIOTROSKI_STRENGTH', (*years[:-1],dict(base,equity_issuance=3,long_term_debt=150)))

def test_suppressed_future_restatement_known_amendment_conflicts_and_gaps():
    history = statements()
    last = history[-1]
    amendment = replace(last,accession='0000000042-26-000002', form='10-K/A',
                        known_at=ASOF,facts=(('revenue',1.),))
    future = replace(amendment,known_at=datetime(2026,7,1,tzinfo=timezone.utc))
    def read(rows):
        return validated_years(rows,issuer_cik=42,as_of=ASOF)
    assert read(history+[future]) == read(history)
    assert read(history+[amendment])[-1] == {'revenue':1.}
    assert not read(history+[amendment,replace(amendment,accession='0000000042-26-000003')])
    assert not read(history[:2]+history[3:])
    assert not read(history[:-2])
    for change in (dict(issuer_cik=43),dict(currency='GBP'),dict(facts=(('x',float('nan')),)),
                   dict(facts=(('x',1.),('x',2.))),dict(known_at=datetime(2025,1,1,tzinfo=timezone.utc))):
        assert not read(history[:-1]+[replace(last,**change)])


def test_interest_and_noncontrolling_interests_reduce_profit_to_book():
    years = validated_years(statements(),issuer_cik=42,as_of=ASOF)
    assert not detect('OPERATING_PROFIT_TO_BOOK', (*years[:-1],dict(years[-1], minority_interest=5000)))
    assert not detect('OPERATING_PROFIT_TO_BOOK', (*years[:-1],dict(years[-1], interest_expense=400)))


@pytest.mark.parametrize('form', ['20-F', '40-F'])
def test_foreign_annual_filings_require_consolidated_usd_and_observed_amendment(form):
    last = replace(statements()[-1],form=form)
    amended = replace(last,accession='0000000042-26-000002', form=form+'/A', known_at=ASOF)
    def read(row):
        return validated_years(row, issuer_cik=42, as_of=ASOF)
    assert read([last,amended]) == (dict(last.facts),)
    assert not read([replace(last,consolidated=False)])
    assert not read([replace(last,currency='CAD')])
    assert not read([replace(last,form='6-K')])


@pytest.mark.parametrize(("method", "denominator"), [
    ("OPERATING_PROFIT_TO_BOOK", "book_equity"),
    ("GROSS_PROFITABILITY", "total_assets"),
])
def test_finite_filing_facts_must_produce_a_finite_ratio(method, denominator):
    history = statements()
    assert detect(method, validated_years(history, issuer_cik=42, as_of=ASOF))
    latest = history[-1]
    facts = {**dict(latest.facts), denominator: 5e-324}
    history[-1] = replace(latest, facts=tuple(facts.items()))

    years = validated_years(history, issuer_cik=42, as_of=ASOF)

    assert years[-1][denominator] == 5e-324
    assert not detect(method, years)


def test_nonfinite_revenue_is_refused_by_statement_and_profitability_screens():
    history = statements()
    latest = history[-1]
    facts = {**dict(latest.facts), "revenue": float("nan")}
    years = validated_years(history, issuer_cik=42, as_of=ASOF)

    assert not validated_years(
        [*history[:-1], replace(latest, facts=tuple(facts.items()))], issuer_cik=42, as_of=ASOF,
    )
    assert not detect("OPERATING_PROFIT_TO_BOOK", (*years[:-1], facts))


@pytest.mark.parametrize(("method", "denominator"), [
    ("PERSISTENT_ROE", "common_equity"),
    ("PERSISTENT_ROA", "total_assets"),
    ("LOW_ACCRUALS", "total_assets"),
])
def test_average_balance_screens_refuse_infinite_ratios(method, denominator):
    history = statements()
    assert detect(method, validated_years(history, issuer_cik=42, as_of=ASOF))
    for index in (-2, -1):
        latest = history[index]
        facts = {**dict(latest.facts), denominator: 5e-324}
        history[index] = replace(latest, facts=tuple(facts.items()))

    years = validated_years(history, issuer_cik=42, as_of=ASOF)

    assert years[-1][denominator] == 5e-324
    assert not detect(method, years)
