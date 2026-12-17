"""Shared end-confirmed evidence and long exits for offline intraday replays."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import isfinite
from numbers import Real
from statistics import mean

from src.core.engines.level_engine import LevelEngine
from src.core.engines.trigger_engine import TriggerEngine
from src.domain.market_snapshot import MarketSnapshot
from src.domain.quote_freshness import (
    confirmed_live_snapshot_feed, evidence_rejection, snapshot_completion_consistent, snapshot_quote_evidence,
)
from src.ibkr.market_data_client import HistoricalDataResult, HistoricalRequestSpec
from src.market_data.candidate_identity import CandidateIdentity
from src.market_data.session_pct_change import (
    _RTH_OPEN, CoveredOpeningWindow, covered_opening_window, normalize_session_label,
    resolve_market_session_context,
)
from src.models.data_models import TradeIntent
from src.scanner.result_models import CandidateMetrics
from src.setup_engine.setup_families.bull_flag import BullFlagPattern
from src.setup_engine.setup_families.pullbacks import RangeBreakoutPattern
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.patterns.pattern_ema_pullback import detect_ema_pullback
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, LiquidityContext, PatternInputs
from src.strategies.ross_momentum.patterns.pattern_types import PatternResult
from src.strategies.ross_momentum.strategy_policy import RangeMeasurementSpec
from src.strategies.strategy_contracts import SessionContext
from src.utils.time_utils import to_ny_time


SIM_RECTANGLE_MEASUREMENT = RangeMeasurementSpec(confirmation_window_bars=2)


@dataclass(frozen=True)
class IntradayReplayCandidate:
    candidate: CandidateMetrics
    history: HistoricalDataResult
    target_r: float
    maximum_hold: timedelta

    @property
    def symbol(self) -> str:
        symbol = getattr(self.candidate, "symbol", None)
        return symbol if isinstance(symbol, str) and symbol.strip() else ""


@dataclass(frozen=True)
class ReplayReceiptTimes:
    history_completed_at: datetime
    quote_trade_at: datetime


@dataclass(frozen=True)
class OpeningReplayBreak:
    high: float
    low: float
    range_end: datetime
    trigger_end: datetime
    breakout_end: datetime
    trigger_bar: Candle
    trigger_id: str


def aware_time(value: datetime | str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return None
    return parsed if isinstance(parsed, datetime) and parsed.utcoffset() is not None else None


def positive_number(value: object) -> bool:
    if not isinstance(value, Real) or isinstance(value, bool):
        return False
    try:
        return isfinite(value) and value > 0
    except OverflowError:
        return False


def opening_replay_window(assessed_at: datetime | None, session_label: str):
    if assessed_at is None or normalize_session_label(session_label) not in {"RTH", "RTH_OPEN"}:
        return None
    window = covered_opening_window(assessed_at)
    return window if window is not None and window.phase == "RTH_OPEN" else None


def covered_regular_session_window(now: datetime) -> CoveredOpeningWindow | None:
    """Project the same reviewed session into a regular-hours replay."""
    if aware_time(now) is None:
        return None

    market_now = to_ny_time(now)
    opening = datetime.combine(market_now.date(), _RTH_OPEN, market_now.tzinfo)
    window = covered_opening_window(opening)
    if window is None or not window.current_open <= now < window.current_close:
        return None

    context = resolve_market_session_context(now)
    if context.source != "TIME" or context.coarse != "RTH":
        return None
    return replace(window, phase=context.phase)


def covered_replay_close_sessions(closes: tuple[datetime, ...]) -> tuple[CoveredOpeningWindow, ...]:
    """Prove each adjacent daily close against the reviewed session calendar."""
    sessions = []
    for previous_close, close in zip(closes, closes[1:]):
        session = covered_regular_session_window(close - timedelta(minutes=1))
        if session is None or session.current_close != close or session.previous_close != previous_close:
            return ()
        sessions.append(session)
    return tuple(sessions)


def contiguous_regular_bars(history: HistoricalDataResult, opened_at: datetime) -> list[Candle]:
    """Select the continuous one-minute series from the reviewed regular open."""
    bars = [bar for bar in history if bar.timestamp >= opened_at]
    if any(bar.timestamp != opened_at + timedelta(minutes=index) for index, bar in enumerate(bars)):
        return []
    return bars


def fresh_trigger_bar_end(bar: Candle, evidence: ReplayReceiptTimes, assessed_at: datetime) -> datetime | None:
    minute = timedelta(minutes=1)
    ended_at = bar.timestamp + minute
    if not assessed_at - minute < ended_at <= min(evidence.history_completed_at, evidence.quote_trade_at):
        return None
    return ended_at


def confirmed_opening_replay_break(
        *, opening: list[Candle], history: HistoricalDataResult, snapshot: MarketSnapshot,
        evidence: ReplayReceiptTimes, assessed_at: datetime, retest: bool = False,
) -> OpeningReplayBreak | None:
    """Use one measured opening-range trigger for the standalone SIM adapters."""
    minute = timedelta(minutes=1)
    range_end = opening[-1].timestamp + minute
    subsequent = [bar for bar in history if bar.timestamp >= range_end]
    if len(subsequent) < (2 if retest else 1) or any(
        bar.timestamp != range_end + index * minute for index, bar in enumerate(subsequent)
    ):
        return None
    last = subsequent[-1]
    bar_end = fresh_trigger_bar_end(last, evidence, assessed_at)
    if bar_end is None:
        return None
    high = max(bar.high for bar in opening)
    low = min(bar.low for bar in opening)
    breakout_index = -2 if retest else -1
    breakout = subsequent[breakout_index]
    baseline_volume = sum(bar.volume / len(opening) for bar in opening)
    if (snapshot.bid <= high or any(bar.low <= low for bar in subsequent)
            or any(bar.close > high for bar in subsequent[:breakout_index])
            or breakout.close <= high or breakout.volume <= baseline_volume or last.volume <= baseline_volume):
        return None
    setup = {
        "setup_family_id": "OPENING_RANGE_BREAKOUT", "trigger_level": high,
        "stop_level": low, "invalidation_level": low, "source": "canonical_pattern_result",
        "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                             "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
    }
    trigger, = TriggerEngine().evaluate_triggers(
        symbol=snapshot.symbol, candles=list(history), levels={}, structure={}, setups=[setup],
    )
    expected_trigger = "XL_ORB_RETEST" if retest else "XL_ORB_BREAK"
    if not trigger["trigger_ready_now"] or trigger["trigger_type"] != expected_trigger:
        return None
    return OpeningReplayBreak(high, low, range_end, bar_end, breakout.timestamp + minute, last, expected_trigger)


def validate_replay_evidence(
        replay: IntradayReplayCandidate, snapshot: MarketSnapshot | None, *,
        assessed_at: datetime, spread_max_pct: float) -> ReplayReceiptTimes | None:
    row, history = replay.candidate, replay.history
    if not isinstance(row, CandidateMetrics) or not replay.symbol:
        return None
    con_id = row.con_id
    if (type(con_id) is not int or con_id <= 0 or row.data_quality_ok is not True
            or row.data_quality_flags or row.data_integrity_flags
            or row.halted is not False or row.ssr is not False or not positive_number(row.reference_price)
            or not positive_number(row.rvol) or not positive_number(replay.target_r)
            or not isinstance(replay.maximum_hold, timedelta) or replay.maximum_hold <= timedelta(0)):
        return None
    # In-memory fixtures can omit the broker outcome. A supplied end must be backed by its callback.
    if (not isinstance(snapshot, MarketSnapshot) or snapshot.symbol != row.symbol
            or type(snapshot.con_id) is not int or snapshot.con_id != con_id
            or snapshot.snapshot_complete is not True or not confirmed_live_snapshot_feed(snapshot)
            or not snapshot_completion_consistent(
                snapshot.snapshot_complete, snapshot_end=snapshot.snapshot_completed_at_utc,
                reason=snapshot.completion_reason, broker_errors=snapshot.broker_errors,
            )
            or snapshot.data_quality_flags
            or not all(positive_number(value) for value in (snapshot.last, snapshot.bid, snapshot.ask))
            or snapshot.ask <= snapshot.bid
            or (snapshot.ask - snapshot.bid) / snapshot.last * 100 > spread_max_pct):
        return None
    availability = snapshot.field_availability
    missing_fields = snapshot.missing_fields_observed_at_utc
    if (
        not isinstance(availability, Mapping)
        or not isinstance(missing_fields, Mapping)
        or any(
            availability.get(field, True) is not True or field in missing_fields
            for field in ("bid", "ask", "last")
        )
    ):
        return None
    trade_at = aware_time(snapshot.market_timestamp_utc)
    if trade_at is None or evidence_rejection(snapshot_quote_evidence(snapshot), now=assessed_at) is not None:
        return None

    receipt = bound_replay_history(history, row=row, assessed_at=assessed_at)
    if receipt is None:
        return None
    request, _, completed = receipt
    if (request.bar_size_setting != "1 min" or request.what_to_show != "TRADES"
            or type(request.format_date) is not int or request.format_date != 2
            or request.timestamp_semantics != "UTC_BAR_START"
            or type(request.use_rth) is not int or request.use_rth not in {0, 1}
            or request.chart_options_empty is not True
            or not isinstance(request.duration_str, str) or not request.duration_str
            or not isinstance(request.end_date_time, str)):
        return None
    return ReplayReceiptTimes(completed, trade_at)


def bound_replay_history(
        history: HistoricalDataResult, *, row: CandidateMetrics, assessed_at: datetime,
) -> tuple[HistoricalRequestSpec, datetime, datetime] | None:
    """Use the same end, request and contract evidence for replay timeframes."""
    if (not isinstance(history, HistoricalDataResult) or history.status != "COMPLETE_BARS"
            or history.end_received is not True or history.error_code is not None
            or type(history.partial_count) is not int or history.partial_count != 0
            or type(history.request_id) is not int or history.request_id <= 0):
        return None
    identity, request = history.contract_identity, history.request_spec
    dispatched_identity = history.dispatched_contract_identity
    dispatched = aware_time(history.request_dispatched_at_utc)
    completed = aware_time(history.completed_at_utc)
    if (not isinstance(identity, CandidateIdentity)
            or not isinstance(dispatched_identity, CandidateIdentity)
            or type(identity.con_id) is not int
            or type(dispatched_identity.con_id) is not int
            or identity != dispatched_identity
            or (identity.symbol, identity.con_id, identity.sec_type, identity.currency) != (row.symbol, row.con_id, "STK", "USD")
            or not isinstance(request, HistoricalRequestSpec)
            or request.keep_up_to_date is not False or dispatched is None or completed is None
            or not dispatched <= completed <= assessed_at or not all(isinstance(bar, Candle) for bar in history)
            or abcd_candle_rejection(history, observed_at_utc=completed, require_clock=True)):
        return None
    return request, dispatched, completed


def bound_adjusted_replay_daily_history(
        history: HistoricalDataResult, *, row: CandidateMetrics, assessed_at: datetime,
) -> tuple[datetime, datetime] | None:
    """Admit explicitly synthetic daily adjusted-close fixtures only."""
    receipt = bound_replay_history(history, row=row, assessed_at=assessed_at)
    if receipt is None:
        return None
    request, dispatched, completed = receipt
    if (request.bar_size_setting != "1 day" or request.what_to_show != "ADJUSTED_LAST"
            or type(request.use_rth) is not int or request.use_rth != 1
            or type(request.format_date) is not int or request.format_date != 1
            or request.timestamp_semantics != "SIM_SESSION_CLOSE"):
        return None
    return dispatched, completed


def completed_rectangle(
        pattern: RangeBreakoutPattern, *, bars: list[Candle], symbol: str, spread: float,
        assessed_at: datetime) -> PatternResult | None:
    result = pattern.evaluate(PatternInputs(
        symbol=symbol, timeframe="1m", candles=bars, observed_at_utc=assessed_at,
        session_context=SessionContext.REGULAR, levels=LevelSet(), indicators=IndicatorSet(),
        liquidity_context=LiquidityContext(spread=spread),
        primary_timeframe="1m", execution_refinement_timeframe="1m", timeframe_provenance={"1m": "PRESENT"},
    ))
    return result if result.detected else None


def confirmed_rectangle_break(
        pattern: RangeBreakoutPattern, *, bars: list[Candle], symbol: str, spread: float,
        assessed_at: datetime) -> PatternResult | None:
    """Freeze the rectangle before the final bar and confirm through its native trigger."""
    if len(bars) < 2:
        return None
    result = completed_rectangle(
        pattern, bars=bars[:-1], symbol=symbol, spread=spread, assessed_at=bars[-1].timestamp,
    )
    if result is None:
        return None
    setup = {
        "setup_family_id": result.setup_family_id,
        "trigger_level": result.trigger_level,
        "stop_level": result.stop_level,
        "invalidation_level": result.invalidation_level,
        "source": "canonical_pattern_result",
        "setup_metadata": result.setup_metadata,
        "execution_stream": {
            "observed_at_utc": assessed_at.isoformat(),
            "execution_trigger_timeframe": "1m",
            "stream_provenance": "PRESENT",
        },
    }
    trigger, = TriggerEngine().evaluate_triggers(
        symbol=symbol, candles=bars, levels={}, structure={}, setups=[setup],
    )
    return result if trigger["trigger_ready_now"] and trigger["trigger_type"] == "BREAKOUT_HIGH" else None


def confirmed_flag_break(
        pattern_owner: BullFlagPattern, *, symbol: str, bars: list[Candle], formation: list[Candle],
        spread: float, assessed_at: datetime) -> PatternResult | None:
    """Confirm a measured bull flag using shared levels and the native trigger."""
    current = bars[-1]
    if current.close <= current.open:
        return None
    levels = LevelEngine().compute_levels(symbol, bars[:-1], {"session": "RTH"}, {})
    pattern = pattern_owner.evaluate(PatternInputs(
        symbol=symbol, timeframe="1m", candles=bars, observed_at_utc=assessed_at,
        session_context=SessionContext.REGULAR, levels=LevelSet(),
        indicators=IndicatorSet(ema9=levels["ema9"], ema20=levels["ema20"], vwap=levels["vwap"]),
        liquidity_context=LiquidityContext(spread=spread),
        primary_timeframe="1m", execution_refinement_timeframe="1m", timeframe_provenance={"1m": "PRESENT"},
    ))
    if not pattern.detected or current.low <= pattern.stop_level:
        return None
    setup = {
        "setup_family_id": pattern.setup_family_id,
        "trigger_level": pattern.trigger_level,
        "stop_level": pattern.stop_level,
        "invalidation_level": pattern.invalidation_level,
        "source": "canonical_pattern_result",
        "execution_stream": {
            "observed_at_utc": assessed_at.isoformat(),
            "execution_trigger_timeframe": "1m",
            "stream_provenance": "PRESENT",
        },
    }
    trigger, = TriggerEngine().evaluate_triggers(
        symbol=symbol, candles=bars, levels={"spread": spread, "avg_volume": mean(bar.volume for bar in formation)},
        structure={}, setups=[setup],
    )
    return pattern if trigger["trigger_ready_now"] and trigger["trigger_type"] == "BULL_FLAG_BREAKOUT" else None


def confirmed_ema_pullback(
        *, symbol: str, bars: list[Candle], snapshot: MarketSnapshot, rvol: float, assessed_at: datetime,
) -> PatternResult | None:
    """Confirm an EMA reclaim using levels from before the trigger candle."""
    levels = LevelEngine().compute_levels(symbol, bars[:-1], {"session": "RTH"}, {})
    reclaim = detect_ema_pullback(PatternInputs(
        symbol=symbol, timeframe="1m", candles=bars, observed_at_utc=assessed_at,
        session_context=SessionContext.REGULAR, levels=LevelSet(),
        indicators=IndicatorSet(ema9=levels["ema9"], ema20=levels["ema20"], vwap=levels["vwap"]),
        liquidity_context=LiquidityContext(spread=snapshot.ask - snapshot.bid, rvol=rvol),
        primary_timeframe="1m", execution_refinement_timeframe="1m", timeframe_provenance={"1m": "PRESENT"},
    ))
    if not reclaim.detected or not reclaim.stop_level < reclaim.trigger_level < snapshot.bid:
        return None
    trigger, = TriggerEngine().evaluate_triggers(
        symbol=symbol, candles=bars, levels={"rvol": rvol}, structure={}, setups=[{
            "setup_family_id": reclaim.setup_family_id, "trigger_level": reclaim.trigger_level,
            "stop_level": reclaim.stop_level, "invalidation_level": reclaim.invalidation_level,
            "source": "canonical_pattern_result",
            "execution_stream": {"observed_at_utc": assessed_at.isoformat(),
                                 "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT"},
        }],
    )
    return reclaim if trigger["trigger_ready_now"] and trigger["trigger_type"] == "XL_EMA_PULLBACK_BREAKOUT" else None


def replay_fill_follows_entry(intent: TradeIntent, filled_at: datetime) -> bool:
    """A completed trigger may predate the history and quote used to enter."""
    metadata = intent.setup_metadata
    if not isinstance(metadata, dict):
        return False
    trigger_end = aware_time(metadata.get("trigger_completed_at_utc"))
    entry_at = aware_time(metadata.get("entry_assessed_at_utc"))
    fill = aware_time(filled_at)
    return (trigger_end is not None and entry_at is not None and fill is not None
            and trigger_end <= entry_at <= fill)


def long_replay_exit_reason(intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                            filled_at: datetime, failure_level: float,
                            stop_reason: str, failure_reason: str,
                            cutoff_key: str = "opening_cutoff_utc",
                            cutoff_reason: str = "REPLAY_OPENING_CUTOFF") -> str | None:
    metadata = intent.setup_metadata or {}
    cutoff = aware_time(metadata.get(cutoff_key))
    assessed, filled, started = (aware_time(value) for value in (assessed_at, filled_at, bar.timestamp))
    max_hold = metadata.get("replay_maximum_hold_seconds")
    if (not intent.synthetic or intent.direction != "LONG"
            or cutoff is None or assessed is None or filled is None or started is None
            or not all(positive_number(value) for value in (intent.stop_loss_price, intent.take_profit_price,
                                                           failure_level, max_hold))
            or started < filled or started + timedelta(minutes=1) > assessed
            or abcd_candle_rejection([bar], observed_at_utc=assessed, require_clock=True)):
        return None
    if bar.low <= intent.stop_loss_price:
        return stop_reason
    if bar.high >= intent.take_profit_price:
        return "REPLAY_TARGET"
    if bar.close <= failure_level:
        return failure_reason
    if assessed >= cutoff:
        return cutoff_reason
    if (assessed - filled).total_seconds() >= max_hold:
        return "REPLAY_TIME_STOP"
    return None
