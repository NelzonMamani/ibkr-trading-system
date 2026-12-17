"""Standalone Power Hour scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.domain.market_snapshot import MarketSnapshot
from src.market_data.session_pct_change import (
    CoveredOpeningWindow, normalize_session_label,
)
from src.models.data_models import PatternResult, TradeIntent
from src.scanner.result_models import CandidateMetrics
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    replay_fill_follows_entry,
    IntradayReplayCandidate, aware_time, confirmed_rectangle_break, contiguous_regular_bars,
    covered_regular_session_window,
    fresh_trigger_bar_end, long_replay_exit_reason, validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import first_synthetic_watchlist_symbol
from src.strategies.power_hour.strategy_policy_v2 import POLICY_V2
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec


_REPLAY_RANGE = RangeMeasurementSpec(confirmation_window_bars=2)


@dataclass(frozen=True)
class PowerHourReplayCandidate(IntradayReplayCandidate):
    """An explicit SIM input for a standalone late-session high break."""


@dataclass(frozen=True)
class PowerHourResearchCandidate(PowerHourReplayCandidate):
    baseline_bars: int
    method: str
    side: str
    benchmark_history: object | None = None
    auction: object | None = None
    previous_history: object | None = None


@dataclass(frozen=True)
class PowerHourDiscoveryCandidate(PowerHourReplayCandidate):
    baseline_bars: int
    benchmark_history: object | None = None
    auction: object | None = None
    previous_history: object | None = None


@dataclass(frozen=True)
class PowerHourRangeExpansionReplayCandidate(PowerHourReplayCandidate):
    """An explicit SIM input for a late expansion out of a completed rectangle."""


@dataclass(frozen=True)
class PowerHourExpansionReplayCandidate(PowerHourReplayCandidate):
    """Late acceleration through the final five-minute range before power hour."""


@dataclass(frozen=True)
class PowerHourKeyLevelReplayCandidate(PowerHourReplayCandidate):
    """A late reclaim and break of the first five regular-session bars' high."""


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
    def _score(seed: str, *, scale: int = 10_000) -> float:
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        return (int(digest[:8], 16) % scale) / scale

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            replay_candidates = [entry for entry in watchlist if isinstance(entry, PowerHourReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        # Ordinary SIM callers retain the explicitly synthetic timestamp scaffold.
        symbol = first_synthetic_watchlist_symbol(watchlist)
        assessed_at = aware_time(timestamp_utc)
        if not symbol or assessed_at is None:
            return []
        utc_time = assessed_at.astimezone(timezone.utc)
        if not self._qualifies(utc_time):
            return []
        confidence = 0.55 + self._score(f"{self.name}:{symbol}:{utc_time.isoformat()}", scale=1000) * 0.2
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
        # A fill at the final minute's start can use that bar. Expiry is exclusive.
        entry_expires_at = window.current_close - timedelta(minutes=1) + datetime.resolution
        if assessed_at >= entry_expires_at:
            return []
        if self._replay_session is not None and window.target_session < self._replay_session:
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
        by_contract = {}
        for replay in candidates:
            row = replay.candidate
            if not isinstance(row, CandidateMetrics):
                continue
            con_id = row.con_id
            if type(con_id) is not int or con_id in self._replay_entries:
                continue
            snapshot = snapshots.get(replay.symbol)
            if isinstance(replay, (PowerHourResearchCandidate, PowerHourDiscoveryCandidate)):
                from .research_entry import measured_entry
                intent = measured_entry(self, replay, snapshot, assessed_at, window, entry_expires_at,
                                        discover=isinstance(replay, PowerHourDiscoveryCandidate))
            else:
                intent = self._replay_entry(replay, snapshot, assessed_at, window, entry_expires_at)
            if intent is not None:
                by_contract.setdefault(con_id, []).append(intent)
        intents = []
        for contract, choices in by_contract.items():
            first = choices[0]
            if any(other != first for other in choices[1:]):
                continue
            self._replay_entries.add(contract)
            intents.append(first)
        return intents

    def _replay_entry(
        self, replay: PowerHourReplayCandidate, snapshot: MarketSnapshot | None,
        assessed_at: datetime, window: CoveredOpeningWindow, entry_expires_at: datetime,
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
            if pattern is None:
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
        elif isinstance(replay, (PowerHourExpansionReplayCandidate, PowerHourKeyLevelReplayCandidate)):
            # Both levels are fixed before the final hour starts, including on early closes.
            expansion = isinstance(replay, PowerHourExpansionReplayCandidate)
            late_start = window.current_close - timedelta(hours=1)
            pre_hour = [bar for bar in bars if bar.timestamp < late_start]
            reference = pre_hour[-5:] if expansion else bars[:5]
            if len(reference) != 5:
                return None
            high, stop = max(bar.high for bar in reference), previous.low
            recent = bars[-6:-1]
            mean_volume = sum(bar.volume for bar in recent) / len(recent)
            if (previous.close > high or current.open > high or current.close <= high
                    or current.close <= current.open or not 0 < mean_volume < current.volume):
                return None
            family = "SF_POWER_HOUR_EXPANSION" if expansion else "SF_KEY_LEVEL_BREAK"
            measured = detect_setup_family(
                family, SetupContext(candles=[current], indicators={
                    "key_level": high, "avg_range": average_range(recent),
                }),
            )
            if not measured.detected:
                return None
            trigger_id, confidence = "XL_RANGE_BREAK", measured.confidence
            name = "Power Hour Expansion" if expansion else "Opening High Key Level Break"
            setup_metadata = {
                "reference_high": high, "reference_started_at_utc": reference[0].timestamp.isoformat(),
                "reference_last_bar_at_utc": reference[-1].timestamp.isoformat(),
                "prior_mean_volume": mean_volume,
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
        if not stop < high < snapshot.bid or current.low <= stop:
            return None
        target = snapshot.ask + replay.target_r * (snapshot.ask - stop)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=confidence,
            rationale=f"Measured SIM Power Hour {name.lower()}. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=name,
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P07:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={**setup_metadata, "con_id": row.con_id,
                            "entry_assessed_at_utc": assessed_at.isoformat(),
                            "trigger_completed_at_utc": trigger_completed.isoformat(),
                            "session_close_utc": window.current_close.isoformat(),
                            "replay_entry_expires_at_utc": entry_expires_at.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name or not replay_fill_follows_entry(intent, filled_at):
            return None
        if intent.setup_metadata.get("power_hour_method"):
            from .research_entry import measured_exit
            return measured_exit(intent, bar, assessed_at, filled_at)
        setup = (intent.setup_family_id, intent.trigger_id)
        if setup == ("SF_HIGH_OF_DAY_BREAK", "XL_HOD_BREAK"):
            level_key, stop_reason, failure_reason = "session_high", "REPLAY_HOD_STRUCTURE_STOP", "REPLAY_HOD_FAILURE"
        elif setup == ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"):
            level_key, stop_reason, failure_reason = "range_high", "REPLAY_RANGE_LOW_STOP", "REPLAY_RANGE_EXPANSION_FAILED"
        elif setup in {("SF_POWER_HOUR_EXPANSION", "XL_RANGE_BREAK"), ("SF_KEY_LEVEL_BREAK", "XL_RANGE_BREAK")}:
            level_key, stop_reason, failure_reason = "reference_high", "REPLAY_LEVEL_STOP", "REPLAY_LEVEL_FAILURE"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get(level_key),
            stop_reason=stop_reason, failure_reason=failure_reason,
            cutoff_key="session_close_utc", cutoff_reason="REPLAY_SESSION_CLOSE",
        )

    def _qualifies(self, utc_time: datetime) -> bool:
        if 19 <= utc_time.hour <= 20:
            return True
        bucket = self._score(f"power-hour:{utc_time.isoformat()}", scale=100)
        return bucket >= 0.85
