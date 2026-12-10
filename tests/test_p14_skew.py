from datetime import date, datetime, timedelta, timezone
from dataclasses import replace

import pytest

from src.strategies.volatility_carry_risk_premium.option_quotes import OptionQuote
from src.strategies.volatility_carry_risk_premium.skew import SkewWing, skew_risk_reversal

NOW = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
EXP = date(2027, 1, 15)
PUT = SkewWing(OptionQuote("X", EXP, "P", 95, 2, 2.2, NOW, contract_id=1), -.25, .31, .26, 2)
CALL = SkewWing(OptionQuote("X", EXP, "C", 105, 1.4, 1.5, NOW, contract_id=2), .25, .22, .23, 1.9)


def signal(put=PUT, call=CALL, **kw):
    args = dict(symbol="X", as_of=NOW, forecast_at=NOW, spot=100, collateral=10000, costs=4)
    return skew_risk_reversal(put, call, **(args | kw))


def test_rich_skew_executable_cost_and_payoff():
    s = signal()
    assert s.quoted_skew == pytest.approx(.09) and s.forecast_skew == pytest.approx(.03)
    assert s.expected_net_cash == pytest.approx(36)
    assert s.expiry_cash(symbol="X", settlement_date=EXP, spot=0) == -s.worst_expiry_loss
    assert s.expiry_cash(symbol="X", settlement_date=EXP, spot=111) == 646
    assert s.expiry_cash(symbol="X", settlement_date=EXP, spot=101) == 46
    assert s.expiry_cash(symbol="Y", settlement_date=EXP, spot=100) is None


@pytest.mark.parametrize("kw", [
    {"put": replace(PUT, delta=-.5)}, {"call": replace(CALL, delta=.27)},
    {"put": replace(PUT, quote=replace(PUT.quote, symbol="Y"))},
    {"put": replace(PUT, quote=replace(PUT.quote, observed_at=NOW - timedelta(seconds=8)))},
    {"forecast_at": NOW + timedelta(seconds=1)}, {"collateral": 100}, {"costs": 41},
    {"put": replace(PUT, forecast_iv=.4)}, {"put": replace(PUT, expected_expiry_intrinsic=1000)},
    {"call": replace(CALL, quote=replace(CALL.quote, expiry=date(2027,1,16)))},
    {"put": replace(PUT, executable_iv=float("nan"))},
])
def test_rejections(kw):
    assert signal(**kw) is None
