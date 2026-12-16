"""Pattern base class and logging helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from src.strategies.ross_momentum.patterns.pattern_inputs import PatternInputs
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult


class PatternBase(ABC):
    observation_only: bool = False
    name: str
    pattern_id: str = ""
    family: PatternFamily
    direction_bias: Direction

    @abstractmethod
    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        """Evaluate pattern deterministically and return a PatternResult."""

    def _rejected(
        self,
        reason: str,
        inputs: PatternInputs,
        confidence: float = 0.0,
        direction: Optional[Direction] = None,
    ) -> PatternResult:
        dir_value = direction or self.direction_bias
        rationale = f"Rejected: {reason}"
        if not self.observation_only:
            print(
                f"[PATTERN] {inputs.symbol} {self.name} not detected (reason={reason})"
            )
        return PatternResult(
            setup_id=self.pattern_id or self.name,
            pattern_name=self.name,
            pattern_family=self.family,
            detected=False,
            direction=dir_value,
            confidence=confidence,
            setup_quality_tags=[],
            tags=[],
            entry_zone=None,
            stop_suggestion=None,
            target_suggestion=None,
            rationale_text=rationale,
            risk_flags=[],
            data_quality_flags=inputs.data_quality_flags,
            rejection_reason=reason,
            session_valid=inputs.session_context.value in {"PRE", "REGULAR", "AFTER"},
        )

    def _infer_trigger_level(self, inputs: PatternInputs, direction: Direction) -> float | None:
        levels = inputs.levels
        key_levels = levels.key_levels or {}
        if direction == Direction.SHORT:
            candidates = [
                key_levels.get("PULLBACK_LOW"),
                key_levels.get("MICRO_PULLBACK_LOW"),
                levels.premarket_low,
                levels.lod,
                min((c.low for c in inputs.candles), default=None),
            ]
        else:
            candidates = [
                key_levels.get("PULLBACK_HIGH"),
                key_levels.get("MICRO_PULLBACK_HIGH"),
                levels.premarket_high,
                levels.hod,
                max((c.high for c in inputs.candles), default=None),
            ]
        for value in candidates:
            if value is not None:
                return float(value)
        return None

    def _infer_stop_level(self, inputs: PatternInputs, direction: Direction, trigger_level: float | None) -> float | None:
        levels = inputs.levels
        key_levels = levels.key_levels or {}
        if direction == Direction.SHORT:
            candidates = [
                key_levels.get("PULLBACK_HIGH"),
                key_levels.get("MICRO_PULLBACK_HIGH"),
                levels.premarket_high,
                levels.hod,
                inputs.indicators.ema20,
                inputs.indicators.vwap,
                max((c.high for c in inputs.candles), default=None),
            ]
            fallback_delta = 0.01
            if trigger_level is not None:
                return float(next((c for c in candidates if c is not None), trigger_level + fallback_delta))
        else:
            candidates = [
                key_levels.get("PULLBACK_LOW"),
                key_levels.get("MICRO_PULLBACK_LOW"),
                levels.premarket_low,
                levels.lod,
                inputs.indicators.ema20,
                inputs.indicators.vwap,
                min((c.low for c in inputs.candles), default=None),
            ]
            fallback_delta = 0.01
            if trigger_level is not None:
                return float(next((c for c in candidates if c is not None), trigger_level - fallback_delta))
        return float(next((c for c in candidates if c is not None), 0.0)) if candidates else None

    def _detected(
        self,
        inputs: PatternInputs,
        direction: Direction,
        confidence: float,
        rationale: str,
        entry_zone: Optional[str] = None,
        stop_suggestion: Optional[str] = None,
        target_suggestion: Optional[str] = None,
        setup_quality_tags: Optional[list[str]] = None,
        risk_flags: Optional[list[str]] = None,
        trigger_level: float | None = None,
        stop_level: float | None = None,
    ) -> PatternResult:
        setup_quality_tags = setup_quality_tags or []
        risk_flags = risk_flags or []
        vwap = inputs.indicators.vwap
        if vwap is not None and inputs.candles:
            last_close = inputs.candles[-1].close
            setup_quality_tags.append("VWAP_ABOVE" if last_close >= vwap else "VWAP_BELOW")
        if not self.observation_only:
            print(
                f"[PATTERN] {inputs.symbol} {self.name} DETECTED {direction.value} "
                f"conf={confidence:.2f}"
            )
            for line in rationale.split("\n"):
                print(f"  - {line}")
        if trigger_level is None:
            trigger_level = self._infer_trigger_level(inputs, direction)
        if stop_level is None:
            stop_level = self._infer_stop_level(inputs, direction, trigger_level)
        return PatternResult(
            setup_id=self.pattern_id or self.name,
            pattern_name=self.name,
            pattern_family=self.family,
            detected=True,
            direction=direction,
            confidence=confidence,
            setup_quality_tags=setup_quality_tags,
            tags=setup_quality_tags,
            entry_zone=entry_zone,
            stop_suggestion=stop_suggestion,
            target_suggestion=target_suggestion,
            rationale_text=rationale,
            risk_flags=risk_flags,
            data_quality_flags=inputs.data_quality_flags,
            session_valid=inputs.session_context.value in {"PRE", "REGULAR", "AFTER"},
            trigger_type=f"{(self.pattern_id or self.name).upper()}_TRIGGER",
            trigger_level=trigger_level,
            stop_level=stop_level,
            invalidation_level=stop_level,
        )
