"""Shared utilities for continuation pullback validations."""

from __future__ import annotations

from datetime import timedelta
from math import isfinite


def qualified_pullback_rvol(rvol, spread, *, minimum_rvol: float, maximum_spread: float) -> float | None:
    """Return the measured RVOL when both required liquidity fields qualify."""
    if isinstance(rvol, bool) or isinstance(spread, bool):
        return None
    try:
        rvol = float(rvol)
        spread = float(spread)
    except (TypeError, ValueError, OverflowError):
        return None
    if isfinite(rvol) and rvol >= minimum_rvol and 0 <= spread <= maximum_spread:
        return rvol
    return None


def has_contiguous_candle_history(candles, bar_seconds: int) -> bool:
    """Check adjacent timestamps in an already validated source window."""
    def timestamp(candle):
        return candle.get("timestamp") if isinstance(candle, dict) else candle.timestamp

    step = timedelta(seconds=bar_seconds)
    return all(timestamp(current) - timestamp(previous) == step
               for previous, current in zip(candles, candles[1:]))


def compute_pullback_depth(impulse_high: float, pullback_low: float, impulse_range: float) -> float:
    return (impulse_high - pullback_low) / max(impulse_range, 1e-9)


def validate_pullback_depth(depth: float, max_depth: float = 0.65) -> bool:
    return depth < max_depth


def validate_volume_contraction(pullback_volume: float, impulse_volume: float) -> bool:
    return pullback_volume < impulse_volume


def compute_impulse_range(highs: list[float], lows: list[float]) -> float:
    return max(highs) - min(lows)


def is_shallow_pullback(depth: float) -> bool:
    return depth < 0.5


def is_moderate_pullback(depth: float) -> bool:
    return depth < 0.65


def reclaim_confirmed(prev_close: float, last_close: float, level: float) -> bool:
    return prev_close <= level and last_close > level
