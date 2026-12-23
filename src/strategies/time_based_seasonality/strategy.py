"""Time-based seasonality observations from completed offline sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite
from typing import List

from .signal import SeasonalCandidate, seasonal_signal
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
class _SeasonalReplayCandidate:
    candidate: CandidateMetrics
    history: HistoricalDataResult

    @property
    def symbol(self) -> str:
        symbol = getattr(self.candidate, "symbol", None)
        return symbol if isinstance(symbol, str) and symbol.strip() else ""


class TurnOfMonthReplayCandidate(_SeasonalReplayCandidate):
    """Five closes around a reviewed month boundary."""


class FirstSessionOfMonthReplayCandidate(_SeasonalReplayCandidate):
    """Adjacent completed sessions around a reviewed month boundary."""


@dataclass(frozen=True)
class HolidayReopeningReplayCandidate(_SeasonalReplayCandidate):
    """Adjacent completed sessions spanning a selected exchange holiday."""

    holiday: date


@dataclass(frozen=True)
class TurnOfMonthObservation:
    symbol: str
    con_id: int
    observed_at: datetime
    preceding_close: datetime
    holding_sessions: tuple[str, ...]
    final_close: datetime
    adjusted_return: float


@dataclass(frozen=True)
class _SessionReturnObservation:
    symbol: str
    con_id: int
    session: str
    observed_at: datetime
    opened_at: datetime
    closed_at: datetime
    adjusted_return: float


class FirstSessionOfMonthObservation(_SessionReturnObservation):
    """Adjusted measurement for the month's first regular session."""


@dataclass(frozen=True)
class HolidayReopeningObservation(_SessionReturnObservation):
    holiday: date


def _completed_sessions(replay: _SeasonalReplayCandidate, *, assessed_at: datetime, bars: int):
    """Verify receipt timing and each close against the finite exchange calendar."""
    assessed = aware_time(assessed_at)
    row, history = replay.candidate, replay.history
    if (assessed is None or not isinstance(row, CandidateMetrics) or not replay.symbol
            or type(row.con_id) is not int or row.con_id <= 0):
        return None
    receipt = bound_adjusted_replay_daily_history(history, row=row, assessed_at=assessed)
    if receipt is None or len(history) != bars:
        return None
    dispatched, completed = receipt
    closes = tuple(bar.timestamp for bar in history)
    if dispatched < closes[-1]:
        return None

    sessions = covered_replay_close_sessions(closes)
    if not sessions:
        return None
    return completed, sessions


def measure_turn_of_month(replay: TurnOfMonthReplayCandidate, *, assessed_at: datetime) -> TurnOfMonthObservation | None:
    """Measure the completed research window from the last through the third session."""
    completed_sessions = _completed_sessions(replay, assessed_at=assessed_at, bars=5)
    if completed_sessions is None:
        return None
    completed, sessions = completed_sessions
    dates = tuple(session.target_session for session in sessions)
    start_month, next_month = dates[0][:7], dates[1][:7]
    if (start_month == next_month or any(day[:7] != next_month for day in dates[1:])
            or sessions[0].previous_session[:7] != start_month):
        return None
    baseline, last = replay.history[0], replay.history[-1]
    adjusted_return = last.close / baseline.close - 1
    if not isfinite(adjusted_return):
        return None
    return TurnOfMonthObservation(
        replay.symbol, replay.candidate.con_id, completed, baseline.timestamp, dates, last.timestamp, adjusted_return,
    )


def measure_first_session_of_month(
        replay: FirstSessionOfMonthReplayCandidate, *, assessed_at: datetime,
) -> FirstSessionOfMonthObservation | None:
    """Measure the official first regular session's adjusted open-to-close return."""
    completed_sessions = _completed_sessions(replay, assessed_at=assessed_at, bars=2)
    if completed_sessions is None:
        return None
    completed, (session,) = completed_sessions
    if session.previous_session[:7] == session.target_session[:7]:
        return None
    first = replay.history[-1]
    adjusted_return = first.close / first.open - 1
    if not isfinite(adjusted_return):
        return None
    return FirstSessionOfMonthObservation(
        replay.symbol, replay.candidate.con_id, session.target_session, completed,
        session.current_open, session.current_close, adjusted_return,
    )


def measure_holiday_reopening(
        replay: HolidayReopeningReplayCandidate, *, assessed_at: datetime,
) -> HolidayReopeningObservation | None:
    """Observe the reopening session's adjusted open-to-close move."""
    holiday = replay.holiday
    if type(holiday) is not date or holiday.weekday() >= 5:
        return None
    completed_sessions = _completed_sessions(replay, assessed_at=assessed_at, bars=2)
    if completed_sessions is None:
        return None
    completed, (session,) = completed_sessions
    if not any(day == holiday.isoformat() and status == "CLOSED" for day, status, *_ in session.covered_days):
        return None
    reopened = replay.history[-1]
    adjusted_return = reopened.close / reopened.open - 1
    if not isfinite(adjusted_return):
        return None
    return HolidayReopeningObservation(
        replay.symbol, replay.candidate.con_id, session.target_session, completed,
        session.current_open, session.current_close, adjusted_return, holiday,
    )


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
        seasonal = [entry for entry in watchlist if isinstance(entry, SeasonalCandidate)]
        if seasonal:
            now = aware_time(timestamp_utc)
            if now is None:
                return []
            ranked = []
            for entry in seasonal:
                try:
                    signal = seasonal_signal(entry, snapshots.get(entry.symbol), now)
                except (ValueError, TypeError, AttributeError, OverflowError):
                    signal = None
                if signal:
                    rank = signal.setup_metadata["adjusted_p"], signal.decision_id
                    ranked.append((rank, signal))
            emitted = getattr(self, "_seasonal_expiries", {})
            emitted = {cid: end for cid, end in emitted.items() if end > now}
            winners = {}
            conflicts = set()
            for rank, signal in sorted(ranked, key=lambda proposal: proposal[0]):
                con_id = signal.setup_metadata["con_id"]
                winning_rank, winner = winners.setdefault(con_id, (rank, signal))
                if rank == winning_rank and signal != winner:
                    conflicts.add(con_id)
            accepted = []
            for con_id, (_, signal) in winners.items():
                if con_id not in conflicts and con_id not in emitted:
                    accepted.append(signal)
                    emitted[con_id] = aware_time(signal.setup_metadata["window_end"])
            self._seasonal_expiries = emitted
            return accepted
        research = [entry for entry in watchlist if isinstance(entry, _SeasonalReplayCandidate)]
        if research:
            assessed = aware_time(timestamp_utc)
            if assessed is not None:
                for replay in research:
                    if isinstance(replay, FirstSessionOfMonthReplayCandidate):
                        first = measure_first_session_of_month(replay, assessed_at=assessed)
                        if first is not None:
                            print(f"[SEASONALITY][SIM_OBSERVATION] symbol={first.symbol} con_id={first.con_id} "
                                  f"setup=FIRST_SESSION_OF_MONTH session={first.session} "
                                  f"adjusted_return={first.adjusted_return:.8f}")
                    elif isinstance(replay, HolidayReopeningReplayCandidate):
                        reopening = measure_holiday_reopening(replay, assessed_at=assessed)
                        if reopening is not None:
                            print(f"[SEASONALITY][SIM_OBSERVATION] symbol={reopening.symbol} con_id={reopening.con_id} "
                                  f"setup=POST_HOLIDAY_REOPENING holiday={reopening.holiday.isoformat()} "
                                  f"session={reopening.session} adjusted_return={reopening.adjusted_return:.8f}")
                    elif isinstance(replay, TurnOfMonthReplayCandidate):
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
