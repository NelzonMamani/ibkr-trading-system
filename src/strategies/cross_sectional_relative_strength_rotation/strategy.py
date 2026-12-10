"""Cross-sectional relative strength with an explicit measured SIM replay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from math import isfinite
import random
import statistics
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.ibkr.market_data_client import HistoricalDataResult
from src.models.data_models import PatternResult, TradeIntent
from src.scanner.result_models import CandidateMetrics
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate, aware_time, bound_adjusted_replay_daily_history, contiguous_regular_bars,
    covered_replay_close_sessions, fresh_trigger_bar_end, long_replay_exit_reason,
    opening_replay_window, validate_replay_evidence,
)
from src.strategies.common.patterns.pattern_ema_pullback import detect_ema_pullback
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbols
from src.strategies.cross_sectional_relative_strength_rotation.strategy_policy_v2 import POLICY_V2
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.strategy_contracts import SessionContext


_LEADER = "SF_RELATIVE_STRENGTH_LEADER"
_EMA_RECLAIM = "XL_EMA_RECLAIM"
_RETURN_COUNT = 20


@dataclass(frozen=True)
class RelativeStrengthReplayCandidate(IntradayReplayCandidate):
    """One member of the declared synthetic ranking cohort."""

    daily_history: HistoricalDataResult
    cohort_contract_ids: frozenset[int]


class CrossSectionalRelativeStrengthRotationStrategy(BaseStrategy):
    name = "CrossSectionalRelativeStrengthRotationStrategy"
    trader_type = "QUANT"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entered = False
        self._replay_rank_inputs: dict[int, tuple[str, tuple[float, ...]]] | None = None

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _stable_seed(text: str) -> int:
        return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)

    def _relative_strength_score(self, symbol: str) -> float:
        rng = random.Random(self._stable_seed(f"{self.name}:{symbol}"))
        return self._score_returns([rng.uniform(-0.03, 0.03) for _ in range(_RETURN_COUNT)])

    @staticmethod
    def _score_returns(returns):
        return statistics.fmean(returns) / (statistics.pstdev(returns) + 1e-6)

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            return self._evaluate_replay(watchlist, snapshots, session_label, timestamp_utc)
        symbols = synthetic_watchlist_symbols(watchlist)
        if not symbols:
            return []

        scored = sorted(
            ((symbol, self._relative_strength_score(symbol)) for symbol in symbols),
            key=lambda item: item[1],
            reverse=True,
        )
        picks = [(symbol, score) for symbol, score in scored[:2] if score > 0.10]
        intents: List[TradeIntent] = []
        for symbol, score in picks:
            intents.append(
                TradeIntent(
                    symbol=symbol,
                    direction="LONG",
                    strategy_name=self.name,
                    confidence=min(0.95, 0.50 + max(0.0, score) / 6.0),
                    rationale=(
                        "reason_code=RS_ROTATION_LONG; synthetic relative-strength "
                        f"score={score:.3f}; mode={mode.value}"
                    ),
                    trader_type=self.trader_type,
                    synthetic=True,
                )
            )
        return intents[:2]

    def _evaluate_replay(self, watchlist, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if (window is None or window.target_session[:7] == window.previous_session[:7]
                or (self._replay_session is not None and window.target_session < self._replay_session)):
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_entered = False
            self._replay_rank_inputs = None
        if self._replay_entered:
            return []

        replays = [entry for entry in watchlist if isinstance(entry, RelativeStrengthReplayCandidate)]
        leader = self._measured_leader(replays, window)
        if leader is None:
            return []
        replay, strength = leader
        intent = self._replay_entry(replay, snapshots.get(replay.symbol), strength, assessed_at, window)
        if intent is None:
            return []
        self._replay_entered = True
        return [intent]

    def _measured_leader(self, replays, window):
        if not replays:
            return None
        declared = replays[0].cohort_contract_ids
        if (type(declared) is not frozenset or len(declared) != len(replays) or len(declared) < 2
                or any(type(contract_id) is not int or contract_id <= 0 for contract_id in declared)):
            return None

        timestamps = None
        rank_inputs = {}
        symbols = set()
        scores = []
        for replay in replays:
            row = replay.candidate
            symbol = replay.symbol.strip().upper()
            if (not isinstance(row, CandidateMetrics) or not replay.symbol or type(row.con_id) is not int
                    or row.con_id not in declared or row.con_id in rank_inputs or symbol in symbols
                    or row.data_quality_ok is not True or row.data_quality_flags or row.data_integrity_flags
                    or type(replay.cohort_contract_ids) is not frozenset or replay.cohort_contract_ids != declared):
                return None
            history = replay.daily_history
            receipt = bound_adjusted_replay_daily_history(history, row=row, assessed_at=window.current_open)
            if receipt is None or len(history) != _RETURN_COUNT + 1:
                return None
            dispatched, _ = receipt
            if dispatched < window.previous_close:
                return None
            member_times = tuple(bar.timestamp for bar in history)
            if member_times[-1] != window.previous_close or (timestamps is not None and timestamps != member_times):
                return None
            timestamps = member_times
            returns = [current.close / previous.close - 1 for previous, current in zip(history, history[1:])]
            if not all(map(isfinite, returns)):
                return None
            try:
                strength = self._score_returns(returns)
            except OverflowError:
                return None
            rank_inputs[row.con_id] = (row.symbol, tuple(bar.close for bar in history))
            symbols.add(symbol)
            scores.append((replay, strength))

        if not covered_replay_close_sessions(timestamps):
            return None
        # A later reclaim can change intraday evidence, but the prior-close
        # prices and membership that defined this month's rank stay fixed.
        if self._replay_rank_inputs is None:
            self._replay_rank_inputs = rank_inputs
        elif self._replay_rank_inputs != rank_inputs:
            return None
        return min(scores, key=lambda item: (-item[1], item[0].symbol))

    def _replay_entry(self, replay, quote, strength, assessed_at, window):
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if evidence is None or replay.daily_history.contract_identity != replay.history.contract_identity:
            return None
        row = replay.candidate
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if not bars:
            return None
        trigger_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
        if trigger_end is None or not detect_setup_family(
                _LEADER, SetupContext(bars, indicators={"relative_strength": strength})).detected:
            return None

        levels = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})
        reclaim = detect_ema_pullback(PatternInputs(
            symbol=row.symbol, timeframe="1m", candles=bars, observed_at_utc=assessed_at,
            session_context=SessionContext.REGULAR, levels=LevelSet(),
            indicators=IndicatorSet(ema9=levels["ema9"], ema20=levels["ema20"], vwap=levels["vwap"]),
            liquidity_context=LiquidityContext(spread=quote.ask - quote.bid, rvol=row.rvol),
            primary_timeframe="1m", execution_refinement_timeframe="1m", timeframe_provenance={"1m": "PRESENT"},
        ))
        if not reclaim.detected or not reclaim.stop_level < reclaim.trigger_level < quote.bid:
            return None
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=bars, levels={"rvol": row.rvol}, structure={}, setups=[{
                "setup_family_id": reclaim.setup_family_id, "trigger_level": reclaim.trigger_level,
                "stop_level": reclaim.stop_level, "invalidation_level": reclaim.invalidation_level,
                "source": "canonical_pattern_result",
                "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                     "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
            }],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_EMA_PULLBACK_BREAKOUT":
            return None
        target = quote.ask + replay.target_r * (quote.ask - reclaim.stop_level)
        if not isfinite(target) or target <= quote.ask:
            return None
        trigger_at = trigger_end.isoformat()
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=reclaim.confidence,
            rationale="Measured rotation leader with shared EMA confirmation. Replay hypotheses only.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Relative strength leader EMA reclaim",
            setup_family_id=_LEADER, trigger_id=_EMA_RECLAIM, decision_id=f"P16:{row.con_id}:{trigger_at}",
            stop_loss_price=reclaim.stop_level, take_profit_price=target, invalidation_level=reclaim.invalidation_level,
            setup_metadata={
                "con_id": row.con_id, "route_trigger": trigger["trigger_type"], "relative_strength": strength,
                "ranking_contract_ids": tuple(sorted(replay.cohort_contract_ids)),
                "ranking_asof_utc": window.previous_close.isoformat(), "reclaim_breakout_level": reclaim.trigger_level,
                "trigger_completed_at_utc": trigger_at, "opening_cutoff_utc": window.opening_end.isoformat(),
                "session_close_utc": window.current_close.isoformat(), "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if (intent.strategy_name != self.name or intent.setup_family_id != _LEADER
                or intent.trigger_id != _EMA_RECLAIM):
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("reclaim_breakout_level"),
            stop_reason="REPLAY_RELATIVE_STRENGTH_STOP", failure_reason="REPLAY_EMA_RECLAIM_FAILURE",
            cutoff_key="session_close_utc", cutoff_reason="REPLAY_SESSION_CLOSE",
        )
