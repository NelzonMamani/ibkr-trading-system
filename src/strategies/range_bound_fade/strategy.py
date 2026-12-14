"""Range Bound Fade scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range, range_expansion
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    SIM_RECTANGLE_MEASUREMENT,
    aware_time,
    replay_fill_follows_entry,
    completed_rectangle,
    covered_regular_session_window,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import first_synthetic_watchlist_symbol
from src.strategies.range_bound_fade.strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class RangeBoundFadeReplayCandidate(IntradayReplayCandidate):
    """Use target_r as the required reward-to-risk floor for the box midpoint."""

    baseline_bars: int


@dataclass(frozen=True)
class RangeFadeResearchCandidate(RangeBoundFadeReplayCandidate):
    method: str
    side: str
    profile: object | None = None
    previous_history: object | None = None
    footprint: object | None = None


@dataclass(frozen=True)
class RangeFadeDiscoveryCandidate(RangeBoundFadeReplayCandidate):
    """Select eligible fades from completed observations without a method label."""
    profile: object | None = None
    previous_history: object | None = None
    footprint: object | None = None


@dataclass(frozen=True)
class RangeBoundFadeEdgeProbeReplayCandidate(RangeBoundFadeReplayCandidate):
    """Request a SIM rotation after a completed lower-edge rejection."""


@dataclass(frozen=True)
class RangeFailureReplayCandidate(RangeBoundFadeReplayCandidate):
    """Require the breakdown candle body to be recovered on increasing volume."""


@dataclass(frozen=True)
class RangeRotationReplayCandidate(RangeBoundFadeReplayCandidate):
    """Require successive rotations between established upper and lower edges."""


@dataclass(frozen=True)
class RangeVwapFadeReplayCandidate(RangeBoundFadeReplayCandidate):
    """Fade a lower-edge dislocation back toward the pre-probe regular-session VWAP."""


@dataclass(frozen=True)
class RangeBoundFadeBoxSweepReplayCandidate(RangeBoundFadeReplayCandidate):
    """Require a validated rectangle and a completed two-bar sweep reclaim."""


class RangeBoundFadeStrategy(BaseStrategy):
    name = "RangeBoundFadeStrategy"
    trader_type = "RANGE_BOUND_FADE"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._rectangle_pattern = RangeBreakoutPattern(measurement_policy=SIM_RECTANGLE_MEASUREMENT)

    def evaluate(self, pattern_results: List[PatternResult]) -> List[TradeIntent]:
        return []

    def evaluate_exit_signals(self, active_trades: List, current_tick: int) -> List[ExitSignal]:
        return []

    @staticmethod
    def _score(seed: str, *, scale: int = 10_000) -> float:
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        return (int(digest[:8], 16) % scale) / scale

    def process_watchlist(self, *, watchlist: List[object], snapshots: dict, session_label: str, timestamp_utc: str, mode: RunMode, session_phase: str) -> List[TradeIntent]:
        if mode != RunMode.SIM:
            return []
        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            replay_candidates = [entry for entry in watchlist if isinstance(entry, RangeBoundFadeReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        symbol = first_synthetic_watchlist_symbol(watchlist)
        if not symbol:
            return []
        if not self._qualifies(symbol=symbol, timestamp_utc=timestamp_utc, session_phase=session_phase):
            return []
        confidence = 0.55 + self._score(f"{self.name}:{symbol}:{timestamp_utc}", scale=1000) * 0.2
        return [
            TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name=self.name,
                confidence=round(confidence, 4),
                rationale="Synthetic Range Bound Fade simulation using a deterministic proxy score.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        if assessed_at is None or session_label not in {"RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE"}:
            return []
        window = covered_regular_session_window(assessed_at)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_entries.clear()
        by_contract = {}
        for replay in candidates:
            quote = snapshots.get(replay.symbol)
            if isinstance(replay, (RangeFadeResearchCandidate, RangeFadeDiscoveryCandidate)):
                from .research_entry import measured_fade_entry
                intent = measured_fade_entry(self, replay, quote, assessed_at, window,
                                             discover=isinstance(replay, RangeFadeDiscoveryCandidate))
            elif opening_replay_window(assessed_at, session_label) is not None:
                intent = self._replay_entry(replay, quote, assessed_at, window)
            else:
                continue
            if intent is not None:
                intent.setup_metadata["entry_assessed_at_utc"] = assessed_at.isoformat()
                by_contract.setdefault(replay.candidate.con_id, []).append(intent)
        intents = []
        for contract, choices in by_contract.items():
            first = choices[0]
            if contract in self._replay_entries or any(choice != first for choice in choices[1:]):
                continue
            self._replay_entries.add(contract)
            intents.append(first)
        return intents

    def _replay_entry(self, replay, quote, assessed_at, window):
        row = replay.candidate
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        if evidence is None or row.con_id in self._replay_entries:
            return None
        bars = contiguous_regular_bars(replay.history, window.current_open)
        length = replay.baseline_bars
        edge_probe = isinstance(replay, RangeBoundFadeEdgeProbeReplayCandidate)
        confirmation_bars = 1 if edge_probe else 2
        if type(length) is not int or not 3 <= length <= len(bars) - confirmation_bars:
            return None
        probe, reclaim = bars[-confirmation_bars], bars[-1]
        trigger_completed = fresh_trigger_bar_end(reclaim, evidence, assessed_at)
        if trigger_completed is None:
            return None

        baseline = bars[-(length + confirmation_bars):-confirmation_bars]
        lower, upper = min(bar.low for bar in baseline), max(bar.high for bar in baseline)
        overlap_low, overlap_high = max(bar.low for bar in baseline), min(bar.high for bar in baseline)
        midpoint = lower + (upper - lower) / 2
        reference_range = average_range(baseline)
        if (overlap_low >= overlap_high or not isfinite(reference_range) or reference_range <= 0
                or any(bar.volume <= 0 for bar in bars[-(length + confirmation_bars):])
                or not detect_setup_family("SF_BOX_RANGE", SetupContext(candles=baseline)).detected
                or any(range_expansion(bar, reference_range).detected for bar in (probe, reclaim))):
            return None
        if (not lower < reclaim.close < midpoint or not lower < quote.bid < quote.ask < midpoint
                or max(probe.high, reclaim.high) >= upper):
            return None

        target = midpoint
        edge_metadata = {}
        box_sweep = isinstance(replay, RangeBoundFadeBoxSweepReplayCandidate)
        if edge_probe or box_sweep:
            if length != SIM_RECTANGLE_MEASUREMENT.formation_bars:
                return None
            box = completed_rectangle(
                self._rectangle_pattern, bars=baseline, symbol=row.symbol,
                spread=quote.ask - quote.bid, assessed_at=probe.timestamp,
            )
            if box is None:
                return None
        if edge_probe:
            tolerance = box.setup_metadata["boundary_tolerance"]
            if not (lower - tolerance <= probe.low <= lower < probe.close and probe.high < quote.bid):
                return None
            family, trigger_id = "SF_BOX_RANGE", "RANGE_EDGE_REJECTION"
            pattern_name = "Lower-edge range rejection"
            edge_metadata = {"edge_probe_high": probe.high}
        else:
            family, trigger_id = "SF_KEY_LEVEL_RECLAIM", "XL_LIQUIDITY_SWEEP_RECLAIM"
            pattern_name = "Lower-edge range reclaim"
            setup = {
                "setup_family_id": family, "trigger_level": lower,
                "stop_level": probe.low, "invalidation_level": probe.low,
                "source": "canonical_pattern_result",
                "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                     "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
            }
            trigger, = TriggerEngine().evaluate_triggers(
                symbol=row.symbol, candles=[probe, reclaim], levels={}, structure={}, setups=[setup],
            )
            if not trigger["trigger_ready_now"] or trigger["trigger_type"] != trigger_id:
                return None
            if box_sweep:
                family = "SF_BOX_RANGE"
                pattern_name = "Box boundary sweep reclaim"
            elif isinstance(replay, RangeFailureReplayCandidate):
                body_high = max(probe.open, probe.close)
                if (probe.close >= probe.open or reclaim.close <= body_high
                        or reclaim.volume <= probe.volume or quote.bid <= body_high):
                    return None
                family, pattern_name = "SF_RANGE_FAILURE", "Failed downside range escape"
                edge_metadata["failed_body_high"] = body_high
            elif isinstance(replay, RangeRotationReplayCandidate):
                # Alternating visits prevent a few overlapping bars near one edge
                # from establishing a rotating market. Quarter zones are SIM assumptions.
                quarter = (upper - lower) / 4
                visits = []
                for bar in baseline:
                    side = "low" if bar.close <= lower + quarter else "high" if bar.close >= upper - quarter else None
                    if side and (not visits or visits[-1] != side):
                        visits.append(side)
                if len(visits) < 3 or reclaim.close <= reclaim.open:
                    return None
                family, pattern_name = "SF_RANGE_BOUND_FADE", "Repeated range rotation"
                edge_metadata["alternating_edge_visits"] = len(visits)
            elif isinstance(replay, RangeVwapFadeReplayCandidate):
                prior = bars[:-confirmation_bars]
                if any(bar.volume <= 0 for bar in prior):
                    return None
                vwap = LevelEngine().compute_levels(row.symbol, prior, {"session": "RTH"}, {})["vwap"]
                if (vwap is None or not isfinite(vwap) or not quote.ask < vwap < upper
                        or reclaim.close <= reclaim.open or (vwap - probe.close) / vwap < 0.01):
                    return None
                family, pattern_name = "SF_VWAP_FADE", "Below-VWAP range fade"
                target = vwap
                edge_metadata["pre_probe_session_vwap"] = vwap
        reward, risk = target - quote.ask, quote.ask - probe.low
        if not isfinite(risk) or risk <= 0:
            return None
        if reward / risk < replay.target_r:
            return None

        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.55,
            rationale="Measured SIM lower-edge rotation. Target and holding window are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=pattern_name,
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P09:{row.con_id}:{trigger_completed.isoformat()}",
            stop_loss_price=probe.low, take_profit_price=target, invalidation_level=probe.low,
            setup_metadata={
                "con_id": row.con_id,
                **edge_metadata,
                "box_setup_family_id": "SF_BOX_RANGE",
                "baseline_start_utc": baseline[0].timestamp.isoformat(),
                "trigger_completed_at_utc": trigger_completed.isoformat(),
                "range_lower": lower,
                "range_upper": upper,
                "range_midpoint": midpoint,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_minimum_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if intent.strategy_name != self.name or not replay_fill_follows_entry(intent, filled_at):
            return None
        if (intent.setup_metadata or {}).get("range_method"):
            from .research_entry import measured_fade_exit
            return measured_fade_exit(intent, bar, assessed_at, filled_at)
        setup = (intent.setup_family_id, intent.trigger_id)
        if intent.trigger_id == "XL_LIQUIDITY_SWEEP_RECLAIM" and intent.setup_family_id in {
            "SF_BOX_RANGE", "SF_KEY_LEVEL_RECLAIM", "SF_RANGE_FAILURE", "SF_RANGE_BOUND_FADE", "SF_VWAP_FADE",
        }:
            stop_reason = "REPLAY_SWEEP_LOW_STOP"
        elif setup == ("SF_BOX_RANGE", "RANGE_EDGE_REJECTION"):
            stop_reason = "REPLAY_EDGE_PROBE_STOP"
        else:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("range_lower"),
            stop_reason=stop_reason, failure_reason="REPLAY_RANGE_RECLAIM_FAILED",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del session_phase
        range_score = self._score(f"range-fade:{symbol}:{timestamp_utc}", scale=10_000)
        return range_score >= 0.4
