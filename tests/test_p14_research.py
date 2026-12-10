from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.option_quotes import OptionQuote
from src.strategies.volatility_carry_risk_premium.premium import PremiumObservation
from src.strategies.volatility_carry_risk_premium.research import UnderlyingReceipt
from src.strategies.volatility_carry_risk_premium.strategy import VolatilityCarryRiskPremiumStrategy

NOW = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
EXP = datetime(2027, 1, 15, 21, 0, tzinfo=timezone.utc)
OBS = PremiumObservation("XYZ", NOW, EXP, .3, .2, .8)
STOCK = UnderlyingReceipt("XYZ", NOW, 99.99, 100)
PUT = OptionQuote("XYZ", EXP.date(), "P", 99, 2, 2.2, NOW, contract_id=15)


def run(**changes):
    args = dict(family="SF_HIGH_VOLATILITY_REGIME", variant="CASH_SECURED_PUT", current=OBS,
                underlying=STOCK, legs=(PUT,), as_of=NOW, available_cash=10000, covered_shares=0,
                fee_per_contract=.75)
    return VolatilityCarryRiskPremiumStrategy().assess_options_offline(**(args | changes))


def test_qualified_spread_reaches_cash_secured_assessment():
    result = run()
    assert result.net_opening_credit == 199.25
    assert result.bounded_loss_after_fees == 9700.75
    assert result.collateral_covers_risk


@pytest.mark.parametrize("changes", [dict(underlying=replace(STOCK, symbol="XX")), dict(available_cash=8000),
                                   dict(current=replace(OBS, forecast_end=NOW+timedelta(days=2))),
                                   dict(underlying=replace(STOCK, observed_at=NOW-timedelta(seconds=6))),
                                   dict(family="SF_SPREAD_REVERSION"),dict(current=replace(OBS, implied_vol=.2))])
def test_unqualified_evidence_fails(changes):
    assert run(**changes) is None


def test_unbounded_research_explicitly_fails_collateral_check():
    call = replace(PUT, right="C", strike=101, contract_id=16)
    result = run(variant="SHORT_STRANGLE", legs=(PUT, call))
    assert result is not None and result.bounded_loss_after_fees is None
    assert not result.collateral_covers_risk
