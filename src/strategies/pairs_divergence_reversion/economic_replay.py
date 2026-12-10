"""Non-routing USD parity replay using exactly the quote prices tested for entry."""
from dataclasses import dataclass
from math import isclose, isfinite

from .economic import EconomicSignal, EconomicTerms, Quote, economic_divergence
from .paired_replay import LegQuote, OpenPair, open_pair


@dataclass(frozen=True)
class EconomicEntry:
    signal: EconomicSignal
    position: OpenPair


def open_usd_parity(left, right, terms, *, left_currency, right_currency, left_shares,
                    as_of, costs_bps, minimum_net_bps, locate, fee_per_share, etf_references=()):
    """Terms and ETF valuations must use string IB contract IDs. Refuse an inexact whole-share hedge."""
    if (left_currency != "USD" or right_currency != "USD"
            or not isinstance(left, LegQuote) or not isinstance(right, LegQuote)
            or not isinstance(terms, EconomicTerms) or type(left_shares) is not int or left_shares <= 0):
        return None

    def as_quote(leg):
        return Quote(str(leg.con_id), "USD", leg.bid, leg.ask, leg.stamp)

    signal = economic_divergence(as_quote(left), as_quote(right), terms, as_of=as_of,
                                 costs_bps=costs_bps, minimum_net_bps=minimum_net_bps,
                                 etf_references=etf_references)
    if signal is None:
        return None
    target = left_shares * signal.right_units_per_left
    if not isfinite(target) or not isclose(target, round(target), rel_tol=0, abs_tol=1e-8):
        return None
    direction = 1 if signal.left_side == "LONG" else -1
    position = open_pair(left, right, left_shares=direction * left_shares,
                         right_shares=-direction * round(target), as_of=as_of, locate=locate,
                         fee_per_share=fee_per_share)
    return EconomicEntry(signal, position) if position is not None else None
