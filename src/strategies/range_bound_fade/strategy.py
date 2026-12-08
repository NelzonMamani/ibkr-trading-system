"""Range Bound Fade scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range, range_expansion
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    aware_time,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    positive_number,
    validate_replay_evidence,
)
from src.strategies.range_bound_fade.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class RangeBoundFadeReplayCandidate(IntradayReplayCandidate):
    """Use target_r as the required reward-to-risk floor for the box midpoint."""

    baseline_bars: int


@dataclass(frozen=True)
class RangeBoundVwapReclaimReplayCandidate(RangeBoundFadeReplayCandidate):
    """Require a prior-only VWAP reclaim inside the frozen range."""


class RangeBoundFadeStrategy(BaseStrategy):
    name = "RangeBoundFadeStrategy"
    trader_type = "RANGE_BOUND_FADE"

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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, RangeBoundFadeReplayCandidate)]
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
                rationale="Synthetic Range Bound Fade simulation using a deterministic proxy score.",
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
        length = replay.baseline_bars
        if type(length) is not int or not 3 <= length <= len(bars) - 2:
            return None
        probe, reclaim = bars[-2:]
        trigger_completed = fresh_trigger_bar_end(reclaim, evidence, assessed_at)
        if trigger_completed is None:
            return None

        baseline = bars[-(length + 2):-2]
        lower, upper = min(bar.low for bar in baseline), max(bar.high for bar in baseline)
        overlap_low, overlap_high = max(bar.low for bar in baseline), min(bar.high for bar in baseline)
        midpoint = lower + (upper - lower) / 2
        reference_range = average_range(baseline)
        if (overlap_low >= overlap_high or not isfinite(reference_range) or reference_range <= 0
                or any(bar.volume <= 0 for bar in bars[-(length + 2):])
                or not detect_setup_family("SF_BOX_RANGE", SetupContext(candles=baseline)).detected
                or any(range_expansion(bar, reference_range).detected for bar in (probe, reclaim))):
            return None
        if (not lower < reclaim.close < midpoint or not lower < quote.bid < quote.ask < midpoint
                or max(probe.high, reclaim.high) >= upper):
            return None

        family = "SF_KEY_LEVEL_RECLAIM"
        vwap_reclaim = isinstance(replay, RangeBoundVwapReclaimReplayCandidate)
        trigger_family, expected_trigger, threshold = family, "XL_LIQUIDITY_SWEEP_RECLAIM", lower
        if vwap_reclaim:
            vwap = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})["vwap"]
            if (not positive_number(vwap) or not lower < vwap < quote.bid or probe.close >= lower
                    or reclaim.close <= reclaim.open
                    or reclaim.volume <= sum(bar.volume / length for bar in baseline)):
                return None
            trigger_family, expected_trigger, threshold = "SF_VWAP_RECLAIM", "XL_VWAP_RECLAIM", vwap
        setup = {
            "setup_family_id": trigger_family, "trigger_level": threshold,
            "stop_level": probe.low, "invalidation_level": probe.low,
            "source": "canonical_pattern_result",
            "execution_stream": {
                "observed_at_utc": assessed_at.isoformat(),
                "execution_trigger_timeframe": "1m",
                "stream_provenance": "PRESENT",
            },
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=[probe, reclaim], levels={}, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != expected_trigger:
            return None
        reward, risk = midpoint - quote.ask, quote.ask - probe.low
        if reward / risk < replay.target_r:
            return None

        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.55,
            rationale="Measured SIM rejection below a prior box. Midpoint and holding window are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol,
            pattern_name="Range fade with VWAP reclaim" if vwap_reclaim else "Lower-edge range reclaim",
            setup_family_id=family, trigger_id=trigger["trigger_type"],
            decision_id=f"P09:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=probe.low, take_profit_price=midpoint, invalidation_level=probe.low,
            setup_metadata={
                "con_id": row.con_id,
                "box_setup_family_id": "SF_BOX_RANGE",
                "baseline_start_utc": baseline[0].timestamp.isoformat(),
                "trigger_completed_at_utc": trigger_completed.isoformat(),
                "range_lower": lower,
                "range_upper": upper,
                "range_midpoint": midpoint,
                **({"vwap": threshold} if vwap_reclaim else {}),
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_minimum_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if (intent.strategy_name != self.name or intent.setup_family_id != "SF_KEY_LEVEL_RECLAIM"
                or intent.trigger_id not in {"XL_LIQUIDITY_SWEEP_RECLAIM", "XL_VWAP_RECLAIM"}):
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("range_lower"),
            stop_reason="REPLAY_SWEEP_LOW_STOP", failure_reason="REPLAY_RANGE_RECLAIM_FAILED",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del session_phase
        range_score = self._score(f"range-fade:{symbol}:{timestamp_utc}", scale=10_000)
        return range_score >= 0.4
