from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.multi_option import measure_multi_option
from src.strategies.volatility_carry_risk_premium.option_quotes import OptionQuote


NOW = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)


def quote(right, strike, bid, ask, contract_id):
    return OptionQuote(symbol="XYZ", expiry=date(2027, 1, 15), right=right,
                       strike=strike, bid=bid, ask=ask, observed_at=NOW,
                       multiplier=100, contract_id=contract_id)


def package(family):
    centered = family in {"IRON_BUTTERFLY", "SHORT_STRADDLE"}
    put, call = (100, 100) if centered else (98, 102)
    quotes = [quote("P", put, 2, 2.2, 1), quote("C", call, 2.5, 2.7, 2)]
    if family.startswith("IRON"):
        quotes.extend([quote("P", put - 5, .5, .7, 3), quote("C", call + 6, .6, .8, 4)])
    return quotes


def assess(family, legs):
    return measure_multi_option(family, legs, symbol="XYZ", spot=100, as_of=NOW,
                                fees_per_contract=0.5)


@pytest.mark.parametrize("family", ["SHORT_STRADDLE", "SHORT_STRANGLE", "IRON_CONDOR", "IRON_BUTTERFLY"])
def test_complete_package_payoff_and_marks(family):
    legs = package(family)
    result = assess(family, legs[::-1])
    protected = family.startswith("IRON")
    expected = 298 if protected else 449
    assert result.max_gain == pytest.approx(expected)
    assert result.expiry_pnl(100) == pytest.approx(expected)
    assert all(abs(result.expiry_pnl(k)) < 1e-8 for k in result.break_evens)
    if protected:
        assert result.max_loss == pytest.approx(302)
        assert result.expiry_pnl(1000) == pytest.approx(-302)
        assert result.expiry_pnl(0) == pytest.approx(-202)
    else:
        assert result.max_loss is None
        assert result.expiry_pnl(100000) < -9000000
    later = NOW + timedelta(seconds=1)
    refreshed = [replace(q, observed_at=later) for q in legs]
    assert result.liquidation_pnl(refreshed, as_of=later, fees_per_contract=.5) == pytest.approx(-21*len(legs))
    assert result.liquidation_pnl(legs, as_of=later) is None
    assert result.liquidation_pnl(refreshed[:-1], as_of=later) is None
    assert result.liquidation_pnl([replace(refreshed[0], strike=75), *refreshed[1:]], as_of=later) is None


@pytest.mark.parametrize("family", ["SHORT_STRADDLE", "SHORT_STRANGLE", "IRON_CONDOR", "IRON_BUTTERFLY"])
def test_rejects_mixed_expiry_and_stale_or_invalid_shape(family):
    legs = package(family)
    for change in (dict(expiry=date(2027, 1, 22)), dict(observed_at=NOW + timedelta(seconds=3)),
                   dict(symbol="ABC"), dict(right="C"), dict(contract_id=legs[1].contract_id)):
        assert assess(family, [replace(legs[0], **change), *legs[1:]]) is None
    assert assess(family, [replace(legs[0], strike=103), *legs[1:]]) is None
    assert measure_multi_option(family, legs, symbol="XYZ", spot=100,
                                as_of=NOW, fees_per_contract=1000) is None


def test_malformed_input_and_impossible_short_credit():
    family = "SHORT_STRADDLE"
    put, call = package(family)
    assert assess(family, None) is None
    assert assess(family, [put, replace(call, bid=101, ask=102)]) is None
    # Equal strikes alone cannot make a center near the underlying.
    assert assess(family, [replace(put, strike=110), replace(call, strike=110)]) is None
