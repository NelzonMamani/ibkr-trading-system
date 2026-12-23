"""Volatility Contraction Breakout scaffold and measured offline replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.ibkr.market_data_client import HistoricalDataResult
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
    bound_adjusted_replay_daily_history,
    covered_replay_close_sessions,
    confirmed_flag_break,
    confirmed_rectangle_break,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    replay_fill_follows_entry,
    opening_replay_window,
    positive_number,
    validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbol
from src.strategies.common.watchlist_measurement import finite_measurement
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec
from src.strategies.volatility_contraction_breakout.weekly_base import WEEKLY_VARIANTS, weekly_levels
from src.strategies.volatility_contraction_breakout.shape_replay import measure_shape
from src.strategies.volatility_contraction_breakout.bands import measure_squeeze
from src.strategies.volatility_contraction_breakout.strategy_policy_v2 import POLICY_V2


_REPLAY_COIL = RangeMeasurementSpec(confirmation_window_bars=2)


@dataclass(frozen=True)
class VolatilityContractionReplayCandidate(IntradayReplayCandidate):
    """Bound compression by mean coil range divided by mean preceding range."""

    reference_bars: int
    maximum_compression_ratio: float


@dataclass(frozen=True)
class VolatilityShapeReplayCandidate(VolatilityContractionReplayCandidate):
    """One-minute analogues; use a declared formation window and shape."""
    shape: str
    formation_bars: int = 6


@dataclass(frozen=True)
class VolatilityBandWidthReplayCandidate(VolatilityContractionReplayCandidate):
    band_period: int = 20
    bandwidth_lookback: int = 5


@dataclass(frozen=True)
class VolatilityKeltnerReplayCandidate(VolatilityContractionReplayCandidate):
    band_period: int = 20


@dataclass(frozen=True)
class VolatilityCoilExpansionReplayCandidate(VolatilityContractionReplayCandidate):
    """Require a directional range expansion on the measured coil's breakout."""


@dataclass(frozen=True)
class VolatilityCompressionCoilReplayCandidate(VolatilityContractionReplayCandidate):
    """Require a progressively tighter horizontal range before breakout."""


@dataclass(frozen=True)
class VolatilityInsideBarReplayCandidate(VolatilityContractionReplayCandidate):
    """Measure successive nested bars before a break of their mother candle."""


@dataclass(frozen=True)
class VolatilityBullFlagReplayCandidate(VolatilityContractionReplayCandidate):
    """Require a completed bull-flag formation and an owned breakout."""


@dataclass(frozen=True)
class VolatilityFlagReclaimReplayCandidate(VolatilityBullFlagReplayCandidate):
    """Require a confirmed flag break, separate pivot test, and fresh reclaim."""


@dataclass(frozen=True)
class VolatilityTightFlagReplayCandidate(VolatilityBullFlagReplayCandidate):
    """Measure a narrow completed flag before a separately confirmed flag break."""


@dataclass(frozen=True)
class NarrowDayReplayCandidate(IntradayReplayCandidate):
    """Prior adjusted daily ranges and a next-session minute close confirmation."""

    daily_history: HistoricalDataResult
    variant: str


@dataclass(frozen=True)
class DailyVcpReplayCandidate(IntradayReplayCandidate):
    """Three contracting daily swings followed by a next-session pivot break."""

    daily_history: HistoricalDataResult


def _progressive_vcp_levels(days):
    # With one bar on either side, all swings are confirmed before the open.
    turns = []
    for index in range(1, len(days) - 1):
        left, bar, right = days[index - 1:index + 2]
        peak = bar.high > max(left.high, right.high)
        trough = bar.low < min(left.low, right.low)
        if peak and trough:
            return None  # The daily candle cannot order two intraday extremes.
        if peak or trough:
            turns.append((index, "peak" if peak else "trough"))
    if [kind for _, kind in turns[-6:]] != ["peak", "trough"] * 3:
        return None
    swings = turns[-6:]
    peaks = [days[index] for index, _ in swings[::2]]
    lows = [days[index] for index, _ in swings[1::2]]
    depths = [(peak.high - low.low) / peak.high for peak, low in zip(peaks, lows)]
    # Replay profile: prior advance, three progressively shallower pullbacks
    # into rising lows, reduced trough volume and recovery near the pivot.
    if not (days[0].close < peaks[0].close and lows[0].low < lows[1].low < lows[2].low
            and depths[0] > depths[1] > depths[2] > 0
            and lows[0].volume > lows[1].volume > lows[2].volume
            and days[-1].close > lows[2].close):
        return None
    pivot = max(day.high for day in days[swings[0][0]:])
    if days[-1].close < pivot * 0.95:
        return None
    return pivot, lows[2].low, {"daily_swing_depths": depths, "daily_trough_volumes": [low.volume for low in lows]}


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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, (VolatilityContractionReplayCandidate, NarrowDayReplayCandidate, DailyVcpReplayCandidate))]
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
        proposals_by_contract: dict[int, list[TradeIntent]] = {}
        for candidate in candidates:
            intent = self._replay_entry(candidate, snapshots.get(candidate.symbol), assessed_at, window)
            if intent is not None:
                proposals_by_contract.setdefault(candidate.candidate.con_id, []).append(intent)
        # Keep the first qualified contract whose proposals agree.
        for con_id, proposals in proposals_by_contract.items():
            first = proposals[0]
            if any(proposal != first or proposal.entry_price != first.entry_price for proposal in proposals[1:]):
                continue
            self._replay_entries.add(con_id)
            return [first]
        return []

    def _replay_entry(self, replay, quote, assessed_at, window):
        row = replay.candidate
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if isinstance(replay, (NarrowDayReplayCandidate, DailyVcpReplayCandidate)):
            if evidence is None or row.con_id in self._replay_entries:
                return None
            return self._multi_session_entry(replay, quote, evidence, assessed_at, window)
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
        shaped = isinstance(replay, VolatilityShapeReplayCandidate)
        if shaped:
            formation_length = replay.formation_bars
            if type(formation_length) is not int or formation_length < 6:
                return None
        reclaim = isinstance(replay, VolatilityFlagReclaimReplayCandidate)
        breakout_bars = bars[:-2] if reclaim else bars
        if len(breakout_bars) < length + formation_length + 1:
            return None
        breakout_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
        if breakout_end is None:
            return None

        formation = breakout_bars[-(formation_length + 1):-1]
        reference = breakout_bars[-(length + formation_length + 1):-(formation_length + 1)]
        measured_bars = formation[1:] if inside_bars else formation
        reference_range = average_range(reference)
        formation_range = average_range(measured_bars)
        if (not positive_number(reference_range) or not positive_number(formation_range)
                or any(bar.volume <= 0 for bar in reference) or any(bar.volume <= 0 for bar in formation)):
            return None
        contraction_ratio = formation_range / reference_range
        if contraction_ratio > ratio_limit:
            return None
        compression_coil = isinstance(replay, VolatilityCompressionCoilReplayCandidate)
        if compression_coil:
            if formation[-1].range >= formation[0].range:
                return None
            family = "SF_COMPRESSION_COIL"
            setup_context = SetupContext(candles=formation)
        elif tight_flag:
            family = "SF_TIGHT_FLAG"
            setup_context = SetupContext(candles=formation, indicators={"avg_range": reference_range})
        elif flag:
            family = "SF_BULL_FLAG"
            setup_context = SetupContext(candles=breakout_bars[-9:-1])
        else:
            family = "SF_VOLATILITY_CONTRACTION"
            setup_context = SetupContext(candles=formation)
        setup = detect_setup_family(family, setup_context)
        if not shaped and not setup.detected:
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

        squeeze = {}
        if isinstance(replay, (VolatilityBandWidthReplayCandidate, VolatilityKeltnerReplayCandidate)):
            variant = "BANDWIDTH" if isinstance(replay, VolatilityBandWidthReplayCandidate) else "KELTNER"
            squeeze = measure_squeeze(bars, variant, replay.band_period, getattr(replay, "bandwidth_lookback", 1))
            if squeeze is None:
                return None
            family = "SF_VOLATILITY_SQUEEZE"

        if shaped:
            shape = measure_shape(replay.shape, reference, formation, current)
            if shape is None:
                return None
            resistance, stop, confidence = shape.pivot, shape.stop, 0.70
            trigger_id, structure_key, name = "XL_RANGE_BREAK", "coil", shape.name
        elif inside_bars:
            if not self._confirmed_inside_bar_break(row.symbol, bars, formation, assessed_at):
                return None
            resistance, stop = formation[0].high, formation[0].low
            confidence = setup.confidence
            trigger_id, structure_key, name = "XL_RANGE_BREAK", "coil", "Inside Bar Sequence Breakout"
        else:
            if flag:
                pattern = confirmed_flag_break(
                    self._flag_pattern, symbol=row.symbol, bars=breakout_bars, formation=formation,
                    spread=quote.ask - quote.bid, assessed_at=(breakout_bars[-1].timestamp + timedelta(minutes=1) if reclaim else assessed_at),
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
                if compression_coil:
                    name = "Compression Coil Breakout"
            if squeeze:
                name = "BandWidth Squeeze Breakout" if variant == "BANDWIDTH" else "Keltner Squeeze Release"
            if pattern is None:
                return None
            resistance, stop, confidence = pattern.trigger_level, pattern.stop_level, pattern.confidence
        if reclaim:
            broken, test, recovery = bars[-3:]
            if not (stop < test.low <= resistance <= test.high and test.close <= resistance
                    and test.volume > 0 and test.volume < broken.volume
                    and recovery.low > stop and recovery.low >= test.low
                    and recovery.close > max(test.high, recovery.open)
                    and recovery.volume > test.volume):
                return None
            stop = test.low
            trigger_id, name = "XL_FLAG_RECLAIM", "Bull Flag Breakout Retest and Reclaim"
        if quote.bid <= (test.high if reclaim else resistance):
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None

        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=confidence,
            rationale=f"Measured SIM break above a completed {structure_key} that contracted against earlier bars.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol,
            pattern_name=name,
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P13:{row.con_id}:{breakout_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                **squeeze,
                "con_id": row.con_id,
                f"{structure_key}_start_utc": formation[0].timestamp.isoformat(),
                "entry_assessed_at_utc": assessed_at.isoformat(),
                "trigger_completed_at_utc": breakout_end.isoformat(),
                "reference_start_utc": reference[0].timestamp.isoformat(),
                "reference_mean_range": reference_range,
                **({"replay_pattern_id": replay.shape, "formation_timeframe": "1m"} if shaped else {}),
                f"{structure_key}_mean_range": formation_range,
                **({"breakout_range": current.range} if expansion else {}),
                **({"replay_pattern_id": "MCP_INSIDE_BAR_SEQUENCE",
                    "inside_bar_count": len(measured_bars), "mother_low": stop} if inside_bars else {}),
                **({"initial_breakout_utc": broken.timestamp.isoformat(), "retest_utc": test.timestamp.isoformat(),
                    "retest_high": test.high, "retest_low": test.low} if reclaim else {}),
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

    def _multi_session_entry(self, replay, quote, evidence, assessed_at, window):
        lookbacks = {"NR4": 4, "NR7": 7, "INSIDE_DAY": 2, "ID_NR4": 4, "ID_NR7": 7}
        progressive = isinstance(replay, DailyVcpReplayCandidate)
        variant = "DAILY_VCP" if progressive else replay.variant
        if not progressive and (type(variant) is not str or variant not in lookbacks.keys() | WEEKLY_VARIANTS):
            return None
        lookback = 20 if progressive else lookbacks.get(variant, 1)
        row, daily = replay.candidate, replay.daily_history
        receipt = bound_adjusted_replay_daily_history(daily, row=row, assessed_at=window.current_open)
        if (receipt is None or len(daily) < lookback or receipt[0] < window.previous_close
                or daily.contract_identity != replay.history.contract_identity
                or daily.request_id == replay.history.request_id or daily[-1].timestamp != window.previous_close):
            return None
        if variant in WEEKLY_VARIANTS:
            levels = weekly_levels(daily, window.current_open, variant)
            if levels is None:
                return None
            pivot, stop, setup_close = levels
            detail = {"weekly_base_variant": variant, "daily_range": pivot - stop}
        else:
            days = daily[-lookback:]
            if not covered_replay_close_sessions(tuple(day.timestamp for day in days)):
                return None
            if any(day.volume <= 0 or day.range <= 0 for day in days):
                return None
            if progressive:
                levels = _progressive_vcp_levels(days)
                if levels is None:
                    return None
                pivot, stop, detail = levels
                detail["daily_vcp_variant"] = variant
            else:
                narrow, mother = days[-1], days[-2]
                if any(narrow.range >= day.range for day in days[:-1]):
                    return None
                if variant in {"INSIDE_DAY", "ID_NR4", "ID_NR7"} and not (mother.low < narrow.low and narrow.high < mother.high):
                    return None
                pivot, stop = narrow.high, narrow.low
                detail = {"narrow_day_variant": variant, "daily_range": narrow.range}
            setup_close = days[-1].timestamp
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if len(bars) < 2:
            return None
        current = bars[-1]
        breakout_end = fresh_trigger_bar_end(current, evidence, assessed_at)
        if (breakout_end is None or min(bar.low for bar in bars) <= stop
                or any(bar.high > pivot for bar in bars[:-1])
                or current.open > pivot or current.close <= pivot
                or quote.bid <= pivot or current.volume <= bars[-2].volume):
            return None
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.70,
            rationale="Break of a frozen multi-session high on increasing volume.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol,
            pattern_name=variant, setup_family_id="SF_VOLATILITY_CONTRACTION", trigger_id="XL_RANGE_BREAK",
            decision_id=f"P13:{row.con_id}:{breakout_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id,
                "daily_setup_close_utc": setup_close.isoformat(), "daily_history_request_id": daily.request_id,
                "daily_high": pivot, **detail,
                "entry_assessed_at_utc": assessed_at.isoformat(),
                "trigger_completed_at_utc": breakout_end.isoformat(), "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_target_r": replay.target_r, "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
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
        if not replay_fill_follows_entry(intent, filled_at):
            return None
        if intent.strategy_name != self.name:
            return None
        if (intent.setup_family_id == "SF_VOLATILITY_CONTRACTION" and intent.trigger_id == "XL_RANGE_BREAK"
                and (intent.setup_metadata or {}).get("daily_vcp_variant") == "DAILY_VCP"):
            resistance_key, stop_reason, failure_reason = "daily_high", "REPLAY_DAILY_VCP_STOP", "REPLAY_DAILY_VCP_FAILED"
        elif (intent.setup_family_id == "SF_VOLATILITY_CONTRACTION" and intent.trigger_id == "XL_RANGE_BREAK"
                and (intent.setup_metadata or {}).get("narrow_day_variant") in ("NR4", "NR7", "INSIDE_DAY", "ID_NR4", "ID_NR7")):
            resistance_key, stop_reason, failure_reason = "daily_high", "REPLAY_NARROW_DAY_STOP", "REPLAY_NARROW_DAY_FAILED"
        elif intent.setup_family_id == "SF_BULL_FLAG" and intent.trigger_id == "XL_FLAG_RECLAIM":
            resistance_key = "flag_resistance"
            stop_reason, failure_reason = "REPLAY_FLAG_RETEST_LOW_STOP", "REPLAY_FLAG_RECLAIM_FAILED"
        elif (intent.setup_family_id == "SF_VOLATILITY_CONTRACTION" and intent.trigger_id == "XL_RANGE_BREAK"
              and (intent.setup_metadata or {}).get("weekly_base_variant") in WEEKLY_VARIANTS):
            resistance_key, stop_reason, failure_reason = "daily_high", "REPLAY_WEEKLY_BASE_STOP", "REPLAY_WEEKLY_BASE_FAILED"
        elif intent.setup_family_id == "SF_TIGHT_FLAG" and intent.trigger_id == "XL_FLAG_BREAK":
            resistance_key = "flag_resistance"
            stop_reason, failure_reason = "REPLAY_TIGHT_FLAG_LOW_STOP", "REPLAY_TIGHT_FLAG_FAILED"
        elif intent.setup_family_id == "SF_BULL_FLAG" and intent.trigger_id == "XL_FLAG_BREAK":
            resistance_key = "flag_resistance"
            stop_reason, failure_reason = "REPLAY_BULL_FLAG_LOW_STOP", "REPLAY_BULL_FLAG_FAILED"
        elif (intent.setup_family_id in {"SF_VOLATILITY_CONTRACTION", "SF_RANGE_EXPANSION", "SF_COMPRESSION_COIL", "SF_VOLATILITY_SQUEEZE"}
              and intent.trigger_id == "XL_RANGE_BREAK"):
            resistance_key, stop_reason, failure_reason = "coil_resistance", "REPLAY_COIL_LOW_STOP", "REPLAY_COIL_BREAK_FAILED"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get(resistance_key),
            stop_reason=stop_reason, failure_reason=failure_reason,
        )
