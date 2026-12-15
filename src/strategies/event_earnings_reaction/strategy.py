"""Event Earnings Reaction strategy adapter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from math import isfinite
from types import SimpleNamespace
from typing import List

from src.config.runtime_config import RunMode
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range, range_expansion
from src.strategies.common.intraday_replay import (
    SIM_RECTANGLE_MEASUREMENT,
    IntradayReplayCandidate,
    aware_time,
    confirmed_opening_replay_break,
    confirmed_rectangle_break,
    contiguous_regular_bars,
    covered_regular_session_window,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    replay_fill_follows_entry,
    opening_replay_window,
    positive_number,
    validate_replay_evidence,
)
from src.strategies.common.patterns.pattern_orb import completed_opening_range_candles
from src.strategies.common.synthetic_watchlist import synthetic_watchlist_symbol
from src.strategies.event_earnings_reaction.strategy_policy_v2 import POLICY_V2


_MIN_SURPRISE = Decimal("0.05")
_MIN_GAP_PCT = Decimal("2.0")
_MIN_RVOL = 1.5


@dataclass(frozen=True)
class EarningsReplayRelease:
    """Point-in-time replay inputs for one equity's reported and pre-release consensus EPS."""

    symbol: str
    con_id: int
    event_id: str
    source_id: str
    released_at: datetime
    observed_at: datetime
    consensus_observed_at: datetime
    actual_eps: float
    consensus_eps: float


@dataclass(frozen=True)
class EarningsReactionReplayCandidate(IntradayReplayCandidate):
    release: EarningsReplayRelease


@dataclass(frozen=True)
class EarningsResearchCandidate(EarningsReactionReplayCandidate):
    """Combine release evidence, an independent price trigger and optional multi-day context."""
    fundamental_method: str
    facts: object
    price_method: str
    drift_method: str | None = None
    drift: object = None
    holding_plan: object = None
    straddle: object = None
    resumption: object = None


@dataclass(frozen=True)
class EarningsOpeningRangeRetestReplayCandidate(EarningsReactionReplayCandidate):
    """Wait for a separately completed retest of the earnings opening break."""


@dataclass(frozen=True)
class EarningsGapBaseReplayCandidate(EarningsReactionReplayCandidate):
    """Wait for a separate, completed post-opening base while the earnings gap holds."""


@dataclass(frozen=True)
class EarningsOpeningBreakReplayCandidate(EarningsReactionReplayCandidate):
    """Require the opening range to finish strong before its confirmed upside break."""


@dataclass(frozen=True)
class EarningsContinuationReplayCandidate(EarningsGapBaseReplayCandidate):
    """Require an opening breakout followed by a separate base holding above that breakout."""


@dataclass(frozen=True)
class EarningsRangeExpansionReplayCandidate(EarningsGapBaseReplayCandidate):
    """Measure an expanding bullish breakout against a completed post-opening base."""


@dataclass(frozen=True)
class EarningsDownsideReversalReplayCandidate(EarningsReactionReplayCandidate):
    """Buy a confirmed opening-range recovery following an EPS miss and downside gap."""


class EventEarningsReactionStrategy(BaseStrategy):
    name = "EventEarningsReactionStrategy"
    trader_type = "EVENT"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_ranges: dict[int, list[Candle]] = {}
        self._replay_entries: set[int] = set()
        self._gap_base_pattern = RangeBreakoutPattern(measurement_policy=SIM_RECTANGLE_MEASUREMENT)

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

        if any(isinstance(entry, IntradayReplayCandidate) for entry in watchlist):
            return self._evaluate_replay(watchlist, snapshots, session_label, timestamp_utc)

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
            has_signal = surprise >= float(_MIN_SURPRISE) and gap_pct >= float(_MIN_GAP_PCT) and rvol >= _MIN_RVOL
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

    def _evaluate_replay(self, watchlist, snapshots, session_label, timestamp_utc):
        assessed_at = aware_time(timestamp_utc)
        opening = opening_replay_window(assessed_at, session_label)
        window = opening or (covered_regular_session_window(assessed_at)
                             if session_label in ("RTH", "RTH_OPEN", "RTH_MID", "RTH_LATE") else None)
        if window is None or (self._replay_session is not None and window.target_session < self._replay_session):
            return []
        if window.target_session != self._replay_session:
            self._replay_session = window.target_session
            self._replay_ranges.clear()
            self._replay_entries.clear()
        from .research_entry import measured_entry
        grouped = {}
        for replay in watchlist:
            if isinstance(replay, EarningsReactionReplayCandidate):
                con_id = getattr(replay.candidate, "con_id", None)
                if type(con_id) is int and con_id > 0 and con_id not in self._replay_entries:
                    grouped.setdefault(con_id, []).append(replay)
        intents = []
        for con_id, rows in grouped.items():
            release = rows[0].release
            if (not isinstance(release, EarningsReplayRelease)
                    or any(row.release != release for row in rows)):
                continue
            proposals = []
            opening_ranges: list[list[Candle]] = []
            for row in rows:
                if isinstance(row, EarningsResearchCandidate):
                    intent = measured_entry(row, snapshots.get(row.symbol), assessed_at, window)
                elif opening is not None:
                    intent = self._replay_entry(row, snapshots.get(row.symbol), assessed_at, window, opening_ranges)
                else:
                    continue
                if intent is not None:
                    proposals.append(((intent.pattern_name or "", intent.decision_id or ""), intent))
            if opening_ranges:
                first_range = opening_ranges[0]
                if any(candles != first_range for candles in opening_ranges[1:]):
                    continue
                self._replay_ranges.setdefault(con_id, first_range)
            if not proposals or len({intent.direction for _, intent in proposals}) != 1:
                continue
            # Preserve setup ordering and require agreement among proposals tied for first.
            best_rank, winner = min(proposals, key=lambda proposal: proposal[0])
            if any(intent != winner or getattr(intent, "entry_price", None) != getattr(winner, "entry_price", None)
                   for rank, intent in proposals if rank == best_rank):
                continue
            self._replay_entries.add(con_id)
            intents.append(winner)
        return intents

    def _replay_entry(self, replay, quote, assessed_at, window, opening_ranges: list[list[Candle]]):
        evidence = validate_replay_evidence(
            replay, quote, assessed_at=assessed_at,
            spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct,
        )
        row, event = replay.candidate, replay.release
        if (evidence is None or row.con_id in self._replay_entries
                or not positive_number(row.prev_close) or row.rvol < _MIN_RVOL
                or not isinstance(event, EarningsReplayRelease) or type(event.con_id) is not int
                or (event.symbol, event.con_id) != (row.symbol, row.con_id)
                or not all(isinstance(value, str) and value.strip() for value in (event.event_id, event.source_id))
                or not all(positive_number(value) for value in (event.actual_eps, event.consensus_eps))):
            return None

        released_at = aware_time(event.released_at)
        observed_at = aware_time(event.observed_at)
        consensus_at = aware_time(event.consensus_observed_at)
        if (None in (released_at, observed_at, consensus_at)
                or not consensus_at < released_at <= observed_at <= window.current_open):
            return None
        event_expiry = released_at + timedelta(minutes=POLICY_V2.selection_plan.recency_window_minutes)
        deadline = min(window.opening_end, event_expiry)
        if assessed_at >= deadline:
            return None
        actual = Decimal(str(float(event.actual_eps)))
        consensus = Decimal(str(float(event.consensus_eps)))
        reversal = isinstance(replay, EarningsDownsideReversalReplayCandidate)
        if reversal:
            if actual > consensus * (1 - _MIN_SURPRISE):
                return None
        elif actual < consensus * (1 + _MIN_SURPRISE):
            return None

        opening = completed_opening_range_candles(replay.history, evidence.history_completed_at)
        if not opening:
            return None
        prior_close = Decimal(str(float(row.prev_close)))
        opening_price = Decimal(str(float(opening[0].open)))
        gap_pct = (opening_price - prior_close) / prior_close * 100
        if reversal:
            if gap_pct > -_MIN_GAP_PCT or opening[0].close >= opening[0].open:
                return None
        elif gap_pct < _MIN_GAP_PCT:
            return None
        if not isfinite(float(gap_pct)):
            return None
        frozen = self._replay_ranges.get(row.con_id, opening)
        if opening != frozen:
            return None
        opening_ranges.append(opening)

        family = "SF_EARNINGS_REACTION"
        if isinstance(replay, EarningsGapBaseReplayCandidate):
            base = self._confirmed_gap_base(replay, quote, assessed_at, window, evidence, len(frozen))
            if base is None:
                return None
            resistance, stop, trigger_end = base
            structure_name = "gap-base break"
            trigger_id = "XL_RANGE_BREAK"
            extra_structure = {"gap_reference_close": float(prior_close)}
            if isinstance(replay, (EarningsContinuationReplayCandidate, EarningsRangeExpansionReplayCandidate)):
                bars = contiguous_regular_bars(replay.history, window.current_open)
                length = SIM_RECTANGLE_MEASUREMENT.formation_bars
                formation = bars[-(length + 1):-1]
                if isinstance(replay, EarningsContinuationReplayCandidate):
                    opening_high = max(bar.high for bar in frozen)
                    first_leg = bars[len(frozen):-(length + 1)]
                    if (not first_leg or first_leg[-1].close <= opening_high
                            or min(bar.low for bar in formation) <= opening_high):
                        return None
                    family, structure_name = "SF_EVENT_CONTINUATION", "second leg after opening breakout"
                    extra_structure["opening_high"] = opening_high
                else:
                    baseline_range = average_range(formation)
                    if bars[-1].close <= bars[-1].open or not range_expansion(bars[-1], baseline_range).detected:
                        return None
                    family, structure_name = "SF_RANGE_EXPANSION", "post-earnings range expansion"
                    extra_structure["base_average_range"] = baseline_range
        else:
            retest = isinstance(replay, EarningsOpeningRangeRetestReplayCandidate)
            opening_break = confirmed_opening_replay_break(
                opening=frozen, history=replay.history, snapshot=quote, evidence=evidence, assessed_at=assessed_at,
                retest=retest,
            )
            if opening_break is None:
                return None
            resistance, stop, trigger_end = opening_break.high, opening_break.low, opening_break.trigger_end
            structure_name = "opening-range retest" if retest else "opening-range break"
            trigger_id = opening_break.trigger_id
            extra_structure = {"breakout_completed_at_utc": opening_break.breakout_end.isoformat()} if retest else {}
            if isinstance(replay, EarningsOpeningBreakReplayCandidate):
                opening_midpoint = stop + (resistance - stop) / 2
                if frozen[-1].close <= max(frozen[0].open, opening_midpoint):
                    return None
                family, structure_name = "SF_OPENING_RANGE_BREAKOUT", "strong opening-range breakout"

        if reversal:
            if opening_break.trigger_bar.close <= opening_break.trigger_bar.open:
                return None
            family, structure_name = "SF_EVENT_REVERSAL", "downside earnings reversal"
            extra_structure["initial_reaction_close"] = opening[0].close
        target = quote.ask + replay.target_r * (quote.ask - stop)
        if not isfinite(target) or target <= quote.ask:
            return None
        end = trigger_end.isoformat()
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=0.74,
            rationale=f"Measured SIM earnings {structure_name} with replay target and holding time.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=f"Earnings {structure_name}",
            setup_family_id=family, trigger_id=trigger_id,
            decision_id=f"P11:{row.con_id}:{end}", stop_loss_price=stop,
            take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id, "opening_cutoff_utc": deadline.isoformat(),
                "range_high": resistance, "range_low": stop,
                "entry_assessed_at_utc": assessed_at.isoformat(),
                "trigger_completed_at_utc": end, "opening_gap_pct": float(gap_pct),
                **extra_structure,
                "earnings_event_id": event.event_id, "earnings_source_id": event.source_id,
                "released_at_utc": released_at.isoformat(), "event_observed_at_utc": observed_at.isoformat(),
                "consensus_observed_at_utc": consensus_at.isoformat(),
                "replay_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def _confirmed_gap_base(self, replay, quote, assessed_at, window, evidence, opening_length):
        bars = contiguous_regular_bars(replay.history, window.current_open)
        if (len(bars) < opening_length + SIM_RECTANGLE_MEASUREMENT.formation_bars + 1
                or any(bar.low <= replay.candidate.prev_close for bar in bars)):
            return None
        trigger_end = fresh_trigger_bar_end(bars[-1], evidence, assessed_at)
        if trigger_end is None:
            return None
        # Exclude every opening-range bar from the base's source and trigger.
        base = confirmed_rectangle_break(
            self._gap_base_pattern, bars=bars[opening_length:], symbol=replay.symbol,
            spread=quote.ask - quote.bid, assessed_at=assessed_at,
        )
        if base is None or quote.bid <= base.trigger_level:
            return None
        return base.trigger_level, base.stop_level, trigger_end

    def replay_exit_reason(self, intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                           filled_at: datetime) -> str | None:
        if not replay_fill_follows_entry(intent, filled_at):
            return None
        if intent.strategy_name == self.name and (intent.setup_family_id, intent.trigger_id) == ("SF_EVENT_REVERSAL", "XL_ORB_BREAK"):
            return long_replay_exit_reason(
                intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
                failure_level=(intent.setup_metadata or {}).get("range_high"),
                stop_reason="REPLAY_EARNINGS_FLUSH_LOW_STOP", failure_reason="REPLAY_EARNINGS_REVERSAL_FAILED",
            )
        allowed_triggers = {
            "SF_EARNINGS_REACTION": {"XL_ORB_BREAK", "XL_ORB_RETEST", "XL_RANGE_BREAK"},
            "SF_OPENING_RANGE_BREAKOUT": {"XL_ORB_BREAK"},
            "SF_EVENT_CONTINUATION": {"XL_RANGE_BREAK"},
            "SF_RANGE_EXPANSION": {"XL_RANGE_BREAK"},
        }
        if intent.strategy_name != self.name or intent.trigger_id not in allowed_triggers.get(intent.setup_family_id, ()):
            return None
        gap_base = intent.trigger_id == "XL_RANGE_BREAK"
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("range_high"),
            stop_reason="REPLAY_GAP_BASE_LOW_STOP" if gap_base else "REPLAY_RANGE_LOW_STOP",
            failure_reason="REPLAY_GAP_BASE_FAILURE" if gap_base else "REPLAY_RANGE_FAILURE",
        )
