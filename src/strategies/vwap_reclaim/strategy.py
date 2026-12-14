"""Standalone VWAP Reclaim scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, contiguous_regular_bars, fresh_trigger_bar_end, long_replay_exit_reason,
    opening_replay_window, validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import first_synthetic_watchlist_symbol
from src.strategies.vwap_reclaim.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class VwapReclaimReplayCandidate(IntradayReplayCandidate):
    """An explicit SIM input for a standalone regular-session VWAP reclaim."""


@dataclass(frozen=True)
class VwapReclaimHoldReplayCandidate(VwapReclaimReplayCandidate):
    """Wait for a completed hold above the frozen reclaim level in SIM."""


@dataclass(frozen=True)
class VwapReclaimRetestReplayCandidate(VwapReclaimReplayCandidate):
    """Wait for a completed VWAP retest and higher-low rebound in SIM."""


class VwapReclaimStrategy(BaseStrategy):
    name = "VwapReclaimStrategy"
    trader_type = "VWAP_RECLAIM"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _score(seed: str, *, scale: int = 10_000) -> float:
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        return (int(digest[:8], 16) % scale) / scale

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            replay_candidates = [entry for entry in watchlist if isinstance(entry, VwapReclaimReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        # Ordinary SIM callers retain the explicitly synthetic symbol scaffold.
        symbol = first_synthetic_watchlist_symbol(watchlist)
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
                rationale="Synthetic VWAP Reclaim simulation using a deterministic symbol score.",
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

    def _replay_entry(self, replay, snapshot, assessed_at, window):
        row = replay.candidate
        evidence = validate_replay_evidence(
            replay, snapshot, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if evidence is None or row.con_id in self._replay_entries:
            return None
        bars = contiguous_regular_bars(replay.history, window.current_open)
        require_hold = isinstance(replay, VwapReclaimHoldReplayCandidate)
        require_retest = isinstance(replay, VwapReclaimRetestReplayCandidate)
        confirmation_bars = 2 if require_retest else int(require_hold)
        reclaim_bars = bars[:-confirmation_bars] if confirmation_bars else bars
        if len(reclaim_bars) < 3:
            return None
        previous, current = reclaim_bars[-2:]
        confirmation = bars[-1]
        trigger_completed = fresh_trigger_bar_end(confirmation, evidence, assessed_at)
        if trigger_completed is None:
            return None
        prior_bars = reclaim_bars[:-1]
        if (any(bar.volume <= 0 for bar in prior_bars)
                or current.volume <= sum(bar.volume / len(prior_bars) for bar in prior_bars)):
            return None
        # Freeze the session VWAP before the trigger bar can change the threshold.
        levels = LevelEngine().compute_levels(row.symbol, prior_bars, {"session": "RTH"}, {})
        anchor = levels["vwap"]
        if anchor is None or snapshot.bid <= anchor:
            return None
        confirmation_metadata = {}
        pattern_name = "VWAP Reclaim"
        stop = previous.low
        if confirmation_bars:
            if (confirmation.volume <= 0 or confirmation.low < anchor
                    or confirmation.close <= anchor or snapshot.bid <= confirmation.high):
                return None
            confirmation_metadata = {
                "reclaim_completed_at_utc": (current.timestamp + timedelta(minutes=1)).isoformat(),
                "hold_high": confirmation.high,
            }
            pattern_name = "VWAP Reclaim Hold"
        if require_retest:
            retest = bars[-2]
            if (retest.volume <= 0 or retest.open < anchor or not previous.low < retest.low <= anchor < retest.close
                    or confirmation.low <= retest.low or confirmation.close <= retest.high):
                return None
            stop = retest.low
            confirmation_metadata.update(retest_completed_at_utc=confirmation.timestamp.isoformat(), retest_low=stop)
            pattern_name = "VWAP Reclaim Retest"
        setup = {
            "setup_family_id": "SF_VWAP_RECLAIM", "trigger_level": anchor,
            "stop_level": previous.low, "invalidation_level": previous.low,
            "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=reclaim_bars, levels=levels, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_VWAP_RECLAIM":
            return None
        target = snapshot.ask + replay.target_r * (snapshot.ask - stop)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.70,
            rationale=f"Measured SIM {pattern_name}. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=pattern_name,
            setup_family_id=setup["setup_family_id"], trigger_id=trigger["trigger_type"],
            decision_id=f"P06:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={"con_id": row.con_id, "vwap": anchor, "vwap_anchor_at_utc": window.current_open.isoformat(),
                            "vwap_completed_at_utc": current.timestamp.isoformat(),
                            **confirmation_metadata,
                            "trigger_completed_at_utc": trigger_completed.isoformat(),
                            "entry_assessed_at_utc": assessed_at.isoformat(),
                            "opening_cutoff_utc": window.opening_end.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name or intent.trigger_id != "XL_VWAP_RECLAIM":
            return None
        # History and quote evidence can arrive after the trigger bar closes.
        metadata = intent.setup_metadata
        if not isinstance(metadata, dict):
            return None
        trigger_end = aware_time(metadata.get("trigger_completed_at_utc"))
        entry_at = aware_time(metadata.get("entry_assessed_at_utc"))
        fill = aware_time(filled_at)
        if (trigger_end is None or entry_at is None or fill is None
                or not trigger_end <= entry_at <= fill):
            return None
        stop_reason = "REPLAY_RETEST_LOW_STOP" if intent.pattern_name == "VWAP Reclaim Retest" else "REPLAY_SWEEP_LOW_STOP"
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("vwap"),
            stop_reason=stop_reason, failure_reason="REPLAY_VWAP_LOSS",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del timestamp_utc, session_phase
        score = self._score(f"vwap-reclaim:{symbol}", scale=10_000)
        return score >= 0.35
