"""Read-only assessment of a volatility-premium signal and its proposed option package."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .multi_option import MULTI_OPTION_FAMILIES, MultiOptionAssessment, measure_multi_option
from .option_quotes import finite_number, validate_option_quotes
from .premium import PremiumObservation, PremiumRules, qualifying_families
from .single_options import CarryMeasurement, SINGLE_VARIANTS, measure_single_carry


@dataclass(frozen=True)
class UnderlyingReceipt:
    symbol: str
    observed_at: datetime
    bid: float
    ask: float


@dataclass(frozen=True)
class OptionResearchResult:
    family: str
    variant: str
    structure: CarryMeasurement | MultiOptionAssessment
    variance_spread: float
    opening_fees: float
    bounded_loss_after_fees: float | None
    net_opening_credit: float
    collateral_covers_risk: bool


def assess_options(family, variant, current: PremiumObservation, underlying: UnderlyingReceipt,
                   legs, *, as_of, available_cash, covered_shares, fee_per_contract,
                   previous=None, rules=PremiumRules()):
    """Join time-matched signal, underlying and option receipts. No position or order is created."""
    if family not in qualifying_families(current, previous=previous, as_of=as_of, rules=rules):
        return None
    if (not isinstance(underlying, UnderlyingReceipt) or underlying.symbol != current.symbol
            or not isinstance(underlying.observed_at, datetime) or underlying.observed_at.utcoffset() is None
            or not timedelta(0) <= as_of - underlying.observed_at <= timedelta(seconds=5)
            or not all(finite_number(value) for value in (underlying.bid, underlying.ask, available_cash, fee_per_contract))
            or not 0 < underlying.bid <= underlying.ask or min(available_cash, fee_per_contract) < 0
            or type(covered_shares) is not int or covered_shares < 0
            or not validate_option_quotes(legs, symbol=current.symbol, as_of=as_of)
            or current.forecast_end.astimezone(ZoneInfo("America/New_York")).date() != legs[0].expiry):
        return None
    spot = underlying.bid / 2 + underlying.ask / 2
    fees = fee_per_contract * len(legs)
    if variant in SINGLE_VARIANTS:
        result = measure_single_carry(variant, legs=legs, symbol=current.symbol, spot=underlying.ask if variant == "BUY_WRITE" else spot,
                                      as_of=as_of, available_cash=available_cash-fees, covered_shares=covered_shares)
        if result is None:
            return None
        loss = result.maximum_loss + fees
        credit = result.option_credit - fees
        covered = True  # available cash and stock verified by measure_single_carry
    elif variant in MULTI_OPTION_FAMILIES:
        result = measure_multi_option(variant, legs, symbol=current.symbol, spot=spot,
                                      as_of=as_of, fees_per_contract=fee_per_contract)
        if result is None:
            return None
        loss = result.max_loss
        credit = result.net_credit
        covered = loss is not None and loss <= available_cash
    else:
        return None
    if credit <= 0:
        return None
    return OptionResearchResult(family, variant, result, current.variance_spread, fees, loss, credit, covered)
