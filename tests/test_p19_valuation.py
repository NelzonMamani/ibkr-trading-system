from datetime import datetime, timedelta, timezone
from dataclasses import replace
import pytest
from src.strategies.long_horizon_quality_compounder.valuation import METHODS, ValuationReference, detect


NOW = datetime(2026, 9, 10, tzinfo=timezone.utc)
REF = ValuationReference(7, "filing-1", NOW-timedelta(days=30), NOW-timedelta(days=30), 12, share_basis_verified=True)
BASE = dict(operating_cash_flow=160, capex=40, reported_maintenance_capex=30, diluted_shares=100, net_income=110)


def screen(method, price=10, ref=REF, rows=None):
    return detect(method, [BASE]*3 if rows is None else rows, price, ref, con_id=7, as_of=NOW)


@pytest.mark.parametrize("method", sorted(METHODS))
def test_qualification_requires_real_earnings_cash_and_reasonable_price(method):
    assert screen(method)
    assert not screen(method, price=100)
    for field, value in (("capex", -5), ("operating_cash_flow", float("nan")), ("net_income", -2)):
        assert not screen(method, rows=[BASE, {**BASE, field:value}, BASE])
    assert not screen(method, rows=[BASE, BASE])


def test_one_off_windfall_does_not_inflate_normalized_cash():
    modest = {**BASE, "operating_cash_flow":70}
    assert not screen("NORMALIZED_FCF_YIELD", rows=[modest, modest, BASE])
    assert screen("QUALITY_AT_FAIR_PRICE", rows=[modest, BASE, BASE])
    assert not screen("CONSERVATIVE_VALUE_DISCOUNT", rows=[modest, BASE, BASE])


@pytest.mark.parametrize("changes", [
    {"con_id": 8}, {"currency": "GBP"}, {"share_basis_verified": False}, {"accession": ""},
    {"known_at": NOW+timedelta(days=1)}, {"quoted_at": NOW-timedelta(days=91)},
    {"reference_ask": 10.1},
])
def test_pullback_requires_comparable_prior_price(changes):
    assert not screen("QUALITY_VALUATION_PULLBACK", ref=replace(REF, **changes))


def test_share_dilution_reprices_entire_history():
    assert not screen("QUALITY_AT_FAIR_PRICE", rows=[BASE, BASE, {**BASE, "diluted_shares": 250}])

def test_disclosed_sustaining_spend_can_differ_from_growth_spend():
    rows = [{**BASE, "operating_cash_flow": 120, "capex": 130, "reported_maintenance_capex": 40}]*3
    assert screen("OWNER_EARNINGS_YIELD", rows=rows)
    assert not screen("NORMALIZED_FCF_YIELD", rows=rows)


@pytest.mark.parametrize("spend", [None, -1, 41, float("nan")])
def test_owner_earnings_requires_explicit_consistent_disclosure(spend):
    assert not screen("OWNER_EARNINGS_YIELD", rows=[BASE, {**BASE, "reported_maintenance_capex": spend}, BASE])


def test_valuation_rejects_unrepresentable_price_and_filing_inputs():
    assert not screen("NORMALIZED_FCF_YIELD", price=10**400)
    assert not screen("NORMALIZED_FCF_YIELD", rows=[{**BASE, "capex": 10**400}] * 3)
    assert not screen("OWNER_EARNINGS_YIELD", rows=[{**BASE, "reported_maintenance_capex": 10**400}] * 3)
    assert not screen("QUALITY_VALUATION_PULLBACK", ref=replace(REF, reference_ask=10**400))


@pytest.mark.parametrize("method", sorted(METHODS))
def test_valuation_rejects_nonfinite_per_share_results(method):
    assert screen(method)
    rows = [BASE, BASE, {**BASE, "diluted_shares": 5e-324}]

    assert not screen(method, rows=rows)
