from datetime import datetime, timedelta, timezone
from dataclasses import replace
import pytest

from src.strategies.pairs_divergence_reversion.economic import (
    EconomicTerms, ETFReference, Quote, economic_divergence,
)

NOW = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
L = Quote("A", "USD", 104, 105, NOW)
R = Quote("B", "GBP", 40, 40.1, NOW)
FX = Quote("GBP/USD", "USD", 1.24, 1.25, NOW)
T = EconomicTerms("ADR_LOCAL_PARITY", "A", "B", NOW, NOW, NOW+timedelta(days=1), 2, True)


def run(left=L, right=R, terms=T, **kwargs):
    args = dict(as_of=NOW, costs_bps=10, minimum_net_bps=20, fx=FX)
    return economic_divergence(left, right, terms, **(args | kwargs))


def test_adr_conversion_uses_executable_sides_and_direction():
    x = run()
    assert x.left_side == "SHORT"
    assert x.net_basis_points == pytest.approx((104/(2*40.1*1.25)-1)*10000-10)
    assert run(left=replace(L, bid=94, ask=95)).left_side == "LONG"


@pytest.mark.parametrize("kwargs", [
    {"fx": None}, {"fx": replace(FX, observed=NOW-timedelta(seconds=6))},
    {"fx": replace(FX, contract="USD/GBP")}, {"costs_bps": 800},
    {"terms": replace(T, economic_rights_verified=False)},
    {"terms": replace(T, known_at=NOW+timedelta(seconds=1))},
    {"terms": replace(T, expires_at=NOW)}, {"terms": replace(T, right="C")},
    {"left": replace(L, observed=NOW+timedelta(seconds=1))},
])
def test_bad_references_rejected(kwargs):
    assert run(**kwargs) is None


def test_share_classes_need_ratio_and_matching_terms():
    x = run(right=replace(R, currency="USD", bid=50, ask=50.1), fx=None,
            terms=replace(T, family="SHARE_CLASS_PARITY"))
    assert x.left_side == "SHORT" and x.right_units_per_left == 2


def test_etf_relative_nav_compares_same_benchmark_and_rejects_stale_valuations():
    terms = replace(T, family="SAME_BENCHMARK_ETF_BASIS", right_units_per_left=1)
    right = replace(R, currency="USD", bid=49.99, ask=50)
    refs = (ETFReference("A", "INDEX-TR", "USD", 1, 100, NOW),
            ETFReference("B", "INDEX-TR", "USD", 1, 50, NOW))
    def signal(pair):
        return run(right=right, terms=terms, fx=None, etf_references=pair)
    assert signal(refs).right_units_per_left == 2
    for bad in (dict(benchmark="INDEX-PRICE"), dict(exposure_multiple=2),
                dict(observed=NOW-timedelta(days=1)), dict(currency="CAD")):
        assert signal((refs[0], replace(refs[1], **bad))) is None
