"""Volatility Expansion scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    aware_time,
    long_replay_exit_reason,
    opening_replay_window,
    validate_replay_evidence,
)
from src.strategies.volatility_expansion.strategy_policy_v2 import POLICY_V2


_MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class VolatilityExpansionReplayCandidate(IntradayReplayCandidate):
    """Replay an opening breakout with an explicit completed-bar baseline length."""

    baseline_bars: int


class VolatilityExpansionStrategy(BaseStrategy):
    name = "VolatilityExpansionStrategy"
    trader_type = "VOLATILITY_EXPANSION"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()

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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, VolatilityExpansionReplayCandidate)]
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
                rationale="Synthetic Volatility Expansion simulation using a deterministic proxy score.",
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

        bars = [bar for bar in replay.history if bar.timestamp >= window.current_open]
        length = replay.baseline_bars
        if (type(length) is not int or not 3 <= length < len(bars)
                or any(bar.timestamp != window.current_open + index * _MINUTE for index, bar in enumerate(bars))):
            return None
        current = bars[-1]
        trigger_completed = current.timestamp + _MINUTE
        trade_at = aware_time(quote.market_timestamp_utc)
        if (not trigger_completed <= assessed_at < trigger_completed + _MINUTE
                or trigger_completed > evidence.history_completed_at
                or trade_at is None or trade_at < trigger_completed):
            return None

        prior_bars = bars[:-1]
        baseline = prior_bars[-length:]
        reference_range = average_range(baseline)
        if (not isfinite(reference_range) or reference_range <= 0
                or any(bar.volume <= 0 for bar in baseline)
                or current.volume <= sum(bar.volume / length for bar in baseline)):
            return None
        family = "SF_VOLATILITY_EXPANSION"
        detected = detect_setup_family(family, SetupContext(
            candles=bars[-(length + 1):], indicators={"avg_range": reference_range},
        ))
        if not detected.detected:
            return None

        prior_hod = max(bar.high for bar in prior_bars)
        stop = min(bar.low for bar in baseline)
        if quote.bid <= prior_hod or current.low <= stop or stop >= prior_hod:
            return None
        setup = {
            "setup_family_id": "HOD_BREAK", "trigger_level": prior_hod,
            "stop_level": stop, "invalidation_level": stop,
            "source": "canonical_pattern_result",
            "execution_stream": {
                "observed_at_utc": assessed_at.isoformat(),
                "execution_trigger_timeframe": "1m",
                "stream_provenance": "PRESENT",
            },
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=bars, levels={}, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_HOD_BREAK":
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None

        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=detected.confidence,
            rationale="Measured SIM volatility expansion above the prior high. Exit settings are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Volatility Expansion",
            setup_family_id=family, trigger_id=trigger["trigger_type"],
            decision_id=f"P08:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id,
                "baseline_start_utc": baseline[0].timestamp.isoformat(),
                "trigger_completed_at_utc": trigger_completed.isoformat(),
                "baseline_bar_count": length,
                "baseline_average_range": reference_range,
                "trigger_bar_range": current.range,
                "prior_hod": prior_hod,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if (intent.strategy_name != self.name or intent.setup_family_id != "SF_VOLATILITY_EXPANSION"
                or intent.trigger_id != "XL_HOD_BREAK"):
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("prior_hod"),
            stop_reason="REPLAY_BASELINE_LOW_STOP", failure_reason="REPLAY_EXPANSION_FAILURE",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del session_phase
        pseudo_vol = self._score(f"vol-expansion:{symbol}:{timestamp_utc}", scale=10_000)
        return pseudo_vol >= 0.42
