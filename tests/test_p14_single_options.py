from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.single_options import measure_single_carry
from src.strategies.volatility_carry_risk_premium.option_quotes import OptionQuote


NOW = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
PUT = OptionQuote("ABC", date(2027, 1, 15), "P", 95, 2, 2.2, NOW, contract_id=1)
CALL = replace(PUT, right="C", strike=105, contract_id=2)
PUT_WING = replace(PUT, strike=90, bid=0.8, ask=1, contract_id=3)
CALL_WING = replace(CALL, strike=110, bid=0.8, ask=1, contract_id=4)


def measure(variant, legs, **changes):
    values = dict(symbol="ABC", as_of=NOW, spot=100, available_cash=10_000, covered_shares=100)
    return measure_single_carry(variant, legs=legs, **(values | changes))


@pytest.mark.parametrize("variant,legs,loss,gain,cash,shares,worst,best", [
    ("CASH_SECURED_PUT", [PUT], 9300, 200, 9500, 0, 0, 200),
    ("COVERED_CALL", [CALL], 9800, 700, 0, 100, 0, 200),
    ("BUY_WRITE", [CALL], 9800, 700, 10000, 0, 0, 200),
    ("PUT_CREDIT_SPREAD", [PUT, PUT_WING], 400, 100, 400, 0, 80, 200),
    ("CALL_CREDIT_SPREAD", [CALL, CALL_WING], 400, 100, 400, 0, 200, 0),
    ("CREDIT_COLLAR", [CALL, PUT_WING], 900, 600, 0, 100, 0, 200),
])
def test_one_lot_payoffs_and_collateral(variant, legs, loss, gain, cash, shares, worst, best):
    result = measure(variant, legs)
    assert (result.maximum_loss, result.maximum_profit, result.cash_required,
            result.existing_shares_required) == (loss, gain, cash, shares)
    assert result.expiration_pnl(worst) == -loss
    assert result.expiration_pnl(best) == gain
    if cash:
        assert measure(variant, legs, available_cash=cash - .01) is None
    if shares:
        assert measure(variant, legs, covered_shares=shares - 1) is None


@pytest.mark.parametrize("changes", [
    {"right": "?"}, {"symbol": "OTHER"}, {"contract_id": 0}, {"multiplier": 10},
    {"observed_at": NOW + timedelta(microseconds=1)}, {"observed_at": NOW - timedelta(seconds=6)},
    {"observed_at": NOW.replace(tzinfo=None)}, {"expiry": NOW.date()}, {"bid": 0},
    {"bid": float("nan")}, {"ask": 1.99}, {"strike": True}, {"strike": 101},
])
def test_contract_and_quote_rejections(changes):
    assert measure("CASH_SECURED_PUT", [replace(PUT, **changes)]) is None


@pytest.mark.parametrize("variant,legs", [
    ("CREDIT_COLLAR", [PUT, CALL]), ("COVERED_CALL", [CALL, PUT]),
    ("CALL_CREDIT_SPREAD", [CALL_WING, CALL]), ("PUT_CREDIT_SPREAD", [PUT, PUT]),
    ("PUT_CREDIT_SPREAD", [PUT, replace(PUT_WING, expiry=date(2027, 2, 19))]),
    ("PUT_CREDIT_SPREAD", [PUT, replace(PUT_WING, contract_id=PUT.contract_id)]),
    ("PUT_CREDIT_SPREAD", [PUT, replace(PUT_WING, ask=2.1)]),
    ("CALL_CREDIT_SPREAD", [replace(CALL, bid=7, ask=7.1), CALL_WING]),
])
def test_package_rejections(variant, legs):
    assert measure(variant, legs) is None


def test_intermediate_payoff_and_invalid_settlement():
    result = measure("PUT_CREDIT_SPREAD", [PUT, PUT_WING])
    assert result.expiration_pnl(93.5) == -50
    with pytest.raises(ValueError):
        result.expiration_pnl(float("nan"))


def test_covered_combo_requires_independent_share_and_cash_collateral():
    changes = {"available_cash": 19000, "covered_shares": 200, "package_count": 2}
    result = measure("COVERED_COMBO", [CALL, PUT], **changes)
    assert (result.signed_contracts, result.cash_required, result.existing_shares_required) == (
        (-2, -2), 19000, 200)
    assert result.maximum_loss == -result.expiration_pnl(0) == 38200
    assert result.maximum_profit == result.expiration_pnl(150) == 1800
    assert result.expiration_pnl(97) == 200
    for changes in (changes | {"available_cash": 18999}, changes | {"covered_shares": 199}):
        assert measure("COVERED_COMBO", [CALL, PUT], **changes) is None


def test_put_spread_collar_protects_only_between_put_strikes():
    legs = [CALL, PUT, PUT_WING]
    result = measure("PUT_SPREAD_COLLAR", legs)
    assert result.signed_contracts == (-1, 1, -1)
    assert result.option_credit == pytest.approx(60)
    assert result.maximum_loss == pytest.approx(9440)
    assert result.expiration_pnl(0) == pytest.approx(-result.maximum_loss)
    assert result.expiration_pnl(90) == pytest.approx(result.expiration_pnl(95))
    assert result.expiration_pnl(85) == pytest.approx(result.expiration_pnl(90) - 500)
    assert result.maximum_profit == pytest.approx(result.expiration_pnl(150))
    assert measure("PUT_SPREAD_COLLAR", legs, covered_shares=99) is None
    assert measure("PUT_SPREAD_COLLAR", [CALL, PUT_WING, PUT]) is None
    assert measure("PUT_SPREAD_COLLAR", [CALL, replace(PUT, ask=3), PUT_WING]) is None
    zero = measure("PUT_SPREAD_COLLAR", [CALL, replace(PUT, ask=3), replace(PUT_WING, bid=1)])
    assert zero.option_credit == 0


@pytest.mark.parametrize("count", [0, -1, True, 1.5])
def test_package_count_must_be_positive_whole_contracts(count):
    assert measure("BUY_WRITE", [CALL], package_count=count) is None


def test_covered_call_rejects_nonfinite_scaled_profit():
    assert measure("COVERED_CALL", [replace(CALL, strike=1e308)]) is None
