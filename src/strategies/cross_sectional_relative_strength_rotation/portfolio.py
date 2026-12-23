"""One scheduled, long-only USD rotation rebalance on synchronized synthetic quotes.

The caller supplies ranks from a completed observation and explicitly chooses
whether sale proceeds are available for this rebalance. Prices and cash are USD.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import floor, isfinite


@dataclass(frozen=True)
class RotationQuote:
    con_id: int
    at: datetime
    bid: float
    ask: float
    bid_size: int
    ask_size: int


@dataclass(frozen=True)
class RotationBook:
    cash: float
    holdings: tuple[tuple[int, int], ...] = ()
    last_ranked_at: datetime | None = None
    unsettled: tuple[tuple[datetime | None, float], ...] = ()  # included in cash
    last_as_of: datetime | None = None


@dataclass(frozen=True)
class RotationFill:
    con_id: int
    shares: int
    price: float
    fee: float


@dataclass(frozen=True)
class RotationResult:
    book: RotationBook
    selected: tuple[int, ...]
    fills: tuple[RotationFill, ...]
    gross_traded: float
    estimated_spread_cost: float
    fees: float
    unfilled: tuple[tuple[int, int], ...]


def _cash(value):
    return type(value) in (float, int) and isfinite(value) and value >= 0


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _positive_id(value):
    return type(value) is int and value > 0


def valid_rotation_universe(contract_ids):
    return type(contract_ids) is frozenset and all(map(_positive_id, contract_ids))


def rebalance_rotation(book, ranked, quotes, *, ranked_at, as_of, target_count, exit_rank,
                       maximum_weight=1.0, gross_turnover_cap=2.0, fee_per_share=0.0,
                       reinvest_sales=False, valid_until=None, target_weights=None, sale_settles_at=None):
    """Retain held top-buffer names, then fill open slots with highest-ranked names.

    An empty eligible ranking liquidates all holdings subject to liquidity and
    turnover. Gross turnover counts both purchases and sales / pre-trade NAV.
    Supply a fresh rank decision to retry an incomplete rebalance.
    """
    if (not isinstance(book, RotationBook) or not _cash(book.cash)
            or not _aware(ranked_at) or not _aware(as_of) or ranked_at >= as_of
            or (book.last_ranked_at is not None and
                (not _aware(book.last_ranked_at) or ranked_at <= book.last_ranked_at
                 or not _aware(book.last_as_of) or book.last_as_of <= book.last_ranked_at))
            or (book.last_as_of is not None and
                (not _aware(book.last_as_of) or ranked_at < book.last_as_of))
            or (valid_until is not None and (not _aware(valid_until) or as_of >= valid_until))
            or not _positive_id(target_count) or not _positive_id(exit_rank) or exit_rank < target_count
            or not _cash(maximum_weight) or not 0 < maximum_weight <= 1
            or not _cash(gross_turnover_cap) or not 0 <= gross_turnover_cap <= 2
            or (sale_settles_at is not None and (not _aware(sale_settles_at) or sale_settles_at <= as_of))
            or not _cash(fee_per_share) or type(reinvest_sales) is not bool):
        raise ValueError("invalid portfolio, decision time or rebalance controls")
    ranked = tuple(ranked)
    if any(not _positive_id(cid) for cid in ranked) or len(set(ranked)) != len(ranked):
        raise ValueError("invalid ranked universe")
    pending = []
    for due, value in book.unsettled:
        if (due is not None and not _aware(due)) or not _cash(value):
            raise ValueError("invalid unsettled cash")
        if due is None or as_of < due:
            pending.append((due, value))
    locked = sum(value for _, value in pending)
    if locked > book.cash + 1e-8:
        raise ValueError("unsettled proceeds exceed total cash")
    holdings = dict(book.holdings)
    if (len(holdings) != len(book.holdings) or any(not _positive_id(cid) or
            not _positive_id(qty) for cid, qty in holdings.items())):
        raise ValueError("invalid holdings")
    selected = [cid for cid in ranked[:exit_rank] if cid in holdings][:target_count]
    for cid in ranked:
        if len(selected) == target_count:
            break
        if cid not in selected:
            selected.append(cid)
    if target_weights is not None:
        if (not isinstance(target_weights, dict) or len(target_weights) > target_count
                or any(not _positive_id(cid) or cid not in ranked or not _cash(w) or not 0 < w <= maximum_weight
                       for cid, w in target_weights.items()) or sum(target_weights.values()) > 1 + 1e-12):
            raise ValueError("invalid explicit portfolio weights")
        selected = [cid for cid in ranked if cid in target_weights]
    needed = set(holdings).union(selected)
    market = {}
    for q in quotes:
        if not isinstance(q, RotationQuote) or not _positive_id(q.con_id) or q.con_id in market:
            raise ValueError("invalid or duplicate quote")
        if (not _aware(q.at) or not ranked_at < q.at <= as_of or as_of-q.at > timedelta(seconds=5)
                or not _cash(q.bid) or not _cash(q.ask) or not 0 < q.bid <= q.ask
                or any(type(n) is not int or n < 0 for n in (q.bid_size, q.ask_size))):
            raise ValueError("invalid or stale quote")
        market[q.con_id] = q
    if not needed.issubset(market):
        raise ValueError("missing held or selected contract quote")
    mids = {cid: (market[cid].ask + market[cid].bid)/2 for cid in needed}
    equity = book.cash + sum(qty * mids[cid] for cid, qty in holdings.items())
    weights = target_weights if target_weights is not None else {
        cid: min(1 / target_count, maximum_weight) for cid in selected}
    targets = {cid: floor(equity * weights[cid] / (market[cid].ask + fee_per_share)) for cid in selected}
    cash = book.cash
    buying_cash = max(0.0, cash - locked)
    new_unsettled = 0.0
    gross = costs = fees = 0.0
    fills = []
    # Exits take precedence, followed by reductions and purchases in rank order.
    order = sorted(needed - set(selected)) + [cid for cid in selected
             if holdings.get(cid, 0) > targets[cid]] + [cid for cid in selected
             if holdings.get(cid, 0) <= targets[cid]]
    for cid in order:
        q = market[cid]
        delta = targets.get(cid, 0) - holdings.get(cid, 0)
        if not delta:
            continue
        buying = delta > 0
        price = q.ask if buying else q.bid
        available = max(0.0, gross_turnover_cap * equity - gross)
        qty = min(abs(delta), q.ask_size if buying else q.bid_size, floor(available / price))
        if buying:
            qty = min(qty, floor(buying_cash / (price + fee_per_share)))
        if not qty or (not buying and fee_per_share >= price):
            continue
        signed = qty if buying else -qty
        fee = qty * fee_per_share
        change = -signed * price - fee
        cash += change
        if buying or reinvest_sales:
            buying_cash += change
        else:
            new_unsettled += change
        gross += qty * price
        costs += qty * abs(price - mids[cid])
        fees += fee
        holdings[cid] = holdings.get(cid, 0) + signed
        fills.append(RotationFill(cid, signed, price, fee))
    remaining = tuple((cid, targets.get(cid, 0) - holdings.get(cid, 0)) for cid in sorted(needed)
                      if targets.get(cid, 0) != holdings.get(cid, 0))
    positions = tuple(sorted((cid, qty) for cid, qty in holdings.items() if qty))
    if new_unsettled:
        pending.append((sale_settles_at, new_unsettled))
    return RotationResult(RotationBook(cash, positions, ranked_at, tuple(pending), as_of), tuple(selected), tuple(fills),
                          gross, costs, fees, remaining)
