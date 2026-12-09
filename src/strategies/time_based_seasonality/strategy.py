"""Time-based seasonality and offline turn-of-month observations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import List

from src.config.runtime_config import RunMode
from src.ibkr.market_data_client import HistoricalDataResult
from src.models.data_models import PatternResult, TradeIntent
from src.scanner.result_models import CandidateMetrics
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.intraday_replay import (
    aware_time, bound_adjusted_replay_daily_history, covered_replay_close_sessions,
)
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbols


@dataclass(frozen=True)
class TurnOfMonthReplayCandidate:
    candidate: CandidateMetrics
    history: HistoricalDataResult

    @property
    def symbol(self) -> str:
        symbol = getattr(self.candidate, "symbol", None)
        return symbol if isinstance(symbol, str) and symbol.strip() else ""


@dataclass(frozen=True)
class TurnOfMonthObservation:
    symbol: str
    con_id: int
    observed_at: datetime
    preceding_close: datetime
    holding_sessions: tuple[str, ...]
    final_close: datetime
    adjusted_return: float


def measure_turn_of_month(replay: TurnOfMonthReplayCandidate, *, assessed_at: datetime) -> TurnOfMonthObservation | None:
    """Measure the completed research window from the last through the third session."""
    assessed = aware_time(assessed_at)
    row, history = replay.candidate, replay.history
    if (assessed is None or not isinstance(row, CandidateMetrics) or not replay.symbol
            or type(row.con_id) is not int or row.con_id <= 0):
        return None
    receipt = bound_adjusted_replay_daily_history(history, row=row, assessed_at=assessed)
    if receipt is None or len(history) != 5:
        return None
    dispatched, completed = receipt
    closes = tuple(bar.timestamp for bar in history)
    if dispatched < closes[-1]:
        return None

    sessions = covered_replay_close_sessions(closes)
    if not sessions:
        return None
    dates = tuple(session.target_session for session in sessions)
    start_month, next_month = dates[0][:7], dates[1][:7]
    if (start_month == next_month or any(day[:7] != next_month for day in dates[1:])
            or sessions[0].previous_session[:7] != start_month):
        return None
    adjusted_return = history[-1].close / history[0].close - 1
    if not isfinite(adjusted_return):
        return None
    return TurnOfMonthObservation(row.symbol, row.con_id, completed, closes[0], dates, closes[-1], adjusted_return)


class TimeBasedSeasonalityStrategy(BaseStrategy):
    name = "TimeBasedSeasonalityStrategy"
    trader_type = "QUANT"

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _bucket(timestamp_utc: str) -> int | None:
        if not isinstance(timestamp_utc, str):
            return None
        try:
            dt = datetime.fromisoformat(timestamp_utc.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return None
            dt = dt.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            return None
        minute_of_day = dt.hour * 60 + dt.minute
        return (minute_of_day // 30) % 8

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        research = [entry for entry in watchlist if isinstance(entry, TurnOfMonthReplayCandidate)]
        if research:
            assessed = aware_time(timestamp_utc)
            if assessed is not None:
                for replay in research:
                    result = measure_turn_of_month(replay, assessed_at=assessed)
                    if result is not None:
                        print(f"[SEASONALITY][SIM_OBSERVATION] symbol={result.symbol} con_id={result.con_id} "
                              f"sessions={','.join(result.holding_sessions)} adjusted_return={result.adjusted_return:.8f}")
            return []
        symbols = synthetic_watchlist_symbols(watchlist)
        if not symbols:
            return []

        bucket = self._bucket(timestamp_utc)
        if bucket not in {2, 3}:
            return []
        symbol = symbols[0]
        return [
            TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name=self.name,
                confidence=0.56,
                rationale=(
                    "reason_code=SEASONALITY_BUCKET_LONG; synthetic bucket "
                    f"{bucket}; mode={mode.value}"
                ),
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]
