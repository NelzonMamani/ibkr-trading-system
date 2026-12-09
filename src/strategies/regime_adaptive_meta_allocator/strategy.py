"""Regime Adaptive Meta Allocator runner adapter."""

from __future__ import annotations

from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal


class RegimeAdaptiveMetaAllocatorStrategy(BaseStrategy):
    name = "RegimeAdaptiveMetaAllocatorStrategy"
    trader_type = "META"

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    def process_watchlist(
        self, *, watchlist: List[object], snapshots: dict, session_label: str,
        timestamp_utc: str, mode: RunMode, session_phase: str,
    ) -> List[TradeIntent]:
        print("[META_ALLOCATOR][BLOCK] reason=VALIDATED_STRATEGY_ALLOCATIONS_UNAVAILABLE")
        return []
