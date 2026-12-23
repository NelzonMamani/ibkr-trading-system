"""Market trend and breadth decisions for finite price windows."""

from math import inf, nextafter

import pytest

from src.strategies.cross_sectional_relative_strength_rotation.regime import allow_regime


@pytest.mark.parametrize(("last", "expected"), [
    (1.1e308, True),
    (nextafter(1e308, inf), True),
    (1e308, False),
    (9e307, False),
])
def test_market_trend_handles_finite_prices_with_overflowing_sum(last, expected):
    benchmark = [1e308] * 199 + [last]

    assert allow_regime("MARKET_TREND_200", closes=None, benchmark_closes=benchmark) is expected


@pytest.mark.parametrize(("last_prices", "expected"), [
    ([1.1e308, 1.2e308, 1e308], True),
    ([1.1e308, 9e307, 1e308], False),
    ([1.1e308, 1e308], False),
])
def test_breadth_uses_strict_majority_when_price_sums_overflow(last_prices, expected):
    universe = [[1e308] * 199 + [last] for last in last_prices]

    assert allow_regime("BREADTH_200", closes=None, universe_closes=universe) is expected
