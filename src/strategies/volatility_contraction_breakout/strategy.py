"""Volatility Contraction Breakout strategy adapter."""

from __future__ import annotations

from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.watchlist_measurement import finite_measurement


class VolatilityContractionBreakoutStrategy(BaseStrategy):
    name = "VolatilityContractionBreakoutStrategy"
    trader_type = "VOLATILITY"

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
