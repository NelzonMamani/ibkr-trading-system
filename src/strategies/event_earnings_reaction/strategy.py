"""Event Earnings Reaction strategy adapter."""

from __future__ import annotations

from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbol


class EventEarningsReactionStrategy(BaseStrategy):
    name = "EventEarningsReactionStrategy"
    trader_type = "EVENT"

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(
                earnings_surprise=entry.get("earnings_surprise"),
                gap_pct=entry.get("gap_pct"),
                relative_volume=entry.get("relative_volume"),
                rvol=entry.get("rvol"),
            )
        return entry

    def process_watchlist(
        self,
        *,
        watchlist: List[object],
        snapshots: dict,
        session_label: str,
        timestamp_utc: str,
        mode: RunMode,
        session_phase: str,
    ) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            print("[EVENT][BLOCK] reason=EARNINGS_EVENT_UNVERIFIED")
            return []

        intents: List[TradeIntent] = []
        for entry in watchlist:
            symbol = synthetic_watchlist_symbol(entry)
            if not symbol:
                continue
            candidate = self._candidate(entry)
            relative_volume = getattr(candidate, "relative_volume", None)
            if relative_volume is None:
                relative_volume = getattr(candidate, "rvol", None)
            measurements = (
                getattr(candidate, "earnings_surprise", None),
                getattr(candidate, "gap_pct", None),
                relative_volume,
            )
            if any(isinstance(value, bool) for value in measurements):
                continue
            try:
                surprise, gap_pct, rvol = map(float, measurements)
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(map(isfinite, (surprise, gap_pct, rvol))):
                continue
            has_signal = surprise >= 0.05 and gap_pct >= 2.0 and rvol >= 1.5
            if has_signal:
                intents.append(
                    TradeIntent(
                        symbol=symbol,
                        direction="LONG",
                        strategy_name=self.name,
                        confidence=0.74,
                        rationale="Synthetic fixture: Post-earnings upside surprise with gap and volume confirmation.",
                        trader_type=self.trader_type,
                        synthetic=True,
                    )
                )
                break

        return intents
