"""SIM research for a completed negative spread excursion and re-entry."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from statistics import StatisticsError, fmean, linear_regression, pstdev

from src.ibkr.market_data_client import HistoricalDataResult
from src.scanner.result_models import CandidateMetrics
from src.strategies.common.intraday_replay import (
    aware_time,
    bound_adjusted_replay_daily_history,
    covered_regular_session_window,
    covered_replay_close_sessions,
    positive_number,
)


NEGATIVE_SPREAD_EXTREME = -2.0


@dataclass(frozen=True)
class PairResearchLeg:
    candidate: CandidateMetrics
    formation: HistoricalDataResult
    outcomes: HistoricalDataResult


@dataclass(frozen=True)
class PairedAdjustedCloseCandidate:
    """Two owned legs with independently retained formation and outcome data."""

    left: PairResearchLeg
    right: PairResearchLeg


@dataclass(frozen=True)
class PairSpreadReentryObservation:
    left_con_id: int
    right_con_id: int
    formation_end: datetime
    formation_observed_at: datetime
    excursion_end: datetime
    reentry_end: datetime
    observed_at: datetime
    hedge_ratio: float
    excursion_zscore: float
    reentry_zscore: float


def _qualified_leg(row: CandidateMetrics) -> bool:
    return (
        isinstance(row, CandidateMetrics)
        and type(row.con_id) is int
        and row.con_id > 0
        and isinstance(row.symbol, str)
        and bool(row.symbol.strip())
        and row.data_quality_ok is True
        and not row.data_integrity_flags
        and not row.data_quality_flags
    )


def bound_close_panels(legs, assessed_at):
    """Align independent formation and later outcome receipts on reviewed closes."""
    assessed = aware_time(assessed_at)
    if assessed is None:
        return None
    window = covered_regular_session_window(assessed)
    if window is None or len(legs) < 2 or not all(isinstance(leg, PairResearchLeg) for leg in legs):
        return None
    rows = [leg.candidate for leg in legs]
    if (not all(_qualified_leg(row) for row in rows)
            or len({row.con_id for row in rows}) != len(rows)
            or len({row.symbol.strip().upper() for row in rows}) != len(rows)):
        return None
    try:
        formation_receipts = tuple(bound_adjusted_replay_daily_history(
            leg.formation, row=leg.candidate, assessed_at=assessed,
        ) for leg in legs)
        outcome_receipts = tuple(bound_adjusted_replay_daily_history(
            leg.outcomes, row=leg.candidate, assessed_at=assessed,
        ) for leg in legs)
    except OverflowError:
        return None
    if None in (*formation_receipts, *outcome_receipts):
        return None
    if any(leg.formation.request_id == leg.outcomes.request_id
           or leg.formation.contract_identity != leg.outcomes.contract_identity for leg in legs):
        return None
    formation_times = tuple(bar.timestamp for bar in legs[0].formation)
    outcome_times = tuple(bar.timestamp for bar in legs[0].outcomes)
    if not formation_times or not outcome_times or outcome_times[-1] != window.previous_close:
        return None
    for leg in legs[1:]:
        if (formation_times != tuple(bar.timestamp for bar in leg.formation)
                or outcome_times != tuple(bar.timestamp for bar in leg.outcomes)):
            return None
    sessions = covered_replay_close_sessions(formation_times + outcome_times)
    if not sessions:
        return None
    formation_observed_at = max(receipt[1] for receipt in formation_receipts)
    if (min(receipt[0] for receipt in formation_receipts) < formation_times[-1]
            or formation_observed_at > sessions[-len(outcome_times)].current_open
            or min(receipt[0] for receipt in outcome_receipts) < outcome_times[-1]):
        return None
    return formation_observed_at, max(receipt[1] for receipt in outcome_receipts)


def measure_pair_spread_reentry(
        candidate: PairedAdjustedCloseCandidate, *, assessed_at: datetime,
) -> PairSpreadReentryObservation | None:
    """Fit the hedge and normalization on the formation prefix only.

    The last two closes are held out for the excursion and its re-entry.
    A result describes a historical setup and supplies no execution authority.
    """
    if not isinstance(candidate, PairedAdjustedCloseCandidate):
        return None
    legs = candidate.left, candidate.right
    receipt = bound_close_panels(legs, assessed_at)
    if receipt is None or len(candidate.left.formation) < 3 or len(candidate.left.outcomes) != 2:
        return None
    left, right = candidate.left.candidate, candidate.right.candidate
    formation_times = tuple(bar.timestamp for bar in candidate.left.formation)
    outcome_times = tuple(bar.timestamp for bar in candidate.left.outcomes)
    formation_observed_at, outcome_observed_at = receipt
    left_prices = tuple(bar.close for bar in candidate.left.formation)
    right_prices = tuple(bar.close for bar in candidate.right.formation)
    try:
        hedge_ratio = linear_regression(right_prices, left_prices).slope
        if not positive_number(hedge_ratio):
            return None
        spread = [price - hedge_ratio * hedge for price, hedge in zip(left_prices, right_prices)]
        if not all(map(isfinite, spread)):
            return None
        center = fmean(spread)
        deviation = pstdev(spread)
        if not positive_number(deviation):
            return None
        previous, latest = (
            (left_bar.close - hedge_ratio * right_bar.close - center) / deviation
            for left_bar, right_bar in zip(candidate.left.outcomes, candidate.right.outcomes)
        )
    except (OverflowError, StatisticsError, ValueError):
        return None
    if (not isfinite(previous) or not isfinite(latest)
            or not previous <= NEGATIVE_SPREAD_EXTREME < latest < 0):
        return None
    return PairSpreadReentryObservation(
        left.con_id, right.con_id, formation_times[-1], formation_observed_at, *outcome_times,
        outcome_observed_at, hedge_ratio, previous, latest,
    )
