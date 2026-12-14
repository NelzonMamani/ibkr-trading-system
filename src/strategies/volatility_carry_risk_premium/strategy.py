"""Volatility Carry Risk Premium strategy adapter."""

from __future__ import annotations

from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.watchlist_measurement import finite_measurement
from .research import assess_options


class VolatilityCarryRiskPremiumStrategy(BaseStrategy):
    name = "VolatilityCarryRiskPremiumStrategy"
    trader_type = "VOLATILITY"

    assess_options_offline = staticmethod(assess_options)

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _candidate(entry: object) -> object:
        if isinstance(entry, dict):
            return SimpleNamespace(
                symbol=entry.get("symbol"),
                iv_rank=entry.get("iv_rank"),
                realized_vol=entry.get("realized_vol"),
                implied_vol=entry.get("implied_vol"),
            )
        return entry

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        for entry in watchlist:
            candidate = self._candidate(entry)
            symbol = getattr(candidate, "symbol", None)
            if not isinstance(symbol, str) or not symbol.strip():
                continue
            iv_rank = finite_measurement(getattr(candidate, "iv_rank", None))
            realized_vol = finite_measurement(getattr(candidate, "realized_vol", None))
            implied_vol = finite_measurement(getattr(candidate, "implied_vol", None))
            if (iv_rank is not None and 0.7 <= iv_rank <= 1.0
                    and realized_vol is not None and realized_vol > 0
                    and implied_vol is not None and implied_vol >= 1.2 * realized_vol):
                print(f"[VOLATILITY_CARRY][BLOCK] symbol={symbol} reason=VOLATILITY_INSTRUMENT_UNQUALIFIED")
                break

        return []
