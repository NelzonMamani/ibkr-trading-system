"""One-lot, same-expiry premium structures measured from executable SIM quotes."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Sequence

from .option_quotes import OptionQuote, validate_option_quotes


MULTI_OPTION_FAMILIES = frozenset({"SHORT_STRADDLE", "SHORT_STRANGLE", "IRON_BUTTERFLY", "IRON_CONDOR"})


def _number(value):
    return type(value) in (float, int) and isfinite(value)


@dataclass(frozen=True)
class MultiOptionAssessment:
    family: str
    legs: tuple[tuple[int, OptionQuote], ...]  # signed contract count and opening quote
    net_credit: float  # dollars after modeled opening fees, one package
    max_gain: float
    max_loss: float | None  # None means unbounded call-side loss
    break_evens: tuple[float, ...]
    opened_at: datetime

    def expiry_pnl(self, underlying: float) -> float:
        """Cash-equivalent expiry payoff, excluding exercise and assignment charges."""
        if not _number(underlying) or underlying < 0:
            raise ValueError("An underlying settlement price must be finite and nonnegative.")
        pnl = self.net_credit
        for size, leg in self.legs:
            intrinsic = underlying - leg.strike if leg.right == "C" else leg.strike - underlying
            pnl += size * leg.multiplier * max(intrinsic, 0)
        return pnl

    def liquidation_pnl(self, quotes: Sequence[OptionQuote], *, as_of: datetime,
                        fees_per_contract: float = 0.0) -> float | None:
        """Conservative package liquidation using the closing side of each spread."""
        symbol = self.legs[0][1].symbol
        if not _number(fees_per_contract) or fees_per_contract < 0:
            return None
        if not validate_option_quotes(quotes, symbol=symbol, as_of=as_of):
            return None
        if as_of <= self.opened_at or len(quotes) != len(self.legs):
            return None
        updates = {leg.contract_id: leg for leg in quotes}
        pnl = self.net_credit
        for size, opened in self.legs:
            leg = updates.get(opened.contract_id)
            if (leg is None or leg.observed_at <= self.opened_at or
                    (leg.expiry, leg.right, leg.strike, leg.multiplier) !=
                    (opened.expiry, opened.right, opened.strike, opened.multiplier)):
                return None
            pnl += size * leg.multiplier * (leg.bid if size > 0 else leg.ask)
        return pnl - fees_per_contract * len(self.legs)


def measure_multi_option(family: str, quotes: Sequence[OptionQuote], *, symbol: str,
                         spot: float, as_of: datetime,
                         fees_per_contract: float = 0.0) -> MultiOptionAssessment | None:
    """Measure a preselected option package. ATM center tolerance is 1% of spot."""
    if not isinstance(family, str) or family not in MULTI_OPTION_FAMILIES or not _number(spot) or spot <= 0:
        return None
    if not _number(fees_per_contract) or fees_per_contract < 0:
        return None
    protected = family in {"IRON_BUTTERFLY", "IRON_CONDOR"}
    count = 2 if protected else 1
    if not validate_option_quotes(quotes, symbol=symbol, as_of=as_of) or len(quotes) != 2 * count:
        return None
    # An executable bid above the underlying (call) or strike (put) is an
    # impossible short-leg credit for this standard nonnegative stock model.
    if any(leg.bid >= (spot if leg.right == "C" else leg.strike) for leg in quotes):
        return None
    puts = sorted((q for q in quotes if q.right == "P"), key=lambda q: q.strike)
    calls = sorted((q for q in quotes if q.right == "C"), key=lambda q: q.strike)
    if len(puts) != count or len(calls) != count:
        return None
    put, call = puts[-1], calls[0]
    if family in {"SHORT_STRADDLE", "IRON_BUTTERFLY"}:
        if put.strike != call.strike or abs(put.strike - spot) > 0.01 * spot:
            return None
    elif not put.strike < spot < call.strike:
        return None

    legs = [(-1, put), (-1, call)]
    wings = []
    if protected:
        wings = [put.strike - puts[0].strike, calls[-1].strike - call.strike]
        if min(wings) <= 0:
            return None
        legs.extend([(1, puts[0]), (1, calls[-1])])
    premium = sum(-size * (leg.bid if size < 0 else leg.ask) for size, leg in legs)
    per_share = premium - fees_per_contract * len(legs) / put.multiplier
    if per_share <= 0 or (wings and per_share >= min(wings)):
        return None
    credit = per_share * put.multiplier
    risk = (max(wings) - per_share) * put.multiplier if protected else None
    breakevens = tuple(x for x in (put.strike - per_share, call.strike + per_share) if x >= 0)
    return MultiOptionAssessment(family, tuple(legs), credit, credit, risk, breakevens, as_of)
