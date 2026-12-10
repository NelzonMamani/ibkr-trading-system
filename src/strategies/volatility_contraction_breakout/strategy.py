"""Volatility Contraction Breakout scaffold and measured offline replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from types import SimpleNamespace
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
from src.strategies.common.candles.multi_candle import detect_inside_bar
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    aware_time,
    confirmed_flag_break,
    confirmed_rectangle_break,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    positive_number,
    validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbol
from src.strategies.common.watchlist_measurement import finite_measurement
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec
from src.strategies.volatility_contraction_breakout.strategy_policy_v2 import POLICY_V2


_REPLAY_COIL = RangeMeasurementSpec(confirmation_window_bars=2)


@dataclass(frozen=True)
class VolatilityContractionReplayCandidate(IntradayReplayCandidate):
    """Bound compression by mean coil range divided by mean preceding range."""

    reference_bars: int
    maximum_compression_ratio: float


@dataclass(frozen=True)
class VolatilityCoilExpansionReplayCandidate(VolatilityContractionReplayCandidate):
    """Require a directional range expansion on the measured coil's breakout."""


@dataclass(frozen=True)
class VolatilityInsideBarReplayCandidate(VolatilityContractionReplayCandidate):
    """Measure successive nested bars before a break of their mother candle."""


@dataclass(frozen=True)
class VolatilityBullFlagReplayCandidate(VolatilityContractionReplayCandidate):
    """Require a completed bull-flag formation and an owned breakout."""


@dataclass(frozen=True)
class VolatilityTightFlagReplayCandidate(VolatilityBullFlagReplayCandidate):
    """Measure a narrow completed flag before a separately confirmed flag break."""


class VolatilityContractionBreakoutStrategy(BaseStrategy):
    name = "VolatilityContractionBreakoutStrategy"
    trader_type = "VOLATILITY"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._range_pattern = RangeBreakoutPattern(measurement_policy=_REPLAY_COIL)
        self._flag_pattern = BullFlagPattern()

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(
                symbol=entry.get("symbol"),
                contraction_pct=entry.get("contraction_pct"),
                breakout_volume_ratio=entry.get("breakout_volume_ratio"),
                breakout_triggered=entry.get("breakout_triggered"),
            )
        return entry

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            print("[VOLATILITY_CONTRACTION][BLOCK] reason=BREAKOUT_EVIDENCE_UNVERIFIED")
            return []

        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            replay_candidates = [entry for entry in watchlist if isinstance(entry, VolatilityContractionReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        intents: List[TradeIntent] = []
        for entry in watchlist:
            candidate = self._candidate(entry)
            symbol = synthetic_watchlist_symbol(candidate, canonical=False)
            if not symbol:
                continue
            contraction_pct = finite_measurement(getattr(candidate, "contraction_pct", None))
            breakout_volume_ratio = finite_measurement(getattr(candidate, "breakout_volume_ratio", None))
            breakout_triggered = getattr(candidate, "breakout_triggered", None)
            if (contraction_pct is not None and 0 < contraction_pct <= 2.0
                    and breakout_triggered is True
                    and breakout_volume_ratio is not None and breakout_volume_ratio >= 1.5):
                intents.append(
                    TradeIntent(
                        symbol=symbol,
                        direction="LONG",
                        strategy_name=self.name,
                        confidence=0.72,
                        rationale="Synthetic fixture: Volatility contraction resolved upward with breakout volume confirmation.",
                        trader_type=self.trader_type,
                        synthetic=True,
                    )
                )
                break

        return intents

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
        for candidate in candidates:
            intent = self._replay_entry(candidate, snapshots.get(candidate.symbol), assessed_at, window)
            if intent is not None:
                return [intent]
        return []

    def _replay_entry(self, replay, quote, assessed_at, window):
        row = replay.candidate
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        length = replay.reference_bars
        ratio_limit = replay.maximum_compression_ratio
        if (evidence is None or row.con_id in self._replay_entries or type(length) is not int or length < 3
                or not positive_number(ratio_limit) or ratio_limit >= 1):
            return None
        bars = contiguous_regular_bars(replay.history, window.current_open)
        flag = isinstance(replay, VolatilityBullFlagReplayCandidate)
        tight_flag = isinstance(replay, VolatilityTightFlagReplayCandidate)
        inside_bars = isinstance(replay, VolatilityInsideBarReplayCandidate)
        formation_length = 5 if flag else _REPLAY_COIL.formation_bars
        if len(bars) < length + formation_length + 1:
            return None
        breakout_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
        if breakout_end is None:
            return None

        formation = bars[-(formation_length + 1):-1]
        reference = bars[-(length + formation_length + 1):-(formation_length + 1)]
        measured_bars = formation[1:] if inside_bars else formation
        reference_range = average_range(reference)
        formation_range = average_range(measured_bars)
        if (not positive_number(reference_range) or not positive_number(formation_range)
                or any(bar.volume <= 0 for bar in reference) or any(bar.volume <= 0 for bar in formation)):
            return None
        contraction_ratio = formation_range / reference_range
        if contraction_ratio > ratio_limit:
            return None
        if tight_flag:
            family = "SF_TIGHT_FLAG"
            setup_context = SetupContext(candles=formation, indicators={"avg_range": reference_range})
        elif flag:
            family = "SF_BULL_FLAG"
            setup_context = SetupContext(candles=bars[-9:-1])
        else:
            family = "SF_VOLATILITY_CONTRACTION"
            setup_context = SetupContext(candles=formation)
        setup = detect_setup_family(family, setup_context)
        if not setup.detected:
            return None

        current = bars[-1]
        expansion = isinstance(replay, VolatilityCoilExpansionReplayCandidate)
        if expansion:
            family = "SF_RANGE_EXPANSION"
            measured = detect_setup_family(
                family, SetupContext(candles=[current], indicators={"avg_range": formation_range}),
            )
            if not measured.detected or current.close <= current.open:
                return None

        if inside_bars:
            if not self._confirmed_inside_bar_break(row.symbol, bars, formation, assessed_at):
                return None
            resistance, stop = formation[0].high, formation[0].low
            confidence = setup.confidence
            trigger_id, structure_key, name = "XL_RANGE_BREAK", "coil", "Inside Bar Sequence Breakout"
        else:
            if flag:
                pattern = confirmed_flag_break(
                    self._flag_pattern, symbol=row.symbol, bars=bars, formation=formation,
                    spread=quote.ask - quote.bid, assessed_at=assessed_at,
                )
                trigger_id, structure_key = "XL_FLAG_BREAK", "flag"
                name = "Tight Flag Breakout" if tight_flag else "Bull Flag Breakout"
            else:
                pattern = confirmed_rectangle_break(
                    self._range_pattern, bars=bars, symbol=row.symbol, spread=quote.ask - quote.bid,
                    assessed_at=assessed_at,
                )
                trigger_id, structure_key = "XL_RANGE_BREAK", "coil"
                name = "Coil Range Expansion" if expansion else "Volatility Contraction Breakout"
            if pattern is None:
                return None
            resistance, stop, confidence = pattern.trigger_level, pattern.stop_level, pattern.confidence
        if quote.bid <= resistance:
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None

        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=confidence,
            rationale=f"Measured SIM break above a completed {structure_key} that contracted against earlier bars.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol,
            pattern_name=name,
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P13:{row.con_id}:{breakout_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id,
                f"{structure_key}_start_utc": formation[0].timestamp.isoformat(),
                "trigger_completed_at_utc": breakout_end.isoformat(),
                "reference_start_utc": reference[0].timestamp.isoformat(),
                "reference_mean_range": reference_range,
                f"{structure_key}_mean_range": formation_range,
                **({"breakout_range": current.range} if expansion else {}),
                **({"replay_pattern_id": "MCP_INSIDE_BAR_SEQUENCE",
                    "inside_bar_count": len(measured_bars), "mother_low": stop} if inside_bars else {}),
                "compression_ratio": contraction_ratio,
                "maximum_compression_ratio": ratio_limit,
                f"{structure_key}_resistance": resistance,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    @staticmethod
    def _confirmed_inside_bar_break(symbol: str, bars: list[Candle], formation: list[Candle],
                                    assessed_at: datetime) -> bool:
        mother, current = formation[0], bars[-1]
        if current.close <= current.open:
            return False
        if any(inner.range >= outer.range or detect_inside_bar([outer, inner]) is None
               for outer, inner in zip(formation, formation[1:])):
            return False
        # The mother candle owns the levels. Use only its nested bars for the
        # canonical range trigger's execution-volume baseline.
        confirmation_start = formation[-1].timestamp + timedelta(minutes=1)
        setup = {
            "setup_family_id": "RANGE_BREAK",
            "trigger_level": mother.high,
            "stop_level": mother.low,
            "invalidation_level": mother.low,
            "source": "canonical_pattern_result",
            "setup_metadata": {
                "range_high": mother.high,
                "range_low": mother.low,
                "formation_start_timestamp": formation[1].timestamp,
                "confirmation_start_timestamp": confirmation_start,
                "confirmation_expiry_timestamp": confirmation_start + timedelta(
                    minutes=_REPLAY_COIL.confirmation_window_bars,
                ),
            },
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=symbol, candles=bars, setups=[setup], levels={}, structure={},
        )
        return trigger["trigger_ready_now"] is True and trigger["trigger_type"] == "BREAKOUT_HIGH"

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name:
            return None
        if intent.setup_family_id == "SF_TIGHT_FLAG" and intent.trigger_id == "XL_FLAG_BREAK":
            resistance_key = "flag_resistance"
            stop_reason, failure_reason = "REPLAY_TIGHT_FLAG_LOW_STOP", "REPLAY_TIGHT_FLAG_FAILED"
        elif intent.setup_family_id == "SF_BULL_FLAG" and intent.trigger_id == "XL_FLAG_BREAK":
            resistance_key = "flag_resistance"
            stop_reason, failure_reason = "REPLAY_BULL_FLAG_LOW_STOP", "REPLAY_BULL_FLAG_FAILED"
        elif (intent.setup_family_id in {"SF_VOLATILITY_CONTRACTION", "SF_RANGE_EXPANSION"}
              and intent.trigger_id == "XL_RANGE_BREAK"):
            resistance_key, stop_reason, failure_reason = "coil_resistance", "REPLAY_COIL_LOW_STOP", "REPLAY_COIL_BREAK_FAILED"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get(resistance_key),
            stop_reason=stop_reason, failure_reason=failure_reason,
        )
