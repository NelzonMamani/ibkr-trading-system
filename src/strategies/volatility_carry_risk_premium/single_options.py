"""One-lot single-underlying option payoffs for offline P14 structure screening.

The volatility-premium signal is evaluated upstream. This module evaluates
the collateral and expiry payoff only, before fees, dividends and assignment.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from .option_quotes import OptionQuote, finite_number, validate_option_quotes


SINGLE_VARIANTS = frozenset({
    "CASH_SECURED_PUT", "COVERED_CALL", "BUY_WRITE", "PUT_CREDIT_SPREAD",
    "CALL_CREDIT_SPREAD", "CREDIT_COLLAR", "COVERED_COMBO", "PUT_SPREAD_COLLAR",
})


@dataclass(frozen=True)
class CarryMeasurement:
    variant: str
    legs: tuple[OptionQuote, ...]
    signed_contracts: tuple[int, ...]
    spot: float
    stock_shares: int
    option_credit: float  # dollars per complete one-lot package
    maximum_loss: float  # measured from the supplied underlying reference price
    maximum_profit: float
    cash_required: float
    existing_shares_required: int

    def expiration_pnl(self, settlement_spot: float) -> float:
        if not finite_number(settlement_spot) or settlement_spot < 0:
            raise ValueError("A finite nonnegative settlement price is required")
        pnl = self.option_credit + self.stock_shares * (settlement_spot - self.spot)
        for contracts, leg in zip(self.signed_contracts, self.legs):
            intrinsic = (settlement_spot - leg.strike if leg.right == "C"
                         else leg.strike - settlement_spot)
            quantity = contracts * leg.multiplier
            pnl += quantity * max(0.0, intrinsic)
        return pnl


def measure_single_carry(variant: str, *, legs: Sequence[OptionQuote], symbol: str,
                         spot: float, as_of: datetime, available_cash: float,
                         covered_shares: int, package_count: int = 1) -> CarryMeasurement | None:
    """Screen a named one-lot package at bid-to-sell and ask-to-buy prices.

    Leg order is explicit so a caller cannot accidentally reverse the spread.
    Available cash and shares must be unencumbered for this hypothetical package.
    """
    if (not isinstance(variant, str) or variant not in SINGLE_VARIANTS
            or not validate_option_quotes(legs, symbol=symbol, as_of=as_of)
            or not finite_number(spot) or spot <= 0 or not finite_number(available_cash)
            or type(package_count) is not int or package_count <= 0
            or available_cash < 0 or type(covered_shares) is not int or covered_shares < 0):
        return None
    single = variant in ("CASH_SECURED_PUT", "COVERED_CALL", "BUY_WRITE")
    leg_count = 1 if single else 3 if variant == "PUT_SPREAD_COLLAR" else 2
    if len(legs) != leg_count:
        return None
    short = legs[0]
    long = None if single else legs[1]
    units = short.multiplier
    if variant == "COVERED_COMBO":
        signs = (-1, -1)
    elif variant == "PUT_SPREAD_COLLAR":
        signs = (-1, 1, -1)
    else:
        signs = (-1,) if single else (-1, 1)
    credit = sum(leg.bid if sign < 0 else -leg.ask for sign, leg in zip(signs, legs))
    if credit < 0 or (credit == 0 and variant != "PUT_SPREAD_COLLAR"):
        return None
    if any(leg.bid >= (spot if leg.right == "C" else leg.strike) for leg in legs):
        return None
    stock_shares = existing_shares = 0
    cash = 0.0
    if variant == "CASH_SECURED_PUT":
        if short.right != "P" or short.strike > spot:
            return None
        loss = short.strike - credit
        gain = credit
        cash = short.strike * units
    elif variant == "COVERED_COMBO":
        sold_put = legs[1]
        if (short.right != "C" or sold_put.right != "P"
                or not sold_put.strike <= spot < short.strike):
            return None
        stock_shares = existing_shares = units
        cash = sold_put.strike * units
        loss = spot + sold_put.strike - credit
        gain = short.strike - spot + credit
    elif variant in ("BUY_WRITE", "COVERED_CALL", "CREDIT_COLLAR", "PUT_SPREAD_COLLAR"):
        if short.right != "C" or short.strike < spot:
            return None
        protection = 0.0
        if long is not None:
            if long.right != "P" or long.strike >= spot:
                return None
            protection = long.strike
            if variant == "PUT_SPREAD_COLLAR":
                sold_put = legs[2]
                if sold_put.right != "P" or sold_put.strike >= long.strike:
                    return None
                # Below the lower strike the hedge covers only its width.
                protection -= sold_put.strike
        stock_shares = units
        if variant == "BUY_WRITE":
            cash = spot * units
        else:
            existing_shares = units
        loss = spot - protection - credit
        gain = short.strike - spot + credit
    else:
        if variant == "PUT_CREDIT_SPREAD":
            if short.right != "P" or long.right != "P" or not long.strike < short.strike <= spot:
                return None
        elif short.right != "C" or long.right != "C" or not spot <= short.strike < long.strike:
            return None
        loss = abs(short.strike - long.strike) - credit
        gain = credit
        cash = loss * units
    cash *= package_count
    existing_shares *= package_count
    if loss <= 0 or available_cash < cash or covered_shares < existing_shares:
        return None
    try:
        if not all(finite_number(value * units * package_count) for value in (credit, loss, gain)):
            return None
    except OverflowError:
        return None
    return CarryMeasurement(variant, tuple(legs), tuple(s * package_count for s in signs),
                           spot, stock_shares * package_count, credit * units * package_count,
                           loss * units * package_count, gain * units * package_count,
                           cash, existing_shares)
