"""Volatility Expansion scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.bull_flag import BullFlagPattern
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    SIM_RECTANGLE_MEASUREMENT,
    aware_time,
    replay_fill_follows_entry,
    covered_regular_session_window,
    confirmed_flag_break,
    confirmed_rectangle_break,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import first_synthetic_watchlist_symbol
from src.strategies.volatility_expansion.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class VolatilityExpansionReplayCandidate(IntradayReplayCandidate):
    """Replay an opening breakout with an explicit completed-bar baseline length."""

    baseline_bars: int


@dataclass(frozen=True)
class ExpansionResearchCandidate(VolatilityExpansionReplayCandidate):
    """Observe one explicitly selected directional expansion hypothesis in SIM."""

    method: str
    side: str
    previous_history: object = None


@dataclass(frozen=True)
class ExpansionDiscoveryCandidate(VolatilityExpansionReplayCandidate):
    """Discover the admissible expansion entries from supplied market observations."""

    previous_history: object = None


@dataclass(frozen=True)
class VolatilityExpansionCoilReplayCandidate(VolatilityExpansionReplayCandidate):
    """Measure a six-bar compression coil before confirming a local expansion break."""


@dataclass(frozen=True)
class VolatilityExpansionSqueezeReplayCandidate(VolatilityExpansionReplayCandidate):
    """Require measured contraction before expansion above the prior session high."""


@dataclass(frozen=True)
class VolatilityExpansionAccelerationReplayCandidate(VolatilityExpansionReplayCandidate):
    """Require successive expanding ranges into the same SIM high break."""


@dataclass(frozen=True)
class VolatilityExpansionRangeReplayCandidate(VolatilityExpansionReplayCandidate):
    """Require directional expansion through a completed local rectangle."""


@dataclass(frozen=True)
class VolatilityExpansionBullFlagReplayCandidate(VolatilityExpansionReplayCandidate):
    """Require directional range expansion through the prior bull flag."""


@dataclass(frozen=True)
class VolatilityExpansionTightFlagReplayCandidate(VolatilityExpansionBullFlagReplayCandidate):
    """Require the prior flag to narrow against its preceding impulse bars."""


class VolatilityExpansionStrategy(BaseStrategy):
    name = "VolatilityExpansionStrategy"
    trader_type = "VOLATILITY_EXPANSION"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._rectangle_pattern = RangeBreakoutPattern(measurement_policy=SIM_RECTANGLE_MEASUREMENT)
        self._flag_pattern = BullFlagPattern()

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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, VolatilityExpansionReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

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
                rationale="Synthetic Volatility Expansion simulation using a deterministic proxy score.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        if assessed_at is None or session_label not in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}:
            return []
        window = covered_regular_session_window(assessed_at)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
        accepted = {}
        for replay in candidates:
            quote = snapshots.get(replay.symbol)
            if isinstance(replay, (ExpansionResearchCandidate, ExpansionDiscoveryCandidate)):
                from .research_entry import measured_expansion_entry
                intent = measured_expansion_entry(self, replay, quote, assessed_at, window,
                                                 discover=isinstance(replay, ExpansionDiscoveryCandidate))
            elif opening_replay_window(assessed_at, session_label) is not None:
                intent = self._replay_entry(replay, quote, assessed_at, window)
            else:
                continue
            if intent is not None:
                intent.setup_metadata["entry_assessed_at_utc"] = assessed_at.isoformat()
                accepted.setdefault(replay.candidate.con_id, []).append(intent)
        intents = []
        for contract, choices in accepted.items():
            first = choices[0]
            if contract in self._replay_entries or any(choice != first for choice in choices[1:]):
                continue
            self._replay_entries.add(contract)
            intents.append(first)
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
        if type(length) is not int or not 3 <= length < len(bars):
            return None
        current = bars[-1]
        trigger_completed = fresh_trigger_bar_end(current, evidence, assessed_at)
        if trigger_completed is None:
            return None

        prior_bars = bars[:-1]
        baseline = prior_bars[-length:]
        reference_range = average_range(baseline)
        if (not isfinite(reference_range) or reference_range <= 0
                or any(bar.volume <= 0 for bar in baseline)
                or current.volume <= sum(bar.volume / length for bar in baseline)):
            return None
        local_range = isinstance(replay, VolatilityExpansionRangeReplayCandidate)
        family = "SF_RANGE_EXPANSION" if local_range else "SF_VOLATILITY_EXPANSION"
        detected = detect_setup_family(family, SetupContext(
            candles=bars[-(length + 1):], indicators={"avg_range": reference_range},
        ))
        if not detected.detected:
            return None

        prior_hod = max(bar.high for bar in prior_bars)
        coil = isinstance(replay, VolatilityExpansionCoilReplayCandidate)
        flag = isinstance(replay, VolatilityExpansionBullFlagReplayCandidate)
        structural_levels = {}
        pattern_name = "Volatility Expansion"
        if isinstance(replay, VolatilityExpansionAccelerationReplayCandidate):
            first, second = prior_bars[-2:]
            if not (0 < first.range < second.range < current.range
                    and first.close < second.close < current.close):
                return None
            pattern_name = "Multi-bar Acceleration"
            structural_levels = {"acceleration_ranges": [first.range, second.range, current.range]}
        if flag:
            family = "SF_BULL_FLAG"
            if length != 5 or not detect_setup_family(family, SetupContext(candles=prior_bars[-8:])).detected:
                return None
            pattern_name = "Bull Flag Expansion"
            if isinstance(replay, VolatilityExpansionTightFlagReplayCandidate):
                impulse = prior_bars[-8:-5]
                if len(impulse) != 3 or any(bar.volume <= 0 for bar in impulse):
                    return None
                impulse_range = average_range(impulse)
                if not isfinite(impulse_range) or impulse_range <= 0:
                    return None
                family, pattern_name = "SF_TIGHT_FLAG", "Tight Flag Expansion"
                context = SetupContext(candles=baseline, indicators={"avg_range": impulse_range})
                if not detect_setup_family(family, context).detected:
                    return None
            pattern = confirmed_flag_break(
                self._flag_pattern, symbol=row.symbol, bars=bars, formation=baseline,
                spread=quote.ask - quote.bid, assessed_at=assessed_at,
            )
            if pattern is None:
                return None
            anchor, stop = pattern.trigger_level, pattern.stop_level
            trigger_id = "XL_FLAG_BREAK"
            structural_levels = {"flag_resistance": anchor}
        elif coil or local_range:
            if length != SIM_RECTANGLE_MEASUREMENT.formation_bars or current.close <= current.open:
                return None
            if coil:
                family = "SF_COMPRESSION_COIL"
                if not detect_setup_family(family, SetupContext(candles=baseline)).detected:
                    return None
            pattern = confirmed_rectangle_break(
                self._rectangle_pattern, bars=bars, symbol=row.symbol, spread=quote.ask - quote.bid,
                assessed_at=assessed_at,
            )
            if pattern is None:
                return None
            anchor, stop = pattern.trigger_level, pattern.stop_level
            trigger_id = "XL_RANGE_BREAK"
            pattern_name = "Compression Coil Expansion" if coil else "Local Range Expansion"
            structural_levels = {"coil_high" if coil else "range_high": anchor}
        else:
            if isinstance(replay, VolatilityExpansionSqueezeReplayCandidate):
                family = "SF_VOLATILITY_SQUEEZE"
                contraction = detect_setup_family(family, SetupContext(candles=baseline))
                if not contraction.detected or current.close <= current.open:
                    return None
                pattern_name = "Volatility Squeeze Release"
            anchor, stop = prior_hod, min(bar.low for bar in baseline)
            setup = {
                "setup_family_id": "HOD_BREAK", "trigger_level": anchor,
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
            trigger_id = "XL_HOD_BREAK"
            if not trigger["trigger_ready_now"] or trigger["trigger_type"] != trigger_id:
                return None
        if not stop < anchor < quote.bid or current.low <= stop:
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None

        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=detected.confidence,
            rationale="Measured SIM volatility expansion above the frozen level. Exit settings are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol,
            pattern_name=pattern_name,
            setup_family_id=family, trigger_id=trigger_id,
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
                **structural_levels,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name or not replay_fill_follows_entry(intent, filled_at):
            return None
        metadata = intent.setup_metadata or {}
        if "expansion_method" in metadata:
            from .research_entry import expansion_exit
            return expansion_exit(intent, bar, assessed_at, filled_at)
        if intent.setup_family_id in {"SF_BULL_FLAG", "SF_TIGHT_FLAG"} and intent.trigger_id == "XL_FLAG_BREAK":
            failure_level = metadata.get("flag_resistance")
            failure_reason = "REPLAY_FLAG_RESISTANCE_LOSS"
        elif (intent.setup_family_id, intent.trigger_id) == ("SF_COMPRESSION_COIL", "XL_RANGE_BREAK"):
            failure_level = metadata.get("coil_high")
            failure_reason = "REPLAY_COIL_RESISTANCE_LOSS"
        elif (intent.setup_family_id, intent.trigger_id) == ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK"):
            failure_level = metadata.get("range_high")
            failure_reason = "REPLAY_LOCAL_RANGE_RESISTANCE_LOSS"
        elif intent.setup_family_id in {"SF_VOLATILITY_EXPANSION", "SF_VOLATILITY_SQUEEZE"} and intent.trigger_id == "XL_HOD_BREAK":
            failure_level = metadata.get("prior_hod")
            failure_reason = "REPLAY_EXPANSION_FAILURE"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at, failure_level=failure_level,
            stop_reason="REPLAY_BASELINE_LOW_STOP", failure_reason=failure_reason,
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del session_phase
        pseudo_vol = self._score(f"vol-expansion:{symbol}:{timestamp_utc}", scale=10_000)
        return pseudo_vol >= 0.42
