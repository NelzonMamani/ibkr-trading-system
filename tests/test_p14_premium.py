from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.premium import PremiumObservation, qualifying_families


T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
ROW = PremiumObservation("SPY", T, T + timedelta(days=30), .30, .20, .8)


def test_each_regime_uses_positive_forward_premium_and_matched_prior():
    prior = replace(ROW, observed_at=T-timedelta(hours=1), implied_vol=.34)
    assert qualifying_families(ROW, as_of=T, previous=prior) == (
        "SF_HIGH_VOLATILITY_REGIME", "SF_VOLATILITY_CONTRACTION", "SF_SPREAD_REVERSION")
    prior = replace(prior, implied_vol=.25)
    assert qualifying_families(replace(ROW, iv_rank=.2), as_of=T, previous=prior) == (
        "SF_LOW_VOLATILITY_REGIME", "SF_SPREAD_EXPANSION")


@pytest.mark.parametrize("changes", [dict(implied_vol=.2), dict(iv_rank=2), dict(implied_vol=float("nan")),
                                   dict(implied_vol=1e308), dict(observed_at=T+timedelta(seconds=1)),
                                   dict(observed_at=T-timedelta(minutes=6)), dict(forecast_end=T)])
def test_invalid_or_unprofitable_observation_rejects(changes):
    assert not qualifying_families(replace(ROW, **changes), as_of=T)


@pytest.mark.parametrize("changes", [dict(symbol="QQQ"), dict(forecast_end=T+timedelta(days=20)),
                                   dict(observed_at=T)])
def test_disjoint_or_future_previous_rejects(changes):
    prior = replace(ROW, observed_at=T-timedelta(hours=1))
    assert not qualifying_families(ROW, as_of=T, previous=replace(prior, **changes))
