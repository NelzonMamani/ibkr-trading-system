"""Volatility Contraction Breakout scaffold and measured offline replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    aware_time,
    confirmed_rectangle_break,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    positive_number,
    validate_replay_evidence,
)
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


class VolatilityContractionBreakoutStrategy(BaseStrategy):
    name = "VolatilityContractionBreakoutStrategy"
    trader_type = "VOLATILITY"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._range_pattern = RangeBreakoutPattern(measurement_policy=_REPLAY_COIL)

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
            symbol = getattr(candidate, "symbol", None)
            if not symbol:
                continue
            contraction_pct = finite_measurement(getattr(candidate, "contraction_pct", None))
            breakout_volume_ratio = finite_measurement(getattr(candidate, "breakout_volume_ratio", None))
            breakout_triggered = getattr(candidate, "breakout_triggered", None)
            if (contraction_pct is not None and contraction_pct != 0 and contraction_pct <= 2.0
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
        coil_length = _REPLAY_COIL.formation_bars
        if len(bars) < length + coil_length + 1:
            return None
        breakout_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
        if breakout_end is None:
            return None

        coil = bars[-(coil_length + 1):-1]
        reference = bars[-(length + coil_length + 1):-(coil_length + 1)]
        reference_range = average_range(reference)
        coil_range = average_range(coil)
        if (not positive_number(reference_range) or not positive_number(coil_range)
                or any(bar.volume <= 0 for bar in reference) or any(bar.volume <= 0 for bar in coil)):
            return None
        contraction_ratio = coil_range / reference_range
        family = "SF_VOLATILITY_CONTRACTION"
        if (contraction_ratio > ratio_limit
                or not detect_setup_family(family, SetupContext(candles=coil)).detected):
            return None

        current = bars[-1]
        expansion = isinstance(replay, VolatilityCoilExpansionReplayCandidate)
        if expansion:
            family = "SF_RANGE_EXPANSION"
            measured = detect_setup_family(
                family, SetupContext(candles=[current], indicators={"avg_range": coil_range}),
            )
            if not measured.detected or current.close <= current.open:
                return None

        pattern = confirmed_rectangle_break(
            self._range_pattern, bars=bars, symbol=row.symbol, spread=quote.ask - quote.bid,
            assessed_at=assessed_at,
        )
        if pattern is None or quote.bid <= pattern.trigger_level:
            return None
        resistance, stop = pattern.trigger_level, pattern.stop_level
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None

        self._replay_entries.add(row.con_id)
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=pattern.confidence,
            rationale="Measured SIM break above a completed coil that contracted against earlier bars.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol,
            pattern_name="Coil Range Expansion" if expansion else "Volatility Contraction Breakout",
            setup_family_id=family, trigger_id="XL_RANGE_BREAK",
            decision_id=f"P13:{row.con_id}:{breakout_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id,
                "coil_start_utc": coil[0].timestamp.isoformat(),
                "trigger_completed_at_utc": breakout_end.isoformat(),
                "reference_start_utc": reference[0].timestamp.isoformat(),
                "reference_mean_range": reference_range,
                "coil_mean_range": coil_range,
                **({"breakout_range": current.range} if expansion else {}),
                "compression_ratio": contraction_ratio,
                "maximum_compression_ratio": ratio_limit,
                "coil_resistance": resistance,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if (intent.strategy_name != self.name or intent.setup_family_id not in {"SF_VOLATILITY_CONTRACTION", "SF_RANGE_EXPANSION"}
                or intent.trigger_id != "XL_RANGE_BREAK"):
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("coil_resistance"),
            stop_reason="REPLAY_COIL_LOW_STOP", failure_reason="REPLAY_COIL_BREAK_FAILED",
        )
