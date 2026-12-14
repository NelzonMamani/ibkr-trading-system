"""Conservative, entry-notional USD exposure reservations for offline P15 research.

Supply all pending/open reservations under the same transaction that persists a
successful admission. Both sides consume collateral; short sale proceeds cannot
fund another trade. Portfolio limits are absolute USD amounts at entry.
"""
from dataclasses import dataclass
from fractions import Fraction
from math import floor, isfinite

from .paired_replay import LegQuote, ShortLocate, open_from_setup
from .setup_replay import PairSetup


@dataclass(frozen=True)
class PairBudget:
    cash_limit: float
    gross_limit: float
    pair_limit: float
    symbol_limit: float
    max_pairs: int
    allow_short: bool = False


@dataclass(frozen=True)
class PairReservation:
    left_id: int
    right_id: int
    left_shares: int
    right_shares: int
    left_notional: float
    right_notional: float
    collateral: float


@dataclass(frozen=True)
class PairAdmission:
    reason: str
    reservation: PairReservation | None = None


def _positive(value):
    return type(value) in (float, int) and isfinite(value) and value > 0


def _valid_reservation(item):
    return (isinstance(item, PairReservation)
            and all(type(n) is int and n > 0 for n in (item.left_id, item.right_id))
            and item.left_id != item.right_id
            and all(type(n) is int for n in (item.left_shares, item.right_shares))
            and item.left_shares * item.right_shares < 0
            and all(_positive(n) for n in (item.left_notional, item.right_notional, item.collateral))
            and item.collateral >= item.left_notional + item.right_notional)


def plan_pair(setup, left, right, *, as_of, locate, fee_per_share, budget, reservations,
              right_units_per_left=None):
    """Size whole hedge blocks at executable quotes, within budget, depth and locate.

    Hedge ratio is supplied as right shares per left share. A ratio is expressed
    in blocks of at most 100 left shares, accepted within 0.5% relative error.
    Both notionals and entry/exit fee allowances stay reserved until released.
    """
    if (not isinstance(budget, PairBudget) or not all(_positive(n) for n in
            (budget.cash_limit, budget.gross_limit, budget.pair_limit, budget.symbol_limit))
            or type(budget.max_pairs) is not int or budget.max_pairs < 1
            or type(budget.allow_short) is not bool):
        return PairAdmission("INVALID_BUDGET")
    if not budget.allow_short:
        return PairAdmission("SHORT_DISABLED")
    if not isinstance(reservations, (list, tuple)) or not all(map(_valid_reservation, reservations)):
        return PairAdmission("INVALID_RESERVATIONS")
    if len(reservations) >= budget.max_pairs:
        return PairAdmission("PAIR_COUNT_LIMIT")
    if (not isinstance(setup, PairSetup) or not isinstance(left, LegQuote)
            or not isinstance(right, LegQuote) or not isinstance(locate, ShortLocate)):
        return PairAdmission("INVALID_INPUT")
    if right_units_per_left is None:
        hedge = setup.formation_hedge
        if not isinstance(hedge, tuple) or len(hedge) != 2 or not _positive(hedge[1]):
            return PairAdmission("NO_MODEL_HEDGE")
        basis, coefficient = hedge
        if basis == "SHARES":
            right_units_per_left = coefficient
        elif basis == "DOLLARS":
            if not all(_positive(v) for v in (left.bid, left.ask, right.bid, right.ask)):
                return PairAdmission("INVALID_INPUT")
            left_mid = left.bid / 2 + left.ask / 2
            right_mid = right.bid / 2 + right.ask / 2
            right_units_per_left = coefficient * left_mid / right_mid
        else:
            return PairAdmission("NO_MODEL_HEDGE")
    if not _positive(right_units_per_left):
        return PairAdmission("INVALID_INPUT")
    ratio = Fraction(str(right_units_per_left)).limit_denominator(100)
    if ratio <= 0 or abs(float(ratio)/right_units_per_left - 1) > .005:
        return PairAdmission("HEDGE_NOT_REPRESENTABLE")
    left_lot, right_lot = ratio.denominator, ratio.numerator
    pilot = open_from_setup(setup, left, right, left_lots=left_lot, right_lots=right_lot,
                            as_of=as_of, locate=locate, fee_per_share=fee_per_share)
    if pilot is None:
        return PairAdmission("QUOTE_LOCATE_OR_SETUP_INVALID")
    a, b = pilot.left, pilot.right
    leg_a, leg_b = left_lot * a.price, right_lot * b.price
    gross = leg_a + leg_b
    collateral = gross + 2 * pilot.entry_fees
    if not _positive(collateral):
        return PairAdmission("INVALID_INPUT")
    used_cash = used_gross = 0.0
    used_symbol = {a.con_id: 0.0, b.con_id: 0.0}
    used_depth = {a.con_id: 0, b.con_id: 0}
    proposed_side = {a.con_id: a.shares, b.con_id: b.shares}
    used_locate = 0
    for item in reservations:
        if {item.left_id, item.right_id} == {a.con_id, b.con_id}:
            return PairAdmission("DUPLICATE_PAIR")
        used_cash += item.collateral
        used_gross += item.left_notional + item.right_notional
        for cid, qty, value in ((item.left_id, item.left_shares, item.left_notional),
                                (item.right_id, item.right_shares, item.right_notional)):
            if cid in used_symbol:
                used_symbol[cid] += value
                if proposed_side[cid] * qty > 0:
                    used_depth[cid] += abs(qty)
            if cid == locate.con_id and qty < 0:
                used_locate -= qty
    short_lot = left_lot if a.shares < 0 else right_lot
    capacities = ((budget.cash_limit - used_cash) / collateral,
                  (budget.gross_limit - used_gross) / gross, budget.pair_limit / gross,
                  (budget.symbol_limit - used_symbol[a.con_id]) / leg_a,
                  (budget.symbol_limit - used_symbol[b.con_id]) / leg_b,
                  ((left.ask_size if a.shares > 0 else left.bid_size) - used_depth[a.con_id]) // left_lot,
                  ((right.ask_size if b.shares > 0 else right.bid_size) - used_depth[b.con_id]) // right_lot,
                  (locate.shares - used_locate) // short_lot)
    blocks = floor(min(capacities))
    if blocks < 1:
        return PairAdmission("CAPACITY_EXHAUSTED")
    left_value, right_value = leg_a * blocks, leg_b * blocks
    reserve = left_value + right_value + 2 * pilot.entry_fees * blocks
    return PairAdmission("APPROVED", PairReservation(a.con_id, b.con_id, a.shares * blocks,
                         b.shares * blocks, left_value, right_value, reserve))
