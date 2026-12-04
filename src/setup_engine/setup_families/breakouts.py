"""Shared breakout setup family implementations."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from math import isfinite
from statistics import mean
from typing import List

from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
from src.strategies.common.patterns.pattern_orb import detect_orb
from src.strategies.common.patterns.pattern_premarket_high_break import detect_premarket_high_break
from src.strategies.common.patterns.pullback_utils import has_contiguous_candle_history
from src.strategies.ross_momentum.patterns.pattern_base import PatternBase
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from src.strategies.ross_momentum.patterns.pattern_inputs import PatternInputs, _timeframe_provenance
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult
from src.strategies.ross_momentum.policy.pattern_input_policy import PatternInputPolicy
from src.strategies.strategy_contracts import SessionContext


def _avg_volume(candles: List, lookback: int = 5) -> float:
    if len(candles) < 1:
        return 0.0
    sample = candles[-lookback:] if len(candles) >= lookback else candles
    return mean(candle.volume for candle in sample)


class PremarketHighBreakPattern(PatternBase):
    pattern_id = "P_PREMARKET_HIGH_BREAK"
    name = "Premarket High Break"
    family = PatternFamily.BREAKOUT
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        return detect_premarket_high_break(inputs)


class OpeningRangeBreakoutPattern(PatternBase):
    pattern_id = "P_ORB"
    name = "Opening Range Breakout"
    family = PatternFamily.BREAKOUT
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        return detect_orb(inputs)


class ConsolidationBreakoutPattern(PatternBase):
    pattern_id = "P_CONSOLIDATION_BREAK"
    name = "Consolidation Breakout"
    family = PatternFamily.RANGE
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        candles = list(inputs.candles)
        clock = inputs.observed_at_utc
        if clock is not None and not isinstance(clock, datetime):
            return self._rejected("INVALID_CANDLE_TIMESTAMPS", inputs)
        rejection = abcd_candle_rejection(candles, observed_at_utc=clock,
                                         require_clock=bool(inputs.timeframe_provenance))
        if rejection:
            return self._rejected(rejection, inputs)
        if clock is not None:
            try:
                request = resolve_intraday_timeframe_request(
                    timeframe=inputs.primary_timeframe, requested_bars=len(candles))
            except ValueError:
                return self._rejected("INVALID_STRUCTURE_TIMEFRAME", inputs)
            candles = [c for c in candles if c.timestamp+timedelta(seconds=request.bar_seconds) <= clock]
        if len(candles) < 8:
            return self._rejected("insufficient candles", inputs)
        if clock is not None:
            status = _timeframe_provenance(candles, request.logical_timeframe,
                PatternInputPolicy.from_policy_v2(), symbol=inputs.symbol, now_utc=clock)
            if status != "PRESENT":
                return self._rejected("completed_source_"+status.lower(), inputs)
            if not has_contiguous_candle_history(candles[-6:-1], request.bar_seconds):
                return self._rejected("gapped_consolidation_structure", inputs)
        # This family has no Flat Top spread/RVOL cutoffs. Preserve optional
        # component fields and existing quantitative gates; supplied metrics
        # still must be finite, nonnegative observations rather than NaN/Inf.
        for field in ("spread", "rvol"):
            value = getattr(inputs.liquidity_context, field, None)
            if value is None:
                continue
            try:
                numeric = float(value)
            except (TypeError, ValueError, OverflowError):
                return self._rejected("invalid_liquidity_"+field, inputs)
            if isinstance(value, bool) or not isfinite(numeric) or numeric < 0:
                return self._rejected("invalid_liquidity_"+field, inputs)
        inputs = replace(inputs, candles=candles)
        consolidation = candles[-6:-1]
        last = candles[-1]
        range_high = max(c.high for c in consolidation)
        range_low = min(c.low for c in consolidation)
        range_width = range_high - range_low
        if range_width <= 0:
            return self._rejected("invalid consolidation range", inputs)
        if range_width > (range_high * 0.01):
            return self._rejected("consolidation too wide", inputs)
        if last.close <= range_high:
            return self._rejected("no breakout from consolidation", inputs)

        volume_avg = _avg_volume(candles)
        volume_ok = last.volume >= volume_avg
        confidence = 0.67 if volume_ok else 0.55
        tags = ["tight_consolidation", "volume_confirmed" if volume_ok else "volume_soft"]
        rationale = (
            "Tight consolidation followed by breakout.\n"
            f"Range high={range_high:.2f}, range width={range_width:.4f}."
        )
        result = self._detected(
            inputs,
            direction=Direction.LONG,
            confidence=confidence,
            rationale=rationale,
            entry_zone="Break above consolidation high",
            stop_suggestion="Below consolidation low",
            target_suggestion="Range expansion",
            setup_quality_tags=tags,
        )

        return replace(
            result, setup_family_id="CONSOLIDATION_BREAKOUT",
            trigger_type="RANGE_BREAK", trigger_level=float(range_high),
            stop_level=float(range_low), invalidation_level=float(range_low),
            setup_metadata={"breakout_volume_confirmed": volume_ok},
        )
