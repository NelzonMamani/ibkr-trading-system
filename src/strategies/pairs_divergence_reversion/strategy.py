"""Pairs Divergence Reversion strategy adapter."""

from __future__ import annotations

from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.intraday_replay import aware_time
from src.strategies.common.watchlist_measurement import finite_measurement
from src.strategies.pairs_divergence_reversion.research import (
    NEGATIVE_SPREAD_EXTREME,
    PairedAdjustedCloseCandidate,
    measure_pair_spread_reentry,
)


from .setup_replay import PairSetupRequest, arbitrate_setups, assess_pair_setup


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
        requests = [item for item in watchlist if isinstance(item, PairSetupRequest)]
        if requests:
            assessed = aware_time(timestamp_utc)
            if mode == RunMode.SIM and assessed is not None:
                observations = (assess_pair_setup(request, assessed_at=assessed) for request in requests)
                for signal in arbitrate_setups(observations, as_of=assessed):
                    print(f"[PAIRS][SIM_OBSERVATION] left_con_id={signal.left_con_id} "
                          f"right_con_id={signal.right_con_id} setup={signal.family} method={signal.method} "
                          f"trigger={signal.trigger} direction={signal.direction} "
                          f"score={signal.scores[-1]:.6f}")
            return []
        research = [entry for entry in watchlist if isinstance(entry, PairedAdjustedCloseCandidate)]
        if research:
            assessed = aware_time(timestamp_utc)
            if mode == RunMode.SIM and assessed is not None:
                for candidate in research:
                    observation = measure_pair_spread_reentry(candidate, assessed_at=assessed)
                    if observation is not None:
                        print(
                            f"[PAIRS][SIM_OBSERVATION] left_con_id={observation.left_con_id} "
                            f"right_con_id={observation.right_con_id} setup=SF_SPREAD_REVERSION "
                            f"formation_end={observation.formation_end.isoformat()} "
                            f"formation_observed_at={observation.formation_observed_at.isoformat()} "
                            f"excursion_end={observation.excursion_end.isoformat()} "
                            f"reentry_end={observation.reentry_end.isoformat()} "
                            f"observed_at={observation.observed_at.isoformat()} "
                            f"hedge_ratio={observation.hedge_ratio:.8f} "
                            f"excursion_zscore={observation.excursion_zscore:.8f} "
                            f"reentry_zscore={observation.reentry_zscore:.8f} "
                            "reason=COORDINATED_PAIR_LIFECYCLE_UNAVAILABLE"
                        )
            return []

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
            if zscore is not None and zscore <= NEGATIVE_SPREAD_EXTREME and reversion is True:
                print(f"[PAIRS][BLOCK] symbol={symbol} reason=COORDINATED_PAIR_LIFECYCLE_UNAVAILABLE")
                break

        return []
