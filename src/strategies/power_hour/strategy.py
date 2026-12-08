"""Standalone Power Hour scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.domain.market_snapshot import MarketSnapshot
from src.market_data.session_pct_change import (
    CoveredOpeningWindow, normalize_session_label,
)
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, confirmed_rectangle_break, contiguous_regular_bars,
    covered_regular_session_window,
    fresh_trigger_bar_end, long_replay_exit_reason, validate_replay_evidence,
)
from src.strategies.power_hour.strategy_policy_v2 import POLICY_V2
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec


_REPLAY_RANGE = RangeMeasurementSpec(confirmation_window_bars=2)


@dataclass(frozen=True)
class PowerHourReplayCandidate(IntradayReplayCandidate):
    """An explicit SIM input for a standalone late-session high break."""


@dataclass(frozen=True)
class PowerHourRangeExpansionReplayCandidate(PowerHourReplayCandidate):
    """An explicit SIM input for a late expansion out of a completed rectangle."""


class PowerHourStrategy(BaseStrategy):
    name = "PowerHourStrategy"
    trader_type = "POWER_HOUR"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._range_pattern = RangeBreakoutPattern(measurement_policy=_REPLAY_RANGE)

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

    @staticmethod
    def _parse_hour(timestamp_utc: str) -> int:
        normalized = timestamp_utc.replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(normalized).hour
        except ValueError:
            return -1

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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, PowerHourReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        # Ordinary SIM callers retain the explicitly synthetic timestamp scaffold.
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
                rationale="Synthetic Power Hour simulation using a deterministic timestamp window.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(
        self, candidates: list[PowerHourReplayCandidate], snapshots: dict[str, MarketSnapshot],
        session_label: str, timestamp_utc: str,
    ) -> list[TradeIntent]:
        assessed_at = aware_time(timestamp_utc)
        # The runner normalizes a generic RTH label to RTH_OPEN. Use the reviewed
        # calendar, below, as the authority for the final-hour boundary.
        if assessed_at is None or normalize_session_label(session_label) not in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}:
            return []
        window = covered_regular_session_window(assessed_at)
        if window is None or assessed_at < window.current_close - timedelta(hours=1):
            return []
        if self._replay_session is not None and window.target_session < self._replay_session:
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

    def _replay_entry(
        self, replay: PowerHourReplayCandidate, snapshot: MarketSnapshot | None,
        assessed_at: datetime, window: CoveredOpeningWindow,
    ) -> TradeIntent | None:
        row = replay.candidate
        evidence = validate_replay_evidence(
            replay, snapshot, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if evidence is None or row.con_id in self._replay_entries:
            return None
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if len(bars) < 6:
            return None
        previous, current = bars[-2:]
        trigger_completed = fresh_trigger_bar_end(current, evidence, assessed_at)
        if trigger_completed is None or current.timestamp < window.current_close - timedelta(hours=1):
            return None
        if isinstance(replay, PowerHourRangeExpansionReplayCandidate):
            baseline = bars[-(_REPLAY_RANGE.formation_bars + 1):-1]
            baseline_range = average_range(baseline)
            family = "SF_RANGE_EXPANSION"
            measured = detect_setup_family(
                family, SetupContext(candles=[current], indicators={"avg_range": baseline_range}),
            )
            if not measured.detected or current.close <= current.open:
                return None
            pattern = confirmed_rectangle_break(
                self._range_pattern, bars=bars, symbol=row.symbol, spread=snapshot.ask - snapshot.bid,
                assessed_at=assessed_at,
            )
            if pattern is None or current.low <= pattern.stop_level:
                return None
            high, stop = pattern.trigger_level, pattern.stop_level
            trigger_id, name, confidence = "XL_RANGE_BREAK", "Range Expansion", measured.confidence
            setup_metadata = {
                "range_high": high,
                "range_low": stop,
                "range_started_at_utc": baseline[0].timestamp.isoformat(),
                "baseline_mean_range": baseline_range,
                "trigger_bar_range": current.range,
            }
        else:
            family, trigger_id, name, confidence = "SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK", "High of Day Break", 0.70
            levels = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})
            high, stop = levels["hod"], previous.low
            average_volume = sum(bar.volume for bar in bars[-6:-1]) / 5
            if high is None or not 0 < average_volume <= current.volume:
                return None
            setup = {
                "setup_family_id": family, "trigger_level": high,
                "stop_level": stop, "invalidation_level": stop, "source": "canonical_pattern_result",
                "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                     "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
            }
            trigger, = TriggerEngine().evaluate_triggers(
                symbol=row.symbol, candles=bars, levels={**levels, "avg_volume": average_volume},
                structure={}, setups=[setup],
            )
            if not trigger["trigger_ready_now"] or trigger["trigger_type"] != trigger_id:
                return None
            setup_metadata = {"session_high": high}
        if not stop < high < snapshot.bid:
            return None
        target = snapshot.ask + replay.target_r * (snapshot.ask - stop)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=confidence,
            rationale=f"Measured SIM Power Hour {name.lower()}. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=name,
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P07:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={**setup_metadata, "con_id": row.con_id,
                            "trigger_completed_at_utc": trigger_completed.isoformat(),
                            "session_close_utc": window.current_close.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name:
            return None
        setup = (intent.setup_family_id, intent.trigger_id)
        if setup == ("SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK"):
            level_key, stop_reason, failure_reason = "session_high", "REPLAY_HOD_STRUCTURE_STOP", "REPLAY_HOD_FAILURE"
        elif setup == ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"):
            level_key, stop_reason, failure_reason = "range_high", "REPLAY_RANGE_LOW_STOP", "REPLAY_RANGE_EXPANSION_FAILED"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get(level_key),
            stop_reason=stop_reason, failure_reason=failure_reason,
            cutoff_key="session_close_utc", cutoff_reason="REPLAY_SESSION_CLOSE",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del symbol, session_phase
        hour = self._parse_hour(timestamp_utc)
        if 19 <= hour <= 20:
            return True
        bucket = self._score(f"power-hour:{timestamp_utc}", scale=100)
        return bucket >= 0.85
