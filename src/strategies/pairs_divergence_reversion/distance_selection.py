"""Formation-only ranking on an explicitly supplied, synchronous SIM universe."""
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations

from src.ibkr.market_data_client import HistoricalDataResult
from src.scanner.result_models import CandidateMetrics
from src.strategies.common.intraday_replay import (
    aware_time, bound_adjusted_replay_daily_history, covered_replay_close_sessions,
)
from .classic_pairs import formation_distance
from .research import _qualified_leg


@dataclass(frozen=True)
class FormationLeg:
    candidate: CandidateMetrics
    formation: HistoricalDataResult


@dataclass(frozen=True)
class RankedDistancePair:
    left_con_id: int
    right_con_id: int
    left_symbol: str
    right_symbol: str
    squared_distance: float
    formation_end: datetime
    selected_at: datetime


def rank_distance_universe(legs, *, as_of, minimum_sessions=20):
    """Rank all unique pairs using only information available by the stated cutoff.

    Reject the entire snapshot if any leg conflicts or lacks the common sample.
    This is an offline calculation over a caller-supplied point-in-time universe.
    """
    now = aware_time(as_of)
    if now is None or type(minimum_sessions) is not int or minimum_sessions < 2:
        return ()
    ids, symbols = set(), set()
    closes = None
    prepared = []
    for leg in legs:
        if not isinstance(leg, FormationLeg) or not _qualified_leg(leg.candidate):
            return ()
        row, history = leg.candidate, leg.formation
        symbol = row.symbol.strip().upper()
        if row.con_id in ids or symbol in symbols:
            return ()
        ids.add(row.con_id)
        symbols.add(symbol)
        receipt = bound_adjusted_replay_daily_history(history, row=row, assessed_at=now)
        if receipt is None or len(history) < minimum_sessions:
            return ()
        timestamps = tuple(bar.timestamp for bar in history)
        if receipt[0] < timestamps[-1]:
            return ()
        if closes is None:
            if not covered_replay_close_sessions(timestamps):
                return ()
            closes = timestamps
        elif timestamps != closes:
            return ()
        prepared.append((row.con_id, symbol, tuple(bar.close for bar in history)))
    ranking = []
    for left, right in combinations(sorted(prepared), 2):
        score = formation_distance(tuple(zip(left[2], right[2])))
        if score is None:
            return ()
        ranking.append(RankedDistancePair(left[0], right[0], left[1], right[1], score, closes[-1], now))
    return tuple(sorted(ranking, key=lambda pair: (pair.squared_distance, pair.left_con_id, pair.right_con_id)))
