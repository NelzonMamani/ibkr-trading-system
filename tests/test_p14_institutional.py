from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.institutional import (
    VarianceQuote, VarianceSettlement, long_dispersion, short_variance,
)

NOW = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
END = NOW + timedelta(days=30)
BUDGET = dict(notional=1000, costs=1, max_age=timedelta(minutes=1))
INDEX = VarianceQuote("INDEX", NOW, END, "regular close ACT schedule", NOW, .031, .033, .02, NOW)
MEMBER = replace(INDEX, symbol="AA", bid_variance=.039, ask_variance=.041, forecast_variance=.04)
BASKET = [(0.5, MEMBER), (.5, replace(MEMBER, symbol="BB"))]


def dispersion(members=BASKET, index=INDEX, **kwargs):
    opts = dict(BUDGET, basket_symbols=("AA", "BB"), weight_asof=NOW)
    return long_dispersion(index, members, NOW, **(opts | kwargs))


def final(q, value):
    return VarianceSettlement(q.symbol, q.start, q.end, q.schedule_id, q.end, value)


def test_short_swap_actual_minus_strike_units_and_tails():
    result = short_variance(INDEX, NOW, **BUDGET)
    assert result.forecast_net_cash == pytest.approx(10)
    assert result.settlement_cash([final(INDEX, .04)], END) == pytest.approx(-10)
    assert result.settlement_cash([final(INDEX, 0)], END) == pytest.approx(30)


@pytest.mark.parametrize("changes", [
    {"available_at": NOW + timedelta(seconds=1)}, {"forecast_at": NOW + timedelta(seconds=1)},
    {"forecast_at": NOW - timedelta(minutes=2)}, {"ask_variance": .02},
    {"forecast_variance": .03}, {"bid_variance": float("nan")}, {"schedule_id": ""},
    {"start": NOW.replace(tzinfo=None)},
])
def test_bad_entry_or_costs(changes):
    assert short_variance(replace(INDEX, **changes), NOW, **BUDGET) is None


def test_dispersion_requires_correlation_and_executable_edge():
    result = dispersion()
    assert result.implied_correlation == pytest.approx(.6)
    assert result.forecast_correlation == pytest.approx(0)
    assert result.forecast_net_cash == pytest.approx(9)
    rows = [final(INDEX, .02)] + [final(q, .04) for _, q in BASKET]
    assert result.settlement_cash(rows, END) == pytest.approx(9)
    assert result.settlement_cash(rows[:2], END) is None
    assert result.settlement_cash(rows + rows[:1], END) is None
    assert result.settlement_cash([replace(rows[0], schedule_id="wrong")] + rows[1:], END) is None
    assert result.settlement_cash(rows, NOW) is None
    assert dispersion(costs=11) is None
    assert dispersion(index=replace(INDEX, forecast_variance=.034)) is None


@pytest.mark.parametrize("bad", [
    {"weight_asof": NOW + timedelta(seconds=1)}, {"basket_symbols": ("AA", "BB", "CC")},
    {"members": BASKET[:1]}, {"members": [BASKET[0], BASKET[0]]},
    {"members": [BASKET[0], (.4, BASKET[1][1])]},
    {"members": [BASKET[0], (.5, replace(BASKET[1][1], end=END+timedelta(days=1)))]},
    {"index": replace(INDEX, bid_variance=.06, ask_variance=.07)},
])
def test_dispersion_refuses_invalid_baskets(bad):
    assert dispersion(**bad) is None
