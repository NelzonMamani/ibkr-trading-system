"""Opening Drive scaffold and measured offline replay."""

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
from src.strategies.common.patterns.pattern_orb import completed_opening_range_candles
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, fresh_trigger_bar_end, long_replay_exit_reason,
    opening_replay_window, positive_number, validate_replay_evidence,
)
from src.strategies.opening_drive.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class OpeningDriveReplayCandidate(IntradayReplayCandidate):
    """An explicit SIM input for standalone Opening Drive."""


@dataclass(frozen=True)
class OpeningDriveExpansionReplayCandidate(OpeningDriveReplayCandidate):
    """Require directional opening expansion in addition to the first range break."""


@dataclass(frozen=True)
class OpeningDriveRetestReplayCandidate(OpeningDriveReplayCandidate):
    """Request the standalone SIM retest of a previously broken opening high."""


class OpeningDriveStrategy(BaseStrategy):
    name = "OpeningDriveStrategy"
    trader_type = "OPENING_DRIVE"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_ranges: dict[int, list[Candle]] = {}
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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, OpeningDriveReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        # Ordinary SIM callers retain the explicitly synthetic timestamp scaffold.
        symbol = self._first_symbol(watchlist)
        if not symbol:
            return []
        if not self._qualifies(timestamp_utc=timestamp_utc, session_phase=session_phase):
            return []
        confidence = 0.55 + self._score(f"{self.name}:{symbol}:{timestamp_utc}", scale=1000) * 0.2
        return [
            TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name=self.name,
                confidence=round(confidence, 4),
                rationale="Synthetic Opening Drive simulation using a deterministic timestamp bucket.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None:
            return []
        if self._replay_session is not None and window.target_session < self._replay_session:
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_ranges.clear()
            self._replay_entries.clear()
        intents = []
        for replay in candidates:
            intent = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window)
            if intent is not None:
                intents.append(intent)
        return intents

    def _replay_entry(self, replay, snapshot, assessed_at, window):
        evidence = validate_replay_evidence(
            replay, snapshot, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if evidence is None:
            return None
        row, history = replay.candidate, replay.history
        con_id = row.con_id
        if con_id in self._replay_entries:
            return None

        opening = completed_opening_range_candles(history, evidence.history_completed_at)
        if not opening:
            return None
        frozen = self._replay_ranges.setdefault(con_id, opening)
        if opening != frozen:
            return None
        minute = timedelta(minutes=1)
        range_end = frozen[-1].timestamp + minute
        subsequent = [bar for bar in history if bar.timestamp >= range_end]
        if not subsequent or any(bar.timestamp != range_end + index * minute for index, bar in enumerate(subsequent)):
            return None
        last = subsequent[-1]
        bar_end = fresh_trigger_bar_end(last, evidence, assessed_at)
        if bar_end is None:
            return None
        orh = max(bar.high for bar in frozen)
        orl = min(bar.low for bar in frozen)
        retest = isinstance(replay, OpeningDriveRetestReplayCandidate)
        if retest and len(subsequent) < 2:
            return None
        breakout_index = -2 if retest else -1
        breakout = subsequent[breakout_index]
        baseline_volume = sum(bar.volume / len(frozen) for bar in frozen)
        if (snapshot.bid <= orh or any(bar.low <= orl for bar in subsequent)
                or any(bar.close > orh for bar in subsequent[:breakout_index])
                or breakout.close <= orh or breakout.volume <= baseline_volume or last.volume <= baseline_volume):
            return None
        setup = {
            "setup_family_id": "OPENING_RANGE_BREAKOUT", "trigger_level": orh,
            "stop_level": orl, "invalidation_level": orl, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=list(history), levels={}, structure={}, setups=[setup])
        expected_trigger = "XL_ORB_RETEST" if retest else "XL_ORB_BREAK"
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != expected_trigger:
            return None

        is_drive = isinstance(replay, OpeningDriveExpansionReplayCandidate)
        baseline_range = None
        pattern_name = "Opening Range Retest" if retest else "Opening Range Breakout"
        family = setup["setup_family_id"]
        if is_drive:
            baseline_range = average_range(frozen)
            if not positive_number(baseline_range) or last.close <= last.open:
                return None
            context = SetupContext(candles=[*frozen, last], indicators={"avg_range": baseline_range})
            if not detect_setup_family("SF_OPENING_DRIVE", context).detected:
                return None
            pattern_name = "Opening Drive Expansion"
            family = "SF_OPENING_DRIVE"

        target = snapshot.ask + replay.target_r * (snapshot.ask - orl)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        self._replay_entries.add(con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.70,
            rationale=f"Measured SIM {pattern_name}. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=pattern_name,
            setup_family_id=family, trigger_id=trigger["trigger_type"],
            decision_id=f"P05:{con_id}:{bar_end.isoformat()}", stop_loss_price=orl,
            take_profit_price=target, invalidation_level=orl,
            setup_metadata={"range_high": orh, "range_low": orl, "con_id": con_id,
                            **({"opening_baseline_range": baseline_range} if is_drive else {}),
                            "range_started_at_utc": frozen[0].timestamp.isoformat(),
                            "range_completed_at_utc": range_end.isoformat(),
                            "trigger_completed_at_utc": bar_end.isoformat(),
                            "breakout_completed_at_utc": (breakout.timestamp + minute).isoformat(),
                            "opening_cutoff_utc": window.opening_end.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        """Choose an offline exit from a completed post-fill minute for this replay."""
        if intent.strategy_name != self.name or intent.trigger_id not in {"XL_ORB_BREAK", "XL_ORB_RETEST"}:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("range_high"),
            stop_reason="REPLAY_RANGE_LOW_STOP", failure_reason="REPLAY_RANGE_FAILURE",
        )

    def _qualifies(self, *, timestamp_utc: str, session_phase: str) -> bool:
        normalized_phase = str(session_phase or "").upper()
        if normalized_phase not in {"OPEN", "MORNING"}:
            return False
        bucket = self._score(f"opening-drive:{timestamp_utc}", scale=100)
        return bucket >= 0.35
