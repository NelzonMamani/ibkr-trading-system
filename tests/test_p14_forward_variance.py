from datetime import timedelta, datetime, timezone
from dataclasses import replace
from math import log

import pytest
from src.strategies.volatility_carry_risk_premium.forward_variance import (
    VarianceTerm, ForwardForecast, sell_forward_variance, settle_forward_variance,
)

NOW = datetime(2026, 12, 1, 21, tzinfo=timezone.utc)
GRID = tuple(NOW + timedelta(days=d) for d in (0, 1, 2, 3))
NEAR = VarianceTerm("SPX", NOW, GRID[:2], GRID[-1], .045, .05)
FAR = VarianceTerm("SPX", NOW, GRID, GRID[-1], .06, .07)
FORECAST = ForwardForecast("SPX", NOW, GRID[1:], .04)


def open_trade(near=NEAR, far=FAR, forecast=FORECAST, fees=1):
    return sell_forward_variance(near, far, forecast, NOW, forward_notional=1000,
                                 fees=fees, minimum_net_premium=2)


def test_front_long_far_short_on_executable_sides_and_exact_forward_return_dates():
    trade = open_trade()
    assert trade.sold_forward_strike == pytest.approx((3*.06-.05)/2)
    assert (trade.long_near_notional, trade.short_far_notional) == (500, -1500)
    fixes = tuple(zip(GRID[1:], (100, 102, 98)))
    net = settle_forward_variance(trade, "SPX", fixes, GRID[-1])
    rv = 252*(log(1.02)**2 + log(98/102)**2)/2
    assert net == pytest.approx((.065-rv)*1000 - 1)
    assert net < 0
    assert settle_forward_variance(trade, "SPX", fixes[:-1], GRID[-1]) is None
    assert settle_forward_variance(trade, "SPX", fixes, GRID[-2]) is None
    assert settle_forward_variance(trade, "QQQ", fixes, GRID[-1]) is None


@pytest.mark.parametrize("kwargs", [
    {"far":replace(FAR, observed=NOW+timedelta(seconds=1))},
    {"near":replace(NEAR, observed=NOW-timedelta(seconds=61))},
    {"far":replace(FAR, underlying="QQQ")}, {"near":replace(NEAR, payment_date=GRID[1])},
    {"near":replace(NEAR, convention="CAPPED")}, {"far":replace(FAR, annualization=365)},
    {"far":replace(FAR, fixings=(GRID[0], GRID[2], GRID[3]))},
    {"forecast":replace(FORECAST, fixings=GRID)}, {"forecast":replace(FORECAST, as_of=GRID[1])},
    {"forecast":replace(FORECAST, annualized_variance=.08)}, {"fees":30},
])
def test_mismatched_term_inputs_or_inadequate_net_premium_fail(kwargs):
    assert open_trade(**kwargs) is None
