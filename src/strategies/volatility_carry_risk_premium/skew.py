"""One-pair 25-delta short-put/long-call research. All IVs use decimal units."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from .option_quotes import OptionQuote, finite_number, validate_option_quotes


@dataclass(frozen=True)
class SkewWing:
    quote: OptionQuote
    delta: float
    executable_iv: float  # put bid IV when selling, call ask IV when buying
    forecast_iv: float
    expected_expiry_intrinsic: float  # independent physical forecast, cash per share


@dataclass(frozen=True)
class SkewRiskReversal:
    setup: str
    put: OptionQuote
    call: OptionQuote
    quoted_skew: float
    forecast_skew: float
    net_entry_credit: float
    costs: float
    expected_net_cash: float
    worst_expiry_loss: float
    risks: tuple[str, ...] = ("POSITIVE_DELTA", "SHORT_PUT_GAP_RISK", "EARLY_ASSIGNMENT")

    def expiry_cash(self, *, symbol, settlement_date, spot):
        """Hypothetical terminal economic payoff before any interim assignment."""
        if (symbol != self.put.symbol or settlement_date != self.put.expiry
                or not finite_number(spot) or spot < 0):
            return None
        return self.net_entry_credit - self.costs + self.put.multiplier * (
            max(spot - self.call.strike, 0) - max(self.put.strike - spot, 0)
        )


def skew_risk_reversal(put, call, *, symbol, as_of, forecast_at, spot, collateral, costs):
    """Require positive physical-forecast expectancy and rich executable put-minus-call IV.

    Both wing measurements are contemporaneous with their associated quote.
    Spot is supplied for the same assessment time. Forecasts refer to that
    underlying and expiry. Cash collateral covers one contract's downside.
    """
    if not isinstance(put, SkewWing) or not isinstance(call, SkewWing):
        return None
    if not validate_option_quotes((put.quote, call.quote), symbol=symbol, as_of=as_of):
        return None
    if (not isinstance(forecast_at, datetime) or forecast_at.utcoffset() is None
            or not timedelta(0) <= as_of - forecast_at <= timedelta(days=1)
            or not all(finite_number(value) for value in (spot, collateral, costs))
            or costs < 0 or collateral < 0 or not put.quote.strike < spot < call.quote.strike
            or put.quote.right != "P" or call.quote.right != "C"):
        return None
    for wing in (put, call):
        if (not all(finite_number(v) for v in (wing.delta, wing.executable_iv, wing.forecast_iv,
                                               wing.expected_expiry_intrinsic))
                or min(wing.executable_iv, wing.forecast_iv) <= 0 or wing.expected_expiry_intrinsic < 0):
            return None
    if (not -.27 <= put.delta <= -.23 or not .23 <= call.delta <= .27
            or abs(call.delta + put.delta) > .0100000001 or put.expected_expiry_intrinsic > put.quote.strike):
        return None
    quoted_skew = put.executable_iv - call.executable_iv
    forecast_skew = put.forecast_iv - call.forecast_iv
    multiplier = put.quote.multiplier
    net_credit = (put.quote.bid - call.quote.ask) * multiplier
    forecast_cash = net_credit + (call.expected_expiry_intrinsic - put.expected_expiry_intrinsic) * multiplier - costs
    worst_loss = max(0.0, put.quote.strike * multiplier - net_credit + costs)
    if quoted_skew <= forecast_skew or forecast_cash <= 1e-10 or collateral < worst_loss:
        return None
    return SkewRiskReversal("SKEW_RISK_REVERSAL", put.quote, call.quote, quoted_skew,
                            forecast_skew, net_credit, costs, forecast_cash, worst_loss)
