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
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, contiguous_regular_bars, covered_regular_session_window,
    fresh_trigger_bar_end, long_replay_exit_reason, validate_replay_evidence,
)
from src.strategies.power_hour.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class PowerHourReplayCandidate(IntradayReplayCandidate):
    """An explicit SIM input for a standalone late-session high break."""


class PowerHourStrategy(BaseStrategy):
    name = "PowerHourStrategy"
    trader_type = "POWER_HOUR"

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
        levels = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})
        high = levels["hod"]
        stop = previous.low
        average_volume = sum(bar.volume for bar in bars[-6:-1]) / 5
        if (high is None or not stop < high < snapshot.bid or current.low <= stop
                or not 0 < average_volume <= current.volume):
            return None
        setup = {
            "setup_family_id": "SF_HIGH_OF_DAY_BREAK", "trigger_level": high,
            "stop_level": stop, "invalidation_level": stop, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=bars, levels={**levels, "avg_volume": average_volume},
            structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_HOD_BREAK":
            return None
        target = snapshot.ask + replay.target_r * (snapshot.ask - stop)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.70,
            rationale="Measured SIM Power Hour high break. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="High of Day Break",
            setup_family_id=setup["setup_family_id"], trigger_id=trigger["trigger_type"],
            decision_id=f"P07:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={"con_id": row.con_id, "session_high": high,
                            "trigger_completed_at_utc": trigger_completed.isoformat(),
                            "session_close_utc": window.current_close.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name or intent.trigger_id != "XL_HOD_BREAK":
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("session_high"),
            stop_reason="REPLAY_HOD_STRUCTURE_STOP", failure_reason="REPLAY_HOD_FAILURE",
            cutoff_key="session_close_utc", cutoff_reason="REPLAY_SESSION_CLOSE",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del symbol, session_phase
        hour = self._parse_hour(timestamp_utc)
        if 19 <= hour <= 20:
            return True
        bucket = self._score(f"power-hour:{timestamp_utc}", scale=100)
        return bucket >= 0.85
