"""Chronological synthetic classic-score rotation over supplied rebalance snapshots."""
from dataclasses import dataclass
from datetime import datetime

from .classic_scores import classic_scores
from .portfolio import (
    RotationBook, RotationQuote, RotationResult, rebalance_rotation, valid_rotation_universe,
)


@dataclass(frozen=True)
class RotationSnapshot:
    # Each close vector follows the common sequence of observed session closes.
    sessions: tuple[datetime, ...]
    prices: dict[int, tuple[float, ...]]
    universe: frozenset[int]
    membership_known_at: datetime
    history_known_at: datetime
    ranked_at: datetime
    fill_at: datetime
    quotes: tuple[RotationQuote, ...]
    sale_settles_at: datetime | None = None
    risk_free_returns: tuple[float, ...] | None = None


@dataclass(frozen=True)
class RotationStep:
    ranked_at: datetime
    ranking: tuple[int, ...]
    rebalance: RotationResult
    liquidation_value_before_exit_fees: float


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def replay_snapshots(snapshots, *, starting_cash, method, target_count, exit_rank,
                     maximum_weight=1.0, gross_turnover_cap=2.0, fee_per_share=0.0,
                     reinvest_sales=False):
    """Model the supplied schedule. An unqualified snapshot cannot force a liquidation."""
    book = RotationBook(starting_cash)
    previous_fill = None
    steps = []
    for frame in snapshots:
        if not isinstance(frame, RotationSnapshot):
            raise ValueError("invalid rotation snapshot")
        clocks = (frame.membership_known_at, frame.history_known_at, frame.ranked_at, frame.fill_at)
        if (not all(map(_aware, clocks)) or not frame.sessions or not all(map(_aware, frame.sessions))
                or any(a >= b for a, b in zip(frame.sessions, frame.sessions[1:]))
                or not frame.sessions[-1] <= frame.history_known_at <= frame.ranked_at < frame.fill_at
                or frame.membership_known_at > frame.ranked_at
                or previous_fill is not None and frame.ranked_at <= previous_fill):
            raise ValueError("noncausal or overlapping rebalance snapshots")
        if (not valid_rotation_universe(frame.universe)
                or not isinstance(frame.prices, dict) or set(frame.prices) != frame.universe
                or any(len(values) != len(frame.sessions) for values in frame.prices.values())):
            raise ValueError("incomplete or misaligned historical panel")
        scores = classic_scores(method, frame.prices, risk_free_returns=frame.risk_free_returns)
        if scores is None:
            raise ValueError("unqualified cross-sectional scores")
        ranked = tuple(sorted(scores, key=lambda cid: (-scores[cid], cid)))
        result = rebalance_rotation(book, ranked, frame.quotes, ranked_at=frame.ranked_at,
                                    as_of=frame.fill_at, target_count=target_count, exit_rank=exit_rank,
                                    maximum_weight=maximum_weight, gross_turnover_cap=gross_turnover_cap,
                                    fee_per_share=fee_per_share, reinvest_sales=reinvest_sales,
                                    sale_settles_at=frame.sale_settles_at)
        book = result.book
        bids = {q.con_id: q.bid for q in frame.quotes}
        value = book.cash + sum(qty * bids[cid] for cid, qty in book.holdings)
        steps.append(RotationStep(frame.ranked_at, ranked, result, value))
        previous_fill = frame.fill_at
    return tuple(steps)
