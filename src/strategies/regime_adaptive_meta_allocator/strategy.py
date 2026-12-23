"""Regime Adaptive Meta Allocator runner and SIM settlement research."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from math import isfinite
from typing import List, TYPE_CHECKING

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.models.data_models import PatternResult, TradeIntent
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.intraday_replay import aware_time
from src.utils.time_utils import to_ny_time
from src.strategies.common.intraday_replay import covered_regular_session_window
from .meta_policy import MetaRequest, evaluate_meta

if TYPE_CHECKING:
    from src.core.sim_market_replay import SimReplayTrade


@dataclass(frozen=True)
class SimSettlementCohort:
    trades: tuple[SimReplayTrade, ...]


@dataclass(frozen=True)
class SimSleeveSettlementObservation:
    strategy_owner: str
    settled_trades: int
    gross_realised_pnl: Decimal


def measure_sim_sleeve_settlements(
        cohort: SimSettlementCohort, *, assessed_at: datetime,
) -> tuple[SimSleeveSettlementObservation, ...]:
    """Summarize closed SIM receipts at a timestamp, without estimating allocation."""
    # The replay engine owns lifecycle receipts and itself invokes StrategyRunner.
    from src.core.sim_market_replay import SimReplayTrade

    assessed = aware_time(assessed_at)
    if assessed is None or not isinstance(cohort.trades, tuple) or not cohort.trades:
        return ()

    seen: set[str] = set()
    counts: dict[str, int] = {}
    gross_cents: dict[str, int] = {}
    for trade in cohort.trades:
        if (not isinstance(trade, SimReplayTrade) or trade.state is not PositionState.CLOSED
                or not isinstance(trade.decision_id, str) or not trade.decision_id.strip()
                or trade.decision_id in seen
                or not isinstance(trade.strategy_owner, str) or not trade.strategy_owner.strip()
                or type(trade.contract_id) is not int or trade.contract_id <= 0
                or type(trade.entry_filled) is not int or trade.entry_filled <= 0
                or type(trade.initial_protection) is not int or trade.initial_protection != trade.entry_filled
                or type(trade.remaining) is not int or trade.remaining != 0
                or type(trade.working_protection) is not int or trade.working_protection != 0):
            return ()
        entry_at, exit_at = aware_time(trade.entry_filled_at), aware_time(trade.exit_filled_at)
        if (entry_at is None or exit_at is None or not entry_at < exit_at <= assessed
                or to_ny_time(entry_at).date() != to_ny_time(exit_at).date()):
            return ()
        entry_price, exit_price, pnl = trade.entry_fill_price, trade.exit_fill_price, trade.gross_realised_pnl
        if (not all(isinstance(value, Decimal) and value.is_finite() for value in (entry_price, exit_price, pnl))
                or entry_price <= 0 or exit_price <= 0):
            return ()
        # Match the replay owner's float fill arithmetic and half-even cents
        # without inheriting the caller's Decimal rounding, precision or traps.
        try:
            realised = (float(exit_price) - float(entry_price)) * trade.entry_filled
        except OverflowError:
            return ()
        if not isfinite(realised):
            return ()
        realised_cents = round(Fraction(str(realised)) * 100)
        if pnl != Decimal(f"{realised_cents}e-2"):
            return ()

        seen.add(trade.decision_id)
        owner = trade.strategy_owner
        counts[owner] = counts.get(owner, 0) + 1
        gross_cents[owner] = gross_cents.get(owner, 0) + realised_cents
    return tuple(
        SimSleeveSettlementObservation(owner, counts[owner], Decimal(f"{gross_cents[owner]}e-2"))
        for owner in sorted(gross_cents)
    )


class RegimeAdaptiveMetaAllocatorStrategy(BaseStrategy):
    name = "RegimeAdaptiveMetaAllocatorStrategy"
    trader_type = "META"

    last_allocation = None

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    def process_watchlist(
        self, *, watchlist: List[object], snapshots: dict, session_label: str,
        timestamp_utc: str, mode: RunMode, session_phase: str,
    ) -> List[TradeIntent]:
        self.last_allocation = None
        assessed = aware_time(timestamp_utc)
        if mode == RunMode.SIM and assessed is not None:
            requests = [r for r in watchlist if isinstance(r, MetaRequest)]
            if requests:
                if (len(watchlist) != 1 or session_label.upper() not in ("RTH", "REG", "RTH_OPEN", "RTH_MID", "RTH_LATE")
                        or covered_regular_session_window(assessed) is None):
                    return []
                try:
                    self.last_allocation = evaluate_meta(requests[0], assessed)
                except (ValueError, TypeError, AttributeError, ArithmeticError):
                    self.last_allocation = None
                if self.last_allocation is not None:
                    print(f"[META_ALLOCATOR][SIM_BUDGET] family={self.last_allocation.family} "
                          f"method={self.last_allocation.method} weights={self.last_allocation.weights} "
                          f"cash_weight={self.last_allocation.cash_weight}")
                return []
            cohorts = [entry for entry in watchlist if isinstance(entry, SimSettlementCohort)]
            if len(cohorts) == 1:
                for result in measure_sim_sleeve_settlements(cohorts[0], assessed_at=assessed):
                    print(f"[META_ALLOCATOR][SIM_OBSERVATION] owner={result.strategy_owner} "
                          f"settled_trades={result.settled_trades} gross_realised_pnl={result.gross_realised_pnl}")
        print("[META_ALLOCATOR][BLOCK] reason=VALIDATED_STRATEGY_ALLOCATIONS_UNAVAILABLE")
        return []
