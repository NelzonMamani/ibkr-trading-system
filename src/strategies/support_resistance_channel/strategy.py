"""Support Resistance Channel scaffold and measured offline replay."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import List

from src.config.runtime_config import RunMode
from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.ibkr.market_data_client import HistoricalDataResult
from src.utils.time_utils import to_ny_time
from src.models.data_models import PatternResult, TradeIntent
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategy.base_strategy import BaseStrategy
from src.strategy.exit_signal import ExitSignal
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.candles.functional import average_range
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.common.intraday_replay import (
    IntradayReplayCandidate,
    aware_time,
    replay_fill_follows_entry,
    bound_replay_history,
    completed_rectangle,
    covered_regular_session_window,
    confirmed_rectangle_break,
    contiguous_regular_bars,
    fresh_trigger_bar_end,
    long_replay_exit_reason,
    opening_replay_window,
    positive_number,
    validate_replay_evidence,
)
from src.strategies.common.synthetic_watchlist import first_synthetic_watchlist_symbol
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec
from src.strategies.support_resistance_channel.strategy_policy_v2 import POLICY_V2


# A completed break and a separate completed retest both fit inside this SIM window.
_REPLAY_CHANNEL = RangeMeasurementSpec(confirmation_window_bars=3)


@dataclass(frozen=True)
class SupportResistanceReplayCandidate(IntradayReplayCandidate):
    """Use target_r as the minimum reward-to-risk for the range projection."""


@dataclass(frozen=True)
class ChannelResearchCandidate(SupportResistanceReplayCandidate):
    """Select a predeclared geometry and price trigger for measured SIM."""

    geometry: str
    method: str
    side: str
    confluence: object | None = None


@dataclass(frozen=True)
class ChannelDiscoveryCandidate(SupportResistanceReplayCandidate):
    """Discover price setups directly from a bound session and executable quote."""

    confluence: object | None = None


@dataclass(frozen=True)
class ChannelWeeklyLevelReplayCandidate(SupportResistanceReplayCandidate):
    """Prior completed week's high coincides with the intraday resistance retest."""

    weekly_history: HistoricalDataResult


def _weekly_retest_metadata(replay, bars, resistance, tolerance):
    breakout, retest = bars[-2:]
    history = replay.weekly_history
    receipt = bound_replay_history(history, row=replay.candidate, assessed_at=bars[0].timestamp)
    if receipt is None or len(history) != 1:
        return None
    request, dispatched, completed = receipt
    session = to_ny_time(breakout.timestamp).date()
    monday = session - timedelta(days=session.weekday())
    week = history[0]
    if (history.request_id == replay.history.request_id or history.contract_identity != replay.history.contract_identity
            or request.bar_size_setting != "1 week" or request.what_to_show != "TRADES"
            or type(request.use_rth) is not int or request.use_rth != 1
            or type(request.format_date) is not int or request.format_date != 1
            or request.timestamp_semantics != "SIM_WEEK_START" or week.volume <= 0
            or to_ny_time(week.timestamp).date() != monday - timedelta(days=7)
            or to_ny_time(dispatched).date() < monday):
        return None
    high = week.high
    near_weekly = detect_setup_family(
        "SF_WEEKLY_LEVEL_INTERACTION", SetupContext(candles=[breakout], levels={"LVL_WEEKLY_HIGH": high}),
    )
    if (not near_weekly.detected or abs(high - resistance) > tolerance
            or any(bar.close > high for bar in bars[:-2])
            or breakout.close <= high or not retest.low <= high < retest.close):
        return None
    return {"weekly_resistance": high, "weekly_start_utc": week.timestamp.isoformat(),
            "weekly_history_completed_at_utc": completed.isoformat()}


@dataclass(frozen=True)
class ChannelRangeExpansionReplayCandidate(SupportResistanceReplayCandidate):
    """Replay a direct expanding break above a completed resistance channel."""


@dataclass(frozen=True)
class ChannelBoxBreakReplayCandidate(SupportResistanceReplayCandidate):
    """Replay a direct break from a completed overlapping rectangle."""


@dataclass(frozen=True)
class ChannelVwapReclaimReplayCandidate(SupportResistanceReplayCandidate):
    """Replay a completed support rejection with a separate VWAP reclaim."""


@dataclass(frozen=True)
class ChannelSupportHoldReplayCandidate(SupportResistanceReplayCandidate):
    """Replay a separate bounce from a repeatedly tested channel shelf."""


class SupportResistanceChannelStrategy(BaseStrategy):
    name = "SupportResistanceChannelStrategy"
    trader_type = "SUPPORT_RESISTANCE_CHANNEL"

    def __init__(self) -> None:
        self._replay_session: str | None = None
        self._replay_entries: set[int] = set()
        self._range_pattern = RangeBreakoutPattern(measurement_policy=_REPLAY_CHANNEL)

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
            replay_candidates = [entry for entry in watchlist if isinstance(entry, SupportResistanceReplayCandidate)]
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
                rationale="Synthetic Support Resistance Channel simulation using a deterministic proxy score.",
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
            if isinstance(replay, ChannelDiscoveryCandidate):
                from .research_entry import discover_channel_entry
                intent = discover_channel_entry(self, replay, snapshots.get(replay.symbol), assessed_at, window)
            elif isinstance(replay, ChannelResearchCandidate):
                from .research_entry import measured_channel_entry
                intent = measured_channel_entry(self, replay, snapshots.get(replay.symbol), assessed_at, window)
            elif opening_replay_window(assessed_at, session_label) is not None:
                intent = self._replay_entry(replay, snapshots.get(replay.symbol), assessed_at, window)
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
        expansion = isinstance(replay, ChannelRangeExpansionReplayCandidate)
        box_break = isinstance(replay, ChannelBoxBreakReplayCandidate)
        direct_break = expansion or box_break
        if len(bars) < _REPLAY_CHANNEL.formation_bars + (1 if direct_break else 2):
            return None
        current = bars[-1]
        trigger_end = fresh_trigger_bar_end(current, evidence, assessed_at)
        if trigger_end is None or current.volume <= 0:
            return None
        if isinstance(replay, ChannelSupportHoldReplayCandidate):
            return self._support_hold(replay, quote, bars, assessed_at, trigger_end, window)
        if isinstance(replay, ChannelVwapReclaimReplayCandidate):
            return self._support_reclaim(replay, quote, bars, assessed_at, trigger_end, window)

        baseline = bars[-(_REPLAY_CHANNEL.formation_bars + 1):-1]
        if box_break and not detect_setup_family("SF_BOX_RANGE", SetupContext(candles=baseline)).detected:
            return None
        if expansion:
            baseline_range = average_range(baseline)
            measured = detect_setup_family(
                "SF_RANGE_EXPANSION", SetupContext(candles=[current], indicators={"avg_range": baseline_range}),
            )
            if not measured.detected or current.close <= current.open:
                return None
        pattern = confirmed_rectangle_break(
            self._range_pattern, bars=bars if direct_break else bars[:-1], symbol=row.symbol,
            spread=quote.ask - quote.bid, assessed_at=assessed_at if direct_break else current.timestamp,
        )
        if pattern is None:
            return None

        details = pattern.setup_metadata
        resistance = pattern.trigger_level
        if current.close <= resistance or quote.bid <= resistance:
            return None
        stop = pattern.stop_level if direct_break else current.low
        if not direct_break and not resistance - details["boundary_tolerance"] <= stop <= resistance:
            return None
        target = resistance + details["range_height"]
        # A breakout or its retest may already have traded through the
        # measured objective before the executable quote arrived.
        trigger_bars = bars[-1:] if direct_break else bars[-2:]
        if any(bar.high >= target for bar in trigger_bars):
            return None
        if not isfinite(target) or (target - quote.ask) / (quote.ask - stop) < replay.target_r:
            return None
        family, pattern_name, branch = "SF_KEY_LEVEL_BREAK", "Channel resistance retest", "LONG_ABOVE_RESISTANCE_RETEST"
        if expansion:
            family, pattern_name, branch = "SF_RANGE_EXPANSION", "Channel range expansion", "LONG_RANGE_EXPANSION"
        elif box_break:
            family, pattern_name, branch = "SF_BOX_RANGE", "Channel box breakout", "LONG_BOX_BREAK"
        weekly_metadata = {}
        if isinstance(replay, ChannelWeeklyLevelReplayCandidate):
            weekly_metadata = _weekly_retest_metadata(replay, bars, resistance, details["boundary_tolerance"])
            if weekly_metadata is None or quote.bid <= weekly_metadata["weekly_resistance"]:
                return None
            family = "SF_WEEKLY_LEVEL_INTERACTION"
            pattern_name, branch = "Previous weekly high retest", "LONG_WEEKLY_HIGH_RETEST"
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=pattern.confidence,
            rationale=f"Measured SIM {pattern_name.lower()} against the frozen channel.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name=pattern_name,
            setup_family_id=family, trigger_id="XL_RANGE_BREAK",
            decision_id=f"P10:{row.con_id}:{trigger_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=target, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id,
                "channel_branch": branch,
                **weekly_metadata,
                **({"baseline_avg_range": baseline_range} if expansion else {}),
                "formation_start_utc": details["formation_start_timestamp"].isoformat(),
                "breakout_completed_at_utc": (trigger_end if direct_break else current.timestamp).isoformat(),
                "trigger_completed_at_utc": trigger_end.isoformat(),
                "channel_resistance": resistance,
                "channel_support": pattern.stop_level,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_minimum_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def _support_reclaim(self, replay, quote, bars, assessed_at, trigger_end, window):
        row = replay.candidate
        probe, current = bars[-2:]
        baseline = bars[:-2]
        pattern = completed_rectangle(
            self._range_pattern, bars=baseline, symbol=row.symbol, spread=quote.ask - quote.bid,
            assessed_at=probe.timestamp,
        )
        if pattern is None or any(bar.volume <= 0 for bar in bars[:-1]):
            return None
        support = pattern.stop_level
        resistance = pattern.trigger_level
        levels = LevelEngine().compute_levels(row.symbol, bars[:-1], {"session": "RTH"}, {})
        vwap = levels["vwap"]
        if not positive_number(vwap) or not support < vwap < resistance:
            return None
        key_reclaim = detect_setup_family(
            "SF_KEY_LEVEL_RECLAIM", SetupContext(candles=[probe, current], indicators={"key_level": support}),
        )
        stop = probe.low
        if (not key_reclaim.detected or current.close <= current.open or current.high >= resistance
                or not stop < support < vwap < quote.bid < quote.ask < resistance
                or current.volume <= sum(bar.volume / len(baseline) for bar in baseline)
                or (resistance - quote.ask) / (quote.ask - stop) < replay.target_r):
            return None

        setup = {
            "setup_family_id": "SF_VWAP_RECLAIM", "trigger_level": vwap,
            "stop_level": stop, "invalidation_level": stop, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=bars, levels=levels, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "XL_VWAP_RECLAIM":
            return None
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=pattern.confidence,
            rationale="Measured SIM channel support rejection with prior-only VWAP reclaimed.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Channel support reclaim",
            setup_family_id="SF_KEY_LEVEL_RECLAIM", trigger_id=trigger["trigger_type"],
            decision_id=f"P10:{row.con_id}:{trigger_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=resistance, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id, "channel_branch": "LONG_SUPPORT_RECLAIM",
                "formation_start_utc": pattern.setup_metadata["formation_start_timestamp"].isoformat(),
                "trigger_completed_at_utc": trigger_end.isoformat(),
                "channel_resistance": resistance, "channel_support": support, "vwap": vwap,
                "opening_cutoff_utc": window.opening_end.isoformat(),
                "replay_minimum_target_r": replay.target_r,
                "replay_maximum_hold_seconds": replay.maximum_hold.total_seconds(),
            },
        )
        intent.entry_price = quote.ask
        return intent

    def _support_hold(self, replay, quote, bars, assessed_at, trigger_end, window):
        row = replay.candidate
        touch, confirmation = bars[-2:]
        formation = bars[-(_REPLAY_CHANNEL.formation_bars + 2):-2]
        box = completed_rectangle(
            self._range_pattern, bars=formation, symbol=row.symbol,
            spread=quote.ask - quote.bid, assessed_at=touch.timestamp,
        )
        if box is None or any(bar.volume <= 0 for bar in (*formation, touch)):
            return None
        # A lower wick needs a completed bar on either side to count as a separate pivot.
        pivots = [bar for left, bar, right in zip(formation, formation[1:], formation[2:])
                  if bar.low < min(left.low, right.low)]
        support, resistance = box.stop_level, box.trigger_level
        tolerance = box.setup_metadata["boundary_tolerance"]
        stop, pivot = touch.low, touch.high
        if (len(pivots) < 2 or not support <= stop <= support + tolerance or touch.close <= touch.open
                or not pivot < min(confirmation.close, quote.bid) or confirmation.high >= resistance
                or confirmation.low <= stop or not quote.ask < resistance
                or (resistance - quote.ask) / (quote.ask - stop) < replay.target_r):
            return None
        setup = {
            "setup_family_id": "SF_BOX_RANGE", "trigger_level": pivot,
            "stop_level": stop, "invalidation_level": stop, "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }
        trigger, = TriggerEngine().evaluate_triggers(
            symbol=row.symbol, candles=[touch, confirmation], levels={}, structure={}, setups=[setup],
        )
        if not trigger["trigger_ready_now"] or trigger["trigger_type"] != "BREAKOUT_HIGH":
            return None
        intent = TradeIntent(
            symbol=row.symbol, direction="LONG", strategy_name=self.name, confidence=box.confidence,
            rationale="Measured SIM bounce from a channel shelf with separate confirmed support pivots.",
            trader_type=self.trader_type, synthetic=True, rvol=row.rvol, pattern_name="Channel shelf hold",
            setup_family_id=setup["setup_family_id"], trigger_id=trigger["trigger_type"],
            decision_id=f"P10:{row.con_id}:{trigger_end.isoformat()}",
            stop_loss_price=stop, take_profit_price=resistance, invalidation_level=stop,
            setup_metadata={
                "con_id": row.con_id, "channel_branch": "LONG_SUPPORT_HOLD",
                "formation_start_utc": formation[0].timestamp.isoformat(),
                "support_pivot_starts": [bar.timestamp.isoformat() for bar in pivots],
                "trigger_completed_at_utc": trigger_end.isoformat(), "bounce_high": pivot,
                "channel_support": support, "channel_resistance": resistance,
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
        if (intent.setup_metadata or {}).get("channel_method"):
            from .research_entry import measured_channel_exit
            return measured_channel_exit(intent, bar, assessed_at, filled_at)
        if (intent.setup_family_id, intent.trigger_id) == ("SF_BOX_RANGE", "BREAKOUT_HIGH"):
            return long_replay_exit_reason(
                intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
                failure_level=(intent.setup_metadata or {}).get("bounce_high"),
                stop_reason="REPLAY_CHANNEL_SHELF_STOP", failure_reason="REPLAY_CHANNEL_SHELF_HOLD_FAILED",
            )
        if intent.setup_family_id == "SF_KEY_LEVEL_RECLAIM" and intent.trigger_id == "XL_VWAP_RECLAIM":
            return long_replay_exit_reason(
                intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
                failure_level=(intent.setup_metadata or {}).get("channel_support"),
                stop_reason="REPLAY_CHANNEL_SWEEP_STOP", failure_reason="REPLAY_CHANNEL_SUPPORT_LOSS",
            )
        if (intent.setup_family_id, intent.trigger_id) == ("SF_WEEKLY_LEVEL_INTERACTION", "XL_RANGE_BREAK"):
            facts = intent.setup_metadata or {}
            if not all(positive_number(facts.get(key)) for key in ("weekly_resistance", "channel_resistance")):
                return None
            return long_replay_exit_reason(
                intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
                failure_level=max(facts["weekly_resistance"], facts["channel_resistance"]),
                stop_reason="REPLAY_WEEKLY_RETEST_STOP", failure_reason="REPLAY_WEEKLY_RETEST_FAILED",
            )
        if intent.setup_family_id not in {"SF_KEY_LEVEL_BREAK", "SF_RANGE_EXPANSION", "SF_BOX_RANGE"} or intent.trigger_id != "XL_RANGE_BREAK":
            return None
        direct_break = intent.setup_family_id in {"SF_RANGE_EXPANSION", "SF_BOX_RANGE"}
        return long_replay_exit_reason(
            intent, bar=bar, assessed_at=assessed_at, filled_at=filled_at,
            failure_level=(intent.setup_metadata or {}).get("channel_resistance"),
            stop_reason="REPLAY_CHANNEL_SUPPORT_STOP" if direct_break else "REPLAY_RETEST_LOW_STOP",
            failure_reason="REPLAY_CHANNEL_RESISTANCE_LOSS" if direct_break else "REPLAY_CHANNEL_RETEST_FAILED",
        )

    def _qualifies(self, *, symbol: str, timestamp_utc: str, session_phase: str) -> bool:
        del session_phase
        channel_score = self._score(f"sr-channel:{symbol}:{timestamp_utc}", scale=10_000)
        return channel_score >= 0.45
