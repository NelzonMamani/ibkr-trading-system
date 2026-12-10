"""Trend Following Classic with a measured weekly breakout SIM replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
from math import isfinite
import random
import statistics
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.ibkr.market_data_client import HistoricalDataResult
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, bound_replay_history, contiguous_regular_bars,
    fresh_trigger_bar_end, long_replay_exit_reason, opening_replay_window, validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbols
from src.strategies.trend_following_classic.strategy_policy_v2 import POLICY_V2
from src.utils.time_utils import to_ny_time


_WEEKLY_BREAKOUT = "SF_WEEKLY_BASE_BREAKOUT"
_RANGE_BREAK = "XL_RANGE_BREAK"


@dataclass(frozen=True)
class WeeklyBreakoutReplayCandidate(IntradayReplayCandidate):
    """Explicit fixture input for one completed, adjusted prior trading week."""

    weekly_history: HistoricalDataResult


class TrendFollowingClassicStrategy(BaseStrategy):
    name = "TrendFollowingClassicStrategy"
    trader_type = "MOMENTUM"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _stable_seed(text: str) -> int:
        return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)

    def _series(self, symbol: str) -> List[float]:
        rng = random.Random(self._stable_seed(f"{self.name}:{symbol}"))
        price = 100.0
        series = [price]
        for _ in range(49):
            price *= 1.0 + rng.uniform(-0.015, 0.02)
            series.append(price)
        return series

    @staticmethod
    def _sma(values: List[float]) -> tuple[float, float]:
        fast = statistics.fmean(values[-10:])
        slow = statistics.fmean(values[-30:])
        return fast, slow

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            return self._evaluate_replay(watchlist, snapshots, session_label, timestamp_utc)

        symbols = synthetic_watchlist_symbols(watchlist)
        if not symbols:
            return []

        for symbol in symbols:
            series = self._series(symbol)
            fast, slow = self._sma(series)
            if fast > slow:
                return [
                    TradeIntent(
                        symbol=symbol,
                        direction="LONG",
                        strategy_name=self.name,
                        confidence=0.58,
                        rationale=(
                            "reason_code=TREND_SMA_CROSS_LONG; synthetic "
                            f"fast={fast:.2f}>slow={slow:.2f}; mode={mode.value}"
                        ),
                        trader_type=self.trader_type,
                        synthetic=True,
                    )
                ]
        return []

    def _evaluate_replay(self, watchlist, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        current_date = date.fromisoformat(window.target_session)
        previous_date = date.fromisoformat(window.previous_session)
        previous_week_start = current_date - timedelta(days=current_date.weekday() + 7)
        if not previous_week_start <= previous_date < previous_week_start + timedelta(days=7):
            return []
        if window.target_session != self._replay_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()

        intents = []
        for replay in watchlist:
            if isinstance(replay, WeeklyBreakoutReplayCandidate):
                intent = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window, previous_week_start)
                if intent is not None:
                    intents.append(intent)
        return intents

    def _replay_entry(self, replay, quote, assessed_at, window, previous_week_start):
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        row = replay.candidate
        if evidence is None or row.con_id in self._replay_entries:
            return None
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if len(bars) < 2:
            return None
        previous, current = bars[-2:]
        trigger_end = fresh_trigger_bar_end(current, evidence, assessed_at)
        if trigger_end is None or current.volume <= previous.volume:
            return None

        weekly_history = replay.weekly_history
        weekly_receipt = bound_replay_history(weekly_history, row=row, assessed_at=current.timestamp)
        if weekly_receipt is None or len(weekly_history) != 1:
            return None
        request, dispatched, completed = weekly_receipt
        week = weekly_history[0]
        if (weekly_history.contract_identity != replay.history.contract_identity
                or weekly_history.request_id == replay.history.request_id
                or request.bar_size_setting != "1 week" or request.what_to_show != "ADJUSTED_LAST"
                or type(request.use_rth) is not int or request.use_rth != 1
                or type(request.format_date) is not int or request.format_date != 1
                or request.timestamp_semantics != "SIM_WEEK_START"
                or dispatched < window.previous_close or to_ny_time(week.timestamp).date() != previous_week_start):
            return None

        high = week.high
        stop = min(previous.low, current.low)
        if not stop < high < quote.bid or any(bar.close > high for bar in bars[:-1]):
            return None
        setup = detect_setup_family(_WEEKLY_BREAKOUT, SetupContext(bars, levels={"LVL_WEEKLY_HIGH": high}))
        if not setup.detected:
            return None
        trigger, = TriggerEngine().evaluate_triggers(symbol=row.symbol, candles=bars, levels={}, structure={}, setups=[{
            "setup_family_id": setup.setup_family_id, "required_trigger_types": ["RANGE_BREAK"],
            "trigger_level": high, "stop_level": stop, "invalidation_level": stop,
        }])
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "RANGE_BREAK":
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None

        self._replay_entries.add(row.con_id)
        trigger_at = trigger_end.isoformat()
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=setup.confidence,
            rationale="Weekly high breakout on the next trading week's opening session. Replay hypotheses only.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Weekly high breakout",
            setup_family_id=_WEEKLY_BREAKOUT, trigger_id=_RANGE_BREAK,
            decision_id=f"P18:{row.con_id}:{trigger_at}", stop_loss_price=stop,
            take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id, "prior_week_start": previous_week_start.isoformat(), "prior_week_high": high,
                "weekly_history_completed_at_utc": completed.isoformat(), "weekly_history_request_id": weekly_history.request_id,
                "trigger_completed_at_utc": trigger_at, "opening_cutoff_utc": window.opening_end.isoformat(),
                "session_close_utc": window.current_close.isoformat(),
                "replay_target_r": replay.target_r, "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if (intent.strategy_name != self.name or intent.setup_family_id != _WEEKLY_BREAKOUT
                or intent.trigger_id != _RANGE_BREAK):
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("prior_week_high"),
            stop_reason="REPLAY_WEEKLY_BREAKOUT_STOP", failure_reason="REPLAY_WEEKLY_BREAKOUT_FAILURE",
            cutoff_key="session_close_utc", cutoff_reason="REPLAY_SESSION_CLOSE",
        )
