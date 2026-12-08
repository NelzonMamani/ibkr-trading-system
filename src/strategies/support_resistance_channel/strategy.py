"""Support Resistance Channel scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    aware_time,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    validate_replay_evidence,
)
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec
from src.strategies.strategy_contracts import SessionContext
from src.strategies.support_resistance_channel.strategy_policy_v2 import POLICY_V2


# A completed break and a separate completed retest both fit inside this SIM window.
_REPLAY_CHANNEL = RangeMeasurementSpec(confirmation_window_bars=3)


@dataclass(frozen=True)
class SupportResistanceReplayCandidate(IntradayReplayCandidate):
    """Use target_r as the minimum reward-to-risk for the range projection."""


class SupportResistanceChannelStrategy(BaseStrategy):
    name = "SupportResistanceChannelStrategy"
    trader_type = "SUPPORT_RESISTANCE_CHANNEL"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._range_pattern = RangeBreakoutPattern(measurement_policy=_REPLAY_CHANNEL)

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(symbol=entry.get("symbol"))
        return entry

    @staticmethod
    def _score(seed: str, *, scale: int = 10_000) -> float:
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        return (int(digest[:8], 16) % scale) / scale

    def _first_symbol(self, watchlist: List[object]) -> str | None:
        for entry in watchlist:
            symbol = getattr(self._candidate(entry), "symbol", None)
            if symbol:
                return str(symbol)
        return None

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            replay_candidates = [entry for entry in watchlist if isinstance(entry, SupportResistanceReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        symbol = self._first_symbol(watchlist)
        if not symbol:
            return []
        if not self._qualifies(symbol=symbol, timestamp_utc=timestamp_utc, session_phase=session_phase):
            return []
        confidence = 0.55 + self._score(f"{self.name}:{symbol}:{timestamp_utc}", scale=1000) * 0.2
        return [
            TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name=self.name,
                confidence=round(confidence, 4),
                rationale="Synthetic Support Resistance Channel simulation using a deterministic proxy score.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
        intents = []
        for replay in candidates:
            intent = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window)
            if intent is not None:
                intents.append(intent)
        return intents

    def _replay_entry(self, replay, quote, assessed_at, window):
        row = replay.candidate
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if evidence is None or row.con_id in self._replay_entries:
            return None
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if len(bars) < _REPLAY_CHANNEL.formation_bars + 2:
            return None
        breakout, retest = bars[-2:]
        retest_end = fresh_trigger_bar_end(retest, evidence, assessed_at)
        if retest_end is None or retest.volume <= 0:
            return None

        pattern = self._range_pattern.evaluate(PatternInputs(
            symbol=row.symbol, timeframe="1m", candles=bars[:-2], observed_at_utc=breakout.timestamp,
            session_context=SessionContext.REGULAR, levels=LevelSet(), indicators=IndicatorSet(),
            liquidity_context=LiquidityContext(spread=quote.ask - quote.bid),
            primary_timeframe="1m", execution_refinement_timeframe="1m", timeframe_provenance={"1m": "PRESENT"},
        ))
        if not pattern.detected:
            return None

        details = pattern.setup_metadata
        resistance = pattern.trigger_level
        stop = retest.low
        if (not resistance - details["boundary_tolerance"] <= stop <= resistance
                or retest.close <= resistance or quote.bid <= resistance):
            return None
        target = resistance + details["range_height"]
        if not isfinite(target) or (target - quote.ask) / (quote.ask - stop) < replay.target_r:
            return None
        setup = {
            "setup_family_id": pattern.setup_family_id,
            "trigger_level": resistance,
            "stop_level": pattern.stop_level,
            "invalidation_level": pattern.invalidation_level,
            "source": "canonical_pattern_result",
            "setup_metadata": details,
            "execution_stream": {
                "observed_at_utc": retest.timestamp.isoformat(),
                "execution_trigger_timeframe": "1m",
                "stream_provenance": "PRESENT",
            },
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=bars[:-1], levels={}, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "BREAKOUT_HIGH":
            return None

        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=pattern.confidence,
            rationale="Measured SIM resistance break with a separate completed retest of the frozen channel.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Channel resistance retest",
            setup_family_id="SF_KEY_LEVEL_BREAK", trigger_id="XL_RANGE_BREAK",
            decision_id=f"P10:{row.con_id}:{retest_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id,
                "channel_branch": "LONG_ABOVE_RESISTANCE_RETEST",
                "formation_start_utc": details["formation_start_timestamp"].isoformat(),
                "breakout_completed_at_utc": retest.timestamp.isoformat(),
                "trigger_completed_at_utc": retest_end.isoformat(),
                "channel_resistance": resistance,
                "channel_support": pattern.stop_level,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_minimum_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if (intent.strategy_name != self.name or intent.setup_family_id != "SF_KEY_LEVEL_BREAK"
                or intent.trigger_id != "XL_RANGE_BREAK"):
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("channel_resistance"),
            stop_reason="REPLAY_RETEST_LOW_STOP", failure_reason="REPLAY_CHANNEL_RETEST_FAILED",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del session_phase
        channel_score = self._score(f"sr-channel:{symbol}:{timestamp_utc}", scale=10_000)
        return channel_score >= 0.45
