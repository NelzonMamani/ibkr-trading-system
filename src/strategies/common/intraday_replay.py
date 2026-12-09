"""Shared end-confirmed evidence and long exits for offline intraday replays."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from numbers import Real

from src.domain.market_snapshot import MarketSnapshot
from src.domain.quote_freshness import evidence_rejection, snapshot_quote_evidence
from src.ibkr.market_data_client import HistoricalDataResult, HistoricalRequestSpec
from src.market_data.candidate_identity import CandidateIdentity
from src.market_data.session_pct_change import covered_opening_window, normalize_session_label
from src.models.data_models import TradeIntent
from src.scanner.result_models import CandidateMetrics
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection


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
    if (not isinstance(snapshot, MarketSnapshot) or snapshot.symbol != row.symbol
            or type(snapshot.con_id) is not int or snapshot.con_id != con_id
            or snapshot.snapshot_complete is not True or snapshot.market_data_type_confirmed is not True
            or snapshot.returned_market_data_type != "LIVE" or snapshot.data_quality_flags
            or not all(positive_number(value) for value in (snapshot.last, snapshot.bid, snapshot.ask))
            or snapshot.ask <= snapshot.bid
            or (snapshot.ask - snapshot.bid) / snapshot.last * 100 > spread_max_pct):
        return None
    trade_at = aware_time(snapshot.market_timestamp_utc)
    if trade_at is None or evidence_rejection(snapshot_quote_evidence(snapshot), now=assessed_at) is not None:
        return None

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
            or (identity.symbol, identity.con_id, identity.sec_type, identity.currency) != (row.symbol, con_id, "STK", "USD")
            or not isinstance(request, HistoricalRequestSpec)
            or request.bar_size_setting != "1 min" or request.what_to_show != "TRADES"
            or type(request.format_date) is not int or request.format_date != 2 or request.timestamp_semantics != "UTC_BAR_START"
            or request.keep_up_to_date is not False or dispatched is None or completed is None
            or not dispatched <= completed <= assessed_at or not all(isinstance(bar, Candle) for bar in history)
            or abcd_candle_rejection(history, observed_at_utc=completed, require_clock=True)):
        return None
    return ReplayReceiptTimes(completed, trade_at)


def long_replay_exit_reason(intent: TradeIntent, *, bar: Candle, assessed_at: datetime,
                            filled_at: datetime, failure_level: float,
                            stop_reason: str, failure_reason: str) -> str | None:
    metadata = intent.setup_metadata or {}
    cutoff = aware_time(metadata.get("opening_cutoff_utc"))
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
        return "REPLAY_OPENING_CUTOFF"
    if (assessed - filled).total_seconds() >= max_hold:
        return "REPLAY_TIME_STOP"
    return None
