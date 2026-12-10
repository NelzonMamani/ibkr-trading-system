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


def measure_pair_spread_reentry(
        candidate: PairedAdjustedCloseCandidate, *, assessed_at: datetime,
) -> PairSpreadReentryObservation | None:
    """Fit the hedge and normalization on the formation prefix only.

    The last two closes are held out for the excursion and its re-entry.
    A result describes a historical setup and supplies no execution authority.
    """
    assessed = aware_time(assessed_at)
    if assessed is None:
        return None
    window = covered_regular_session_window(assessed)
    if window is None or not all(isinstance(leg, PairResearchLeg) for leg in (candidate.left, candidate.right)):
        return None
    left, right = candidate.left.candidate, candidate.right.candidate
    if (not _qualified_leg(left) or not _qualified_leg(right)
            or left.con_id == right.con_id or left.symbol.strip().upper() == right.symbol.strip().upper()):
        return None

    legs = (candidate.left, candidate.right)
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
    if len(candidate.left.formation) < 3 or len(candidate.left.outcomes) != 2:
        return None
    formation_times = tuple(bar.timestamp for bar in candidate.left.formation)
    outcome_times = tuple(bar.timestamp for bar in candidate.left.outcomes)
    if (formation_times != tuple(bar.timestamp for bar in candidate.right.formation)
            or outcome_times != tuple(bar.timestamp for bar in candidate.right.outcomes)
            or outcome_times[-1] != window.previous_close):
        return None
    sessions = covered_replay_close_sessions(formation_times + outcome_times)
    if not sessions:
        return None
    formation_observed_at = max(receipt[1] for receipt in formation_receipts)
    if (min(receipt[0] for receipt in formation_receipts) < formation_times[-1]
            or formation_observed_at > sessions[-2].current_open
            or min(receipt[0] for receipt in outcome_receipts) < outcome_times[-1]):
        return None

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
        max(receipt[1] for receipt in outcome_receipts), hedge_ratio, previous, latest,
    )
