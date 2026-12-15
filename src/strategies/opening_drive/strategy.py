"""Opening Drive scaffold and measured offline replay."""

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
from src.scanner.result_models import CandidateMetrics
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.patterns.pattern_first_pullback import detect_first_pullback
from src.strategies.common.patterns.pattern_orb import completed_opening_range_candles
from src.strategies.common.intraday_replay import (
    replay_fill_follows_entry,
    IntradayReplayCandidate, aware_time, confirmed_opening_replay_break, contiguous_regular_bars,
    fresh_trigger_bar_end, long_replay_exit_reason, opening_replay_window, positive_number,
    validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import first_synthetic_watchlist_symbol
from src.strategies.opening_drive.strategy_policy_v2 import POLICY_V2
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.strategy_contracts import SessionContext


@dataclass(frozen=True)
class OpeningDriveReplayCandidate(IntradayReplayCandidate):
    """An explicit SIM input for standalone Opening Drive."""


@dataclass(frozen=True)
class OpeningDriveExpansionReplayCandidate(OpeningDriveReplayCandidate):
    """Require directional opening expansion in addition to the first range break."""


@dataclass(frozen=True)
class OpeningDriveRetestReplayCandidate(OpeningDriveReplayCandidate):
    """Request the standalone SIM retest of a previously broken opening high."""


@dataclass(frozen=True)
class OpeningDriveFirstPullbackReplayCandidate(OpeningDriveReplayCandidate):
    """Request a SIM pullback after the first two regular-session impulse bars."""


class OpeningDriveStrategy(BaseStrategy):
    name = "OpeningDriveStrategy"
    trader_type = "OPENING_DRIVE"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_ranges: dict[int, list[Candle]] = {}
        self._replay_entries: set[int] = set()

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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, OpeningDriveReplayCandidate)]
            return self._evaluate_replay(replay_candidates, snapshots, session_label, timestamp_utc)

        # Ordinary SIM callers retain the explicitly synthetic timestamp scaffold.
        symbol = first_synthetic_watchlist_symbol(watchlist)
        if not symbol:
            return []
        if not self._qualifies(timestamp_utc=timestamp_utc, session_phase=session_phase):
            return []
        confidence = 0.55 + self._score(f"{self.name}:{symbol}:{timestamp_utc}", scale=1000) * 0.2
        return [
            TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name=self.name,
                confidence=round(confidence, 4),
                rationale="Synthetic Opening Drive simulation using a deterministic timestamp bucket.",
                trader_type=self.trader_type,
                synthetic=True,
            )
        ]

    def _evaluate_replay(self, candidates, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        window = opening_replay_window(assessed_at, session_label)
        if window is None:
            return []
        if self._replay_session is not None and window.target_session < self._replay_session:
            return []
        if self._replay_session != window.target_session:
            self._replay_session = window.target_session
            self._replay_ranges.clear()
            self._replay_entries.clear()
        intents = []
        for contract, variants, position, focus in self._replay_focus(candidates, snapshots, assessed_at):
            if contract in self._replay_entries:
                continue
            winner = None
            winning_decision = None
            for replay, snapshot, evidence, opening in variants:
                # Preserve the range established before a proposal. Later
                # templates can test their own evidence without freezing it.
                if winner is None and opening:
                    self._replay_ranges.setdefault(contract, opening)
                intent = self._replay_entry(replay, snapshot, assessed_at, window, evidence, opening)
                if intent is None:
                    continue
                decision = intent.decision_id, intent.setup_family_id, intent.trigger_id, intent.pattern_name
                if winner is None:
                    winner, winning_decision = intent, decision
                elif decision == winning_decision and (
                        intent != winner or intent.entry_price != winner.entry_price):
                    winner = None
                    break
            if winner is not None:
                self._replay_entries.add(contract)
                winner.setup_metadata.update(watchlist_position=position, focus_position=focus)
                intents.append(winner)
        return intents

    def _replay_focus(self, candidates, snapshots, assessed_at):
        """Apply P05 K/M in supplied scanner order before testing any setup.

        Multiple replay templates may describe one contract. They share its
        position in both lists. A failed trigger never frees a focus slot.
        """
        plan = POLICY_V2.selection_plan
        watchlist = {}
        vetoed = set()
        for replay in candidates:
            row = replay.candidate
            if (not isinstance(row, CandidateMetrics) or not replay.symbol
                    or type(row.con_id) is not int or row.con_id <= 0):
                continue
            if row.con_id not in watchlist:
                if len(watchlist) >= plan.watchlist_limit_k:
                    continue
                watchlist[row.con_id] = []
            watchlist[row.con_id].append(replay)
            # Legacy fixtures do not carry scanner eligibility. Explicit
            # denials cannot be bypassed by a second template for the contract.
            if any(flag is not None and flag is not True for flag in (
                    row.watchlist_eligible, row.focus_eligible, row.execution_eligible)):
                vetoed.add(row.con_id)

        focus = 0
        for position, (contract, variants) in enumerate(watchlist.items(), 1):
            if focus >= plan.focus_limit_m:
                break
            if contract in vetoed or len({variant.symbol for variant in variants}) != 1:
                continue
            qualified = []
            for replay in variants:
                snapshot = snapshots.get(replay.symbol)
                evidence = validate_replay_evidence(
                    replay, snapshot, assessed_at=assessed_at,
                    spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
                )
                if evidence is None:
                    continue
                opening = [] if isinstance(replay, OpeningDriveFirstPullbackReplayCandidate) else (
                    completed_opening_range_candles(replay.history, evidence.history_completed_at)
                )
                qualified.append((replay, snapshot, evidence, opening))
            if not qualified:
                continue
            if contract not in self._replay_ranges:
                # Conflicting completed records cannot establish the initial stop.
                openings = [opening for _, _, _, opening in qualified if opening]
                if openings and any(opening != openings[0] for opening in openings[1:]):
                    continue
            focus += 1
            yield contract, qualified, position, focus

    def _replay_entry(self, replay, snapshot, assessed_at, window, evidence, opening):
        row, history = replay.candidate, replay.history
        con_id = row.con_id
        if isinstance(replay, OpeningDriveFirstPullbackReplayCandidate):
            return self._first_opening_pullback(replay, snapshot, assessed_at, window, evidence)

        if not opening:
            return None
        frozen = self._replay_ranges.get(con_id, opening)
        if opening != frozen:
            return None
        retest = isinstance(replay, OpeningDriveRetestReplayCandidate)
        opening_break = confirmed_opening_replay_break(
            opening=frozen, history=history, snapshot=snapshot, evidence=evidence,
            assessed_at=assessed_at, retest=retest,
        )
        if opening_break is None:
            return None

        orh, orl = opening_break.high, opening_break.low
        last, bar_end = opening_break.trigger_bar, opening_break.trigger_end
        is_drive = isinstance(replay, OpeningDriveExpansionReplayCandidate)
        baseline_range = None
        pattern_name = "Opening Range Retest" if retest else "Opening Range Breakout"
        family = "OPENING_RANGE_BREAKOUT"
        if is_drive:
            baseline_range = average_range(frozen)
            if not positive_number(baseline_range) or last.close <= last.open:
                return None
            context = SetupContext(candles=[*frozen, last], indicators={"avg_range": baseline_range})
            if not detect_setup_family("SF_OPENING_DRIVE", context).detected:
                return None
            pattern_name = "Opening Drive Expansion"
            family = "SF_OPENING_DRIVE"

        target = snapshot.ask + replay.target_r * (snapshot.ask - orl)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.70,
            rationale=f"Measured SIM {pattern_name}. Target and holding time are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=pattern_name,
            setup_family_id=family, trigger_id=opening_break.trigger_id,
            decision_id=f"P05:{con_id}:{bar_end.isoformat()}", stop_loss_price=orl,
            take_profit_price=target, invalidation_level=orl,
            setup_metadata={"range_high": orh, "range_low": orl, "con_id": con_id,
                            **({"opening_baseline_range": baseline_range} if is_drive else {}),
                            "range_started_at_utc": frozen[0].timestamp.isoformat(),
                            "range_completed_at_utc": opening_break.range_end.isoformat(),
                            "entry_assessed_at_utc": assessed_at.isoformat(),
                            "trigger_completed_at_utc": bar_end.isoformat(),
                            "breakout_completed_at_utc": opening_break.breakout_end.isoformat(),
                            "opening_cutoff_utc": window.opening_end.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def _first_opening_pullback(self, replay, snapshot, assessed_at, window, evidence):
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if len(bars) != 5 or any(bar.volume <= 0 for bar in bars):
            return None
        first, impulse, pullback_a, pullback_b, rebound = bars
        completed_at = fresh_trigger_bar_end(rebound, evidence, assessed_at)
        if (completed_at is None or first.close <= first.open or impulse.close <= impulse.open
                or pullback_a.close >= impulse.close or max(pullback_a.high, pullback_b.high) >= impulse.high
                or min(pullback_a.low, pullback_b.low) <= min(first.low, impulse.low)
                or rebound.volume <= (first.volume + impulse.volume) / 2):
            return None

        row = replay.candidate
        levels = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})
        pattern = detect_first_pullback(PatternInputs(
            symbol=row.symbol, timeframe="1m", candles=bars, observed_at_utc=assessed_at,
            session_context=SessionContext.REGULAR, levels=LevelSet(),
            indicators=IndicatorSet(ema9=levels["ema9"], ema20=levels["ema20"]),
            liquidity_context=LiquidityContext(spread=snapshot.ask - snapshot.bid),
        ))
        stop, pivot = pattern.stop_level, pattern.trigger_level
        if (not pattern.detected or stop is None or pivot is None or not 0 < stop < pivot < snapshot.bid
                or rebound.low <= stop):
            return None
        setup = {
            "setup_family_id": pattern.setup_family_id, "trigger_level": pivot,
            "stop_level": stop, "invalidation_level": stop, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=bars, levels=levels, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "PULLBACK_HIGH_BREAK":
            return None
        target = snapshot.ask + replay.target_r * (snapshot.ask - stop)
        if not isfinite(target) or target <= snapshot.ask:
            return None
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=pattern.confidence,
            rationale="Measured SIM opening impulse and first pullback. Exit settings are replay hypotheses.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="First Opening Pullback",
            setup_family_id=pattern.setup_family_id, trigger_id=trigger["trigger_type"],
            decision_id=f"P05:{row.con_id}:{completed_at.isoformat()}", stop_loss_price=stop,
            take_profit_price=target, invalidation_level=stop,
            setup_metadata={"con_id": row.con_id, "opening_impulse_high": impulse.high, "pullback_high": pivot,
                            "entry_assessed_at_utc": assessed_at.isoformat(),
                            "trigger_completed_at_utc": completed_at.isoformat(),
                            "opening_cutoff_utc": window.opening_end.isoformat(),
                            "replay_target_r": replay.target_r,
                            "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds()},
        )
        intent.entry_price = snapshot.ask
        return intent

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        """Choose an offline exit from a completed post-fill minute for this replay."""
        if intent.strategy_name != self.name or not replay_fill_follows_entry(intent, filled_at):
            return None
        if (intent.setup_family_id, intent.trigger_id) == ("FIRST_PULLBACK", "PULLBACK_HIGH_BREAK"):
            return long_replay_exit_reason(
                intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
                failure_level=(intent.setup_metadata or {}).get("pullback_high"),
                stop_reason="REPLAY_OPENING_PULLBACK_STOP", failure_reason="REPLAY_OPENING_PULLBACK_FAILED",
            )
        if intent.trigger_id not in {"XL_ORB_BREAK", "XL_ORB_RETEST"}:
            return None
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("range_high"),
            stop_reason="REPLAY_RANGE_LOW_STOP", failure_reason="REPLAY_RANGE_FAILURE",
        )

    def _qualifies(self, *, timestamp_utc: str, session_phase: str) -> bool:
        normalized_phase = str(session_phase or "").upper()
        if normalized_phase not in {"OPEN", "MORNING"}:
            return False
        bucket = self._score(f"opening-drive:{timestamp_utc}", scale=100)
        return bucket >= 0.35
