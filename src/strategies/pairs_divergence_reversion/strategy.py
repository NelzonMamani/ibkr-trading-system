"""Pairs Divergence Reversion strategy adapter."""

from __future__ import annotations

from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.watchlist_measurement import finite_measurement


class PairsDivergenceReversionStrategy(BaseStrategy):
    name = "PairsDivergenceReversionStrategy"
    trader_type = "PAIRS"

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(
                symbol=entry.get("symbol"),
                pair_symbol=entry.get("pair_symbol"),
                zscore=entry.get("zscore"),
                spread_reversion_signal=entry.get("spread_reversion_signal"),
            )
        return entry

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        intents: List[TradeIntent] = []
        for entry in watchlist:
            candidate = self._candidate(entry)
            symbol = getattr(candidate, "symbol", None)
            pair_symbol = getattr(candidate, "pair_symbol", None)
            if not isinstance(symbol, str) or not symbol.strip():
                continue
            if (not isinstance(pair_symbol, str) or not pair_symbol.strip()
                    or pair_symbol.strip().upper() == symbol.strip().upper()):
                continue
            zscore = finite_measurement(getattr(candidate, "zscore", None))
            reversion = getattr(candidate, "spread_reversion_signal", None)
            if zscore is not None and zscore <= -2.0 and reversion is True:
                intents.append(
                    TradeIntent(
                        symbol=symbol,
                        direction="LONG",
                        strategy_name=self.name,
                        confidence=0.73,
                        rationale="Pair spread divergence reached extreme and reverted toward mean.",
                        trader_type=self.trader_type,
                    )
                )
                break

        return intents
