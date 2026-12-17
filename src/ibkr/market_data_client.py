from __future__ import annotations

from src.domain.quote_freshness import quote_time_rejection
from src.ibkr.quote_diagnostics import record_time_assessment, timestamp_input_facts

from src.core.acquisition import AcquisitionCancelled, AcquisitionDeadlineExceeded, checkpoint, cycle_cache, contract_key, cooperative_await, bounded_timeout, history_attempt_cache, historical_enrichment_attempt, history_enrichment, HISTORY_ATTEMPT_MAX_REQUESTS

import asyncio
import copy
from contextlib import nullcontext, contextmanager
from dataclasses import asdict, dataclass, field, replace
from collections.abc import Sequence
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
import math
import os
import json
import time
from typing import Any, Optional, TYPE_CHECKING
import threading

from src.runtime.async_runtime_bootstrap import safe_import_ib_insync
from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
from src.ibkr.contract_qualification import qualify_contracts_resilient
from src.ibkr.evidence_safety import sanitize


from src.config.config_resolver import get_config
from src.config.runtime_config import (
    get_ibkr_client_id,
    get_ibkr_default_currency,
    get_ibkr_default_exchange,
    get_ibkr_host,
    get_ibkr_market_data_type,
    get_ibkr_port,
    get_ibkr_snapshot_timeout_seconds,
)

if TYPE_CHECKING:
    from src.market_data.candidate_identity import CandidateIdentity
    from src.adapters.brokers.ibkr.ibkr_connection_manager import IbkrConnectionManager


# IBKR documents tickSnapshotEnd at about 11 seconds from snapshot request.
# Allow one polling/scheduling margin on this explicit route only.
_COMPLETED_SNAPSHOT_TIMEOUT_SECONDS = 12.0
_DATETIME_TYPE = datetime
ADV20_LOOKBACK_DAYS = 35


@dataclass(frozen=True)
class HistoricalRequestSpec:
    """Detached facts from the actual SDK dispatch, never inferred from bars."""
    end_date_time: str | None
    duration_str: str | None
    bar_size_setting: str | None
    what_to_show: str | None
    use_rth: int
    format_date: int
    keep_up_to_date: bool
    chart_options_empty: bool
    timestamp_semantics: str | None = None


def historical_request_spec(*, end_date_time, duration_str, bar_size_setting,
                            what_to_show, use_rth, format_date, keep_up_to_date,
                            chart_options):
    """Call only at dispatch with the effective, transmitted arguments."""
    texts = tuple(value if type(value) is str else None for value in
                  (end_date_time, duration_str, bar_size_setting, what_to_show))
    supported = texts[2] in {"10 secs", "1 min", "5 mins"} and format_date == 2
    return HistoricalRequestSpec(*texts, use_rth, format_date, keep_up_to_date, not bool(chart_options),
        "UTC_BAR_START" if supported else None)


def record_premarket_history(transport, request_id, spec, state, *, owned, cancellation):
    """Project the existing request receipt into the supervised PRE evidence stream."""
    if os.environ.get("PR1090_PREMARKET_HISTORY_EVIDENCE") != "1":
        return
    facts = {
        "transport": transport,
        "request_id": request_id,
        "request_spec": asdict(spec) if spec is not None else None,
        "dispatched_utc": state.get("request_dispatched_at_utc"),
        "completed_utc": state.get("completed_at_utc"),
        "outcome": state["status"],
        "end_received": state["end_received"],
        "owned_at_retirement": owned,
        "cancellation": cancellation,
    }
    print("[IBKR][HISTORICAL_PRE_EVIDENCE] " + json.dumps(facts, sort_keys=True))


@dataclass(frozen=True)
class HistoricalDataResult(Sequence):
    """End-confirmed history facts. Incomplete partial bars are never exposed.

    Sequence compatibility preserves bar consumers, not completion authority:
    adapters must retain this object (or explicitly project its outcome).
    """
    status: str
    bars: tuple = ()
    end_received: bool = False
    request_id: int | None = None
    error_code: int | None = None
    partial_count: int = 0
    fallback_attempted: bool = False
    reused: bool = False
    # Optional acquisition identity; sequence compatibility never invents it.
    contract_identity: CandidateIdentity | None = None
    dispatched_contract_identity: CandidateIdentity | None = None
    request_spec: HistoricalRequestSpec | None = None
    request_dispatched_at_utc: str | None = None
    completed_at_utc: str | None = None
    callback_start: str | None = None
    callback_end: str | None = None
    raw_bar_timestamps: tuple = ()
    source_bar_count: int | None = None
    raw_source_bars: tuple | None = None
    normalization_source_bars: tuple | None = None
    normalization_selected_count: int | None = None
    normalization_rejected_count: int | None = None
    normalized_raw_bar_timestamps: tuple = ()
    volume_basis: dict | None = None

    def __post_init__(self):
        if self.status in {"COMPLETE_BARS", "COMPLETE_EMPTY"} and not self.end_received:
            object.__setattr__(self, "status", "UNVERIFIED")
        if self.status == "COMPLETE_EMPTY" and self.bars:
            object.__setattr__(self, "status", "UNVERIFIED")
        if not self.completed:
            object.__setattr__(self, "bars", ())
        else:
            object.__setattr__(self, "bars", tuple(self.bars))

    @property
    def completed(self):
        return self.end_received and self.status in {"COMPLETE_BARS", "COMPLETE_EMPTY"}

    def __len__(self):
        return len(self.bars)

    def __getitem__(self, index):
        return self.bars[index]


@dataclass(frozen=True)
class HistoricalVolumeResult(Sequence):
    average: int | None
    window: int | None
    history: HistoricalDataResult

    def __post_init__(self):
        if not isinstance(self.history, HistoricalDataResult):
            object.__setattr__(self, "history", HistoricalDataResult("UNVERIFIED"))
        if not self.history.completed or not self.history:
            object.__setattr__(self, "average", None)
            object.__setattr__(self, "window", None)

    def __len__(self):
        return 2

    def __getitem__(self, index):
        return (self.average, self.window)[index]


def historical_result(value):
    # A plain list has no end witness, including an empty list. Never manufacture
    # completion from truthiness, SDK return, publisher flags or a cached value.
    if isinstance(value, HistoricalDataResult):
        return value
    return HistoricalDataResult("UNVERIFIED")


def historical_binding_result(result, contract, expected_spec):
    """Check an existing witness; missing metadata is never manufactured here."""
    from src.market_data.candidate_identity import CandidateIdentity
    actual = CandidateIdentity.from_contract(contract)
    if any(identity is not None and identity != actual for identity in
           (result.contract_identity, result.dispatched_contract_identity)):
        return replace(result, status="CONTRACT_IDENTITY_CONFLICT")
    if result.request_spec is not None and result.request_spec != expected_spec:
        return replace(result, status="REQUEST_SPEC_CONFLICT")
    if (result.normalization_selected_count is None and result.raw_source_bars is not None
            and result.completed and historical_bar_facts(result.bars) != result.raw_source_bars):
        return replace(result, status="SOURCE_BAR_CONFLICT")
    return result


def _selected_prior_daily_rows(bars, window, *, now=None):
    """Return the latest observed prior NY sessions without inventing a count."""
    if type(window) is not int or window < 1:
        return None
    try:
        observed = now if now is not None else datetime.now(timezone.utc)
        if isinstance(observed, str):
            observed = datetime.fromisoformat(observed)
        if not isinstance(observed, _DATETIME_TYPE) or observed.utcoffset() is None:
            return None
        cutoff = observed.astimezone(ZoneInfo("America/New_York")).date()
        if isinstance(bars, HistoricalDataResult):
            completed = bars.completed_at_utc
            if completed is not None:
                if isinstance(completed, str):
                    completed = datetime.fromisoformat(completed)
                if (not isinstance(completed, _DATETIME_TYPE) or completed.utcoffset() is None
                        or completed > observed):
                    return None
                # Reviewing an old result tomorrow cannot complete the daily
                # bar that was still developing when the source returned it.
                cutoff = min(
                    cutoff,
                    completed.astimezone(ZoneInfo("America/New_York")).date(),
                )
            elif bars.request_spec is not None or bars.raw_source_bars is not None:
                return None
        prior, seen = [], set()
        for bar in bars:
            value = getattr(bar, "date", None)
            if value is None:
                value = getattr(bar, "trading_date", None)
            if type(value) is date:
                day = value
            elif type(value) is str and (
                    len(value) == 8 and value.isascii() and value.isdigit()
                    or len(value) == 10 and value[4] == "-" and value[7] == "-"):
                day = date.fromisoformat(value)
                if value not in (day.isoformat(), day.strftime("%Y%m%d")):
                    return None
            else:
                return None
            if day in seen or day > cutoff:
                return None
            seen.add(day)
            if day < cutoff:
                prior.append((day, bar))
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None
    return tuple(sorted(prior, key=lambda row: row[0])[-window:])


def selected_prior_daily_dates(bars, window, *, now=None):
    """Expose the exact dates selected for a completed ADV denominator receipt."""
    selected = _selected_prior_daily_rows(bars, window, now=now)
    if not selected:
        return None
    return tuple(day.isoformat() for day, _bar in selected)


def average_daily_bar_volume(bars, window, *, now=None):
    """Average only uniquely dated prior NY days; leave source bars untouched.

    historicalDataEnd completes a request, including any developing daily bar.
    A future, malformed or repeated date makes that daily series ambiguous.
    """
    total, count = selected_prior_daily_volume_total(bars, window, now=now)
    if total is None:
        return None, None
    return total // count, count


def selected_prior_daily_volume_total(bars, window, *, now=None):
    """Return the exact share sum and count for the selected prior sessions."""
    selected = _selected_prior_daily_rows(bars, window, now=now)
    if not selected:
        return None, None
    # Availability and value authority belong to the selected dates only. An
    # older missing observation must not replace or reject a valid last-N sample.
    selected_raw = [getattr(bar, "volume", None) for _day, bar in selected]
    if any(value is None for value in selected_raw):
        return None, None
    volumes = []
    for value in selected_raw:
        if type(value) is int:
            volumes.append(value)
        elif (isinstance(value, Decimal) and value.is_finite()
              and value == value.to_integral_value()):
            volumes.append(int(value))
        elif type(value) is float and math.isfinite(value) and value.is_integer():
            volumes.append(int(value))
        else:
            return None, None
    # A finite SDK unset-size sentinel can look valid after division.
    # Check each whole count before summing, retaining exact large integers.
    from src.domain.volume_evidence import _valid_raw_volume
    if not volumes or any(not _valid_raw_volume(value) for value in volumes):
        return None, None
    return sum(volumes), len(volumes)


def exact_raw_volume(value):
    """Preserve SDK Decimal evidence without silently rounding share counts.

    Integral decimals have an exact JSON integer representation. Fractional or
    nonfinite decimals remain explicit text, which native volume and calibration
    consumers reject rather than treating a rounded float as share authority.
    Legacy int/float inputs retain their existing representation.
    """
    if isinstance(value, Decimal):
        if value.is_finite() and value == value.to_integral_value():
            return int(value)
        return str(value)
    return value


def historical_bar_facts(bars):
    """Detached callback input values; mutable SDK bar objects are not a fence."""
    return tuple({key: copy.deepcopy(exact_raw_volume(getattr(bar, key, None))
                  if key == "volume" else getattr(bar, key, None)) for key in
                  ("date", "open", "high", "low", "close", "volume")} for bar in bars)


def _market_data_type_code(market_data_type: str) -> int:
    normalized = (market_data_type or "").upper()
    if normalized == "LIVE":
        return 1
    if normalized == "DELAYED":
        return 3
    if normalized == "DELAYED_FROZEN":
        return 4
    if normalized == "FROZEN":
        return 2
    return 1


def _clean(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(numeric) or not math.isfinite(numeric):
        return None
    return numeric


def _returned_market_data_type(ticker) -> str:
    # A requested mode (and ib_insync's default value of 1) is not a callback.
    if getattr(ticker, "marketDataTypeConfirmed", False) is not True:
        return "UNKNOWN"
    return {1: "LIVE", 2: "FROZEN", 3: "DELAYED", 4: "DELAYED_FROZEN"}.get(
        getattr(ticker, "marketDataType", None), "UNKNOWN"
    )


def _market_data_type_flags(market_data_type: str | None) -> list[str]:
    normalized = (market_data_type or "UNKNOWN").upper()
    flags: list[str] = []
    if normalized not in {"LIVE", "FROZEN", "DELAYED", "DELAYED_FROZEN"}:
        flags.append("MD_TYPE_UNKNOWN")
    if normalized in {"DELAYED", "DELAYED_FROZEN"}:
        flags.append("MD_DELAYED")
    if normalized in {"FROZEN", "DELAYED_FROZEN"}:
        flags.append("MD_FROZEN")
    return flags


def _resolve_snapshot_timestamp(ticker) -> datetime | None:
    # ib_insync.time is transport receipt time, not the time of the market data.
    raw_time = getattr(ticker, "lastTime", None) or getattr(ticker, "rtTime", None)
    if raw_time is None and getattr(ticker, "timestampSource", None) == "BROKER":
        raw_time = getattr(ticker, "time", None)
    if isinstance(raw_time, datetime):
        if raw_time.tzinfo is None:
            raw_time = raw_time.replace(tzinfo=timezone.utc)
        return raw_time.astimezone(timezone.utc)
    return None


_PRICE_TICKS = {1: "bid", 2: "ask", 4: "last", 6: "high", 7: "low", 9: "close", 14: "open",
                66: "bid", 67: "ask", 68: "last", 72: "high", 73: "low", 75: "close", 76: "open"}
_SIZE_TICKS = {0: "bid_size", 3: "ask_size", 5: "last_size", 8: "volume",
               69: "bid_size", 70: "ask_size", 71: "last_size", 74: "volume"}


def _record_field_receipt(ticker, fields) -> None:
    received = datetime.now(timezone.utc)
    ticker.receivedAt = received
    if not hasattr(ticker, "fieldReceivedAt"):
        ticker.fieldReceivedAt = {}
    for name in fields:
        if name:
            ticker.fieldReceivedAt[name] = received.isoformat()


def _copy_snapshot_ticker(ticker):
    # Numeric/time attributes are immutable. Copy mutable authority metadata too,
    # without traversing SDK event handlers, contracts or synchronization objects.
    observed = copy.copy(ticker)
    observed.timestampInput = dict(getattr(ticker, 'timestampInput', {}) or {})
    observed.fieldReceivedAt = dict(getattr(ticker, "fieldReceivedAt", {}) or {})
    observed.brokerErrors = copy.deepcopy(getattr(ticker, "brokerErrors", []) or [])
    return observed


def _snapshot_authority_metadata(ticker, fields, *, completed_at, completion_reason):
    def utc(attr):
        value = getattr(ticker, attr, None)
        return value.isoformat() if isinstance(value, datetime) else None

    return {
        "market_data_type_confirmation_source": (
            "IBKR_MARKET_DATA_TYPE_CALLBACK"
            if _returned_market_data_type(ticker) != "UNKNOWN" else "UNKNOWN"
        ),
        "request_started_at_utc": utc("requestStartedAt"),
        "request_completed_at_utc": completed_at.isoformat(),
        "snapshot_completed_at_utc": utc("snapshotEndedAt"),
        "completion_reason": completion_reason,
        "field_availability": {name: value is not None for name, value in fields.items()},
        "field_received_at_utc": dict(getattr(ticker, "fieldReceivedAt", {})),
        # This is when absence was observed, never a fabricated market timestamp.
        "missing_fields_observed_at_utc": {
            name: completed_at.isoformat() for name, value in fields.items() if value is None
        },
        "broker_errors": list(getattr(ticker, "brokerErrors", [])),
    }


def _track_insync_snapshot_callbacks(ib):
    """Retain callback authority omitted by ib_insync's reusable Ticker objects."""
    wrapper = getattr(ib, "wrapper", None)
    if not isinstance(getattr(wrapper, "reqId2Ticker", None), dict):
        return None
    tracked = getattr(wrapper, "_snapshot_authority_requests", None)
    if tracked is not None:
        return tracked
    tracked = {}
    wrapper._snapshot_authority_requests = tracked
    original_type = wrapper.marketDataType
    original_end = wrapper.tickSnapshotEnd
    original_string = wrapper.tickString
    original_price = wrapper.priceSizeTick
    original_size = wrapper.tickSize
    original_error = wrapper.error

    def market_data_type(req_id, data_type):
        original_type(req_id, data_type)
        ticker = tracked.get(req_id)
        if ticker is not None:
            ticker.marketDataTypeConfirmed = data_type in {1, 2, 3, 4}
            ticker.marketDataTypeReceivedAt = datetime.now(timezone.utc)

    def snapshot_end(req_id):
        ticker = tracked.get(req_id)
        if ticker is not None:
            ticker.snapshotEnd = True
            ticker.snapshotEndedAt = datetime.now(timezone.utc)
        original_end(req_id)

    def tick_string(req_id, tick_type, value):
        original_string(req_id, tick_type, value)
        ticker = tracked.get(req_id)
        if ticker is not None and tick_type in {45, 88}:
            try:
                ticker.lastTime = datetime.fromtimestamp(float(value), timezone.utc)
            except (TypeError, ValueError, OverflowError, OSError):
                return
            ticker.timestampInput = timestamp_input_facts(value, ticker.lastTime, datetime.now(timezone.utc), tick_type)
            _record_field_receipt(ticker, ["market_timestamp"])

    def price_size_tick(req_id, tick_type, price, size):
        original_price(req_id, tick_type, price, size)
        ticker = tracked.get(req_id)
        if ticker is not None and tick_type in _PRICE_TICKS:
            field = _PRICE_TICKS[tick_type]
            _record_field_receipt(ticker, [field] + ([field + "_size"] if field in {"bid", "ask", "last"} else []))

    def tick_size(req_id, tick_type, size):
        original_size(req_id, tick_type, size)
        ticker = tracked.get(req_id)
        if ticker is not None and tick_type in _SIZE_TICKS:
            _record_field_receipt(ticker, [_SIZE_TICKS[tick_type]])

    def error(req_id, code, message, *args):
        ticker = tracked.get(req_id)
        if ticker is not None:
            ticker.brokerErrors.append(sanitize({
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "req_id": req_id, "code": int(code), "message": message,
                "symbol": getattr(ticker.contract, "symbol", None),
                "request_type": "MARKET_SNAPSHOT",
            }))
        original_error(req_id, code, message, *args)

    wrapper.marketDataType = market_data_type
    wrapper.tickSnapshotEnd = snapshot_end
    wrapper.tickString = tick_string
    wrapper.priceSizeTick = price_size_tick
    wrapper.tickSize = tick_size
    wrapper.error = error
    return tracked


def _prepare_snapshot_ticker(ib, ticker, requested_type, tracked, started_at):
    if tracked is None and hasattr(ticker, "marketDataTypeConfirmed"):
        # Native adapter constructs a fresh ticker before sending the request.
        return
    # ib_insync reuses tickers: cached values and its default LIVE type cannot
    # certify the current request. Its event loop has not yielded yet. Keep
    # numeric defaults as NaN because the SDK performs numeric operations.
    for attr in (
        "bid", "ask", "last", "close", "volume", "open", "high", "low", "vwap",
        "bidSize", "askSize", "lastSize", "changePercent",
    ):
        setattr(ticker, attr, float("nan"))
    for attr in ("lastTime", "rtTime", "time", "receivedAt", "marketDataType",
                 "marketDataTypeReceivedAt", "snapshotEndedAt"):
        setattr(ticker, attr, None)
    ticker.snapshotEnd = False
    ticker.marketDataTypeConfirmed = False
    ticker.requestedMarketDataType = _market_data_type_code(requested_type)
    ticker.requestStartedAt = started_at
    ticker.fieldReceivedAt = {}
    ticker.brokerErrors = []
    if tracked is not None:
        req_id = ib.wrapper.ticker2ReqId["mktData"].get(ticker)
        if req_id is not None and ib.wrapper.reqId2Ticker.get(req_id) is ticker:
            ticker.reqId = req_id
            tracked[req_id] = ticker


@dataclass(frozen=True)
class MarketDataSnapshot:
    symbol: str
    bid: Optional[float]
    ask: Optional[float]
    last: Optional[float]
    bid_size: Optional[float]
    ask_size: Optional[float]
    last_size: Optional[float]
    volume: Optional[float]
    vwap: Optional[float]
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: Optional[float]
    change_percent: Optional[float]
    spread: Optional[float]
    timestamp_utc: Optional[str]
    data_quality_flags: list[str] = field(default_factory=list)
    requested_market_data_type: str = "UNKNOWN"
    returned_market_data_type: str = "UNKNOWN"
    market_data_type_confirmed: bool = False
    timestamp_source: str = "UNKNOWN"
    received_at_utc: Optional[str] = None
    market_data_type_received_at_utc: Optional[str] = None
    request_id: Optional[int] = None
    snapshot_complete: bool = False
    market_data_type_confirmation_source: str = "UNKNOWN"
    request_started_at_utc: Optional[str] = None
    request_completed_at_utc: Optional[str] = None
    snapshot_completed_at_utc: Optional[str] = None
    completion_reason: str = "NOT_REQUESTED"
    field_availability: dict[str, bool] = field(default_factory=dict)
    field_received_at_utc: dict[str, str] = field(default_factory=dict)
    missing_fields_observed_at_utc: dict[str, str] = field(default_factory=dict)
    broker_errors: list[dict] = field(default_factory=list)
    snapshot_attempts: list[dict] = field(default_factory=list)
    # Factual request scope; absent legacy facts remain unavailable.
    con_id: Optional[int] = None
    client_id: Optional[int] = None
    connection_epoch: Optional[int] = None
    volume_evidence: Optional[dict[str, object]] = None


class MarketDataClient:
    """Read-only market data client backed by ib_insync."""

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        client_id: int | None = None,
        market_data_type: str | None = None,
        snapshot_timeout_seconds: int | None = None,
        default_exchange: str | None = None,
        default_currency: str | None = None,
        connection_manager: "IbkrConnectionManager | None" = None,
        allow_direct_connection: bool = True,
    ) -> None:
        self.host = host or get_ibkr_host()
        self.port = port or get_ibkr_port()
        self.client_id = client_id or get_ibkr_client_id()
        self.market_data_type = market_data_type or get_ibkr_market_data_type()
        self.snapshot_timeout_seconds = (
            snapshot_timeout_seconds or get_ibkr_snapshot_timeout_seconds()
        )
        self.default_exchange = default_exchange or get_ibkr_default_exchange()
        self.default_currency = default_currency or get_ibkr_default_currency()
        self.connection_manager = connection_manager
        self.allow_direct_connection = allow_direct_connection
        self.ib = None
        if self.connection_manager is None:
            IB, _, _ = safe_import_ib_insync()
            self.ib = IB()
        self._scanner_results_received = False
        self._scanner_request_active = False
        self._recent_error_codes: dict[str, int] = {}
        self._broker_error_events: list[dict] = []
        self.last_snapshot_debug: dict[str, Any] = {}
        try:
            if self.ib is not None:
                self.ib.errorEvent += self._on_ib_error
        except Exception:
            pass

    def _resolve_ib_client(self):
        if self.connection_manager is not None:
            if self.ib is None or not self.ib.isConnected():
                self.ib = self.connection_manager.get_client()
            return self.ib
        if self.ib is None:
            raise RuntimeError("IBKR client not initialized")
        return self.ib

    @staticmethod
    def _snapshot_scope_integer(value, *, minimum=0):
        return value if type(value) is int and value >= minimum else None

    @classmethod
    def _snapshot_native_client_id(cls, client):
        value = getattr(client, "client_id", None)
        if value is None:
            value = getattr(getattr(client, "client", None), "clientId", None)
        return cls._snapshot_scope_integer(value)

    def _snapshot_request_client(self, expected_client=None, expected_connection_epoch=None):
        if expected_client is None and expected_connection_epoch is None:
            client = self._resolve_ib_client()
            # Retain the actual resolver result, including compatibility
            # adapters which supply their existing client through that seam.
            if getattr(self, "ib", None) is None:
                self.ib = client
            return client
        client = getattr(self, "ib", None)
        epoch = self._snapshot_scope_integer(getattr(client, "_position_connection_epoch", None))
        if (expected_client is None or client is not expected_client or epoch is None
                or (expected_connection_epoch is not None
                    and (type(expected_connection_epoch) is not int or epoch != expected_connection_epoch))
                or not callable(getattr(client, "isConnected", None)) or not client.isConnected()
                or getattr(getattr(client, "_stop_event", None), "is_set", lambda: False)()):
            raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_UNAVAILABLE")
        return client

    def _snapshot_scope_unchanged(self, client, epoch, client_id, *, connected):
        return (getattr(self, "ib", client) is client
                and getattr(client, "_position_connection_epoch", None) == epoch
                and self._snapshot_native_client_id(client) == client_id
                and (not connected or client.isConnected())
                and not getattr(getattr(client, "_stop_event", None), "is_set", lambda: False)())

    def _run_async(self, coro):
        """
        Robust async runner that works in:
        - main thread
        - ThreadPoolExecutor threads
        - ib_insync environments
        """
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError as exc:
            if "There is no current event loop in thread" in str(exc):
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
            else:
                raise

        if loop.is_running():
            ib = self._resolve_ib_client()
            runner = getattr(ib, "run", None)
            if callable(runner):
                return runner(coro)
            raise RuntimeError(
                "No valid async runner available (loop running but no ib.run)"
            )

        return loop.run_until_complete(coro)

    def _on_ib_error(self, req_id, error_code, error_string, contract=None) -> None:
        event = sanitize({
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "req_id": req_id,
            "symbol": getattr(contract, "symbol", None),
            "code": int(error_code),
            "message": error_string,
        })
        self._broker_error_events.append(event)
        del self._broker_error_events[:-256]
        print(f"[IBKR][BROKER_ERROR] {json.dumps(event, sort_keys=True)}")
        code = str(error_code)
        self._recent_error_codes[code] = self._recent_error_codes.get(code, 0) + 1
        if int(error_code) == 162 and self._scanner_results_received and not self._scanner_request_active:
            print(f"[IBKR][INFO] code=162 msg={error_string} context=scanner_cancel_after_results")
        elif int(error_code) in {10197}:
            print(f"[IBKR][WARN] code={error_code} msg={error_string}")

    def request_scanner_data(self, subscription):
        ib = self._resolve_ib_client()
        self._scanner_request_active = True
        self._scanner_results_received = False
        try:
            rows = ib.reqScannerData(subscription)
            self._scanner_results_received = bool(rows)
            return rows
        finally:
            self._scanner_request_active = False

    def connect(self) -> None:
        if self.connection_manager is not None:
            self.ib = self.connection_manager.get_client()
            return
        if not self.allow_direct_connection:
            raise RuntimeError(
                "IBKR connections must be created only by IBKRConnectionManager"
            )
        ib = self._resolve_ib_client()
        if ib.isConnected():
            return
        print(
            "[IBKR][MD] Connecting "
            f"host={self.host} port={self.port} client_id={self.client_id}"
        )
        connect_coro = ib.connectAsync(
            self.host,
            self.port,
            clientId=self.client_id,
            timeout=5,
        )
        try:
            if callable(getattr(ib, "run", None)):
                connected = ib.run(connect_coro)
            else:
                connected = asyncio.run(connect_coro)
        except Exception:
            connect_coro.close()
            raise
        if not connected:
            raise RuntimeError("IBKR market data connection failed")
        server_version = None
        try:
            server_version = ib.client.serverVersion()
        except Exception:
            server_version = None
        data_type_code = _market_data_type_code(self.market_data_type)
        print(
            "[IBKR][MD] Connected "
            f"serverVersion={server_version} host={self.host} port={self.port}"
        )
        print(
            "[IBKR][MD] Market data type set "
            f"type={self.market_data_type} code={data_type_code}"
        )
        ib.reqMarketDataType(data_type_code)

    def disconnect(self) -> None:
        if self.connection_manager is not None:
            disconnect = getattr(self.connection_manager, "disconnect", None)
            if callable(disconnect):
                try:
                    disconnect(reason="market_data_client_disconnect")
                except TypeError:
                    disconnect()
            self.ib = None
            return
        ib = self._resolve_ib_client()
        if not ib.isConnected():
            return
        try:
            client = getattr(ib, "client", None)
            thread = getattr(client, "_thread", None)
            if thread is not None and thread is threading.current_thread():
                print("[IBKR][MD] Disconnect skipped to avoid joining current thread")
                if client is not None:
                    client.disconnect()
                return
            ib.disconnect()
            print("[IBKR][MD] Disconnected")
        except RuntimeError as exc:
            if "cannot join current thread" in str(exc):
                print("[IBKR][MD] Disconnect skipped to avoid joining current thread")
                client = getattr(ib, "client", None)
                if client is not None:
                    client.disconnect()
                return
            raise

    def qualify_contract(self, symbol: str, *, expected_client=None, expected_connection_epoch=None):
        # Native descriptors need no optional async SDK or worker event loop.
        # Verify strict scope before choosing; never resolve just to guess kind.
        client = (self._snapshot_request_client(expected_client, expected_connection_epoch)
                  if expected_client is not None or expected_connection_epoch is not None
                  else getattr(self, "ib", None))
        from ibapi.client import EClient
        if isinstance(client, EClient):
            from ibapi.contract import Contract
            contract = Contract()
            contract.symbol = str(symbol or "").upper()
            contract.secType, contract.exchange, contract.currency = "STK", "SMART", "USD"
        else:
            safe_import_ib_insync()
            from ib_insync import Contract
            contract = Contract(
                symbol=str(symbol or "").upper(),
                secType="STK",
                exchange="SMART",
                currency="USD",
            )
        qualified = (self.qualifyContracts(contract) if expected_client is None and expected_connection_epoch is None
                     else self.qualifyContracts(contract, expected_client=expected_client,
                                                expected_connection_epoch=expected_connection_epoch))
        if qualified:
            return qualified[0]
        raise RuntimeError(
            f"CONTRACT_QUALIFY_FAILED symbol={contract.symbol} error=NO_QUALIFIED_CONTRACT"
        )

    def get_contract_reference_metadata(self, contract) -> dict:
        """Read existing adapter evidence without connecting or issuing requests."""
        reader = getattr(self.ib, "get_contract_reference_metadata", None)
        return reader(contract) if callable(reader) else {}

    def qualifyContracts(self, *contracts, expected_client=None, expected_connection_epoch=None):
        """
        Compatibility wrapper for ib_insync-style APIs used by the
        snapshot enrichment layer.
        """
        checkpoint()
        cache = cycle_cache()
        result = []
        for contract in contracts:
            client = self._snapshot_request_client(expected_client, expected_connection_epoch)
            epoch = getattr(client, "_position_connection_epoch", None)
            client_id = self._snapshot_native_client_id(client)
            connected = callable(getattr(client, "isConnected", None)) and client.isConnected()
            # The retained-shortlist owner reads this established prefix.
            # Append native scope without changing its contract-key position.
            scope = (id(client), epoch, client_id)
            key = ("qualified", id(self), contract_key(contract), *scope)
            if cache is not None and key in cache:
                if not self._snapshot_scope_unchanged(client, epoch, client_id, connected=connected):
                    raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_CHANGED")
                result.extend(cache[key])
                continue
            rows = qualify_contracts_resilient(
                client, contract,
                timeout_seconds=self.snapshot_timeout_seconds,
                log_prefix="[EXECUTION][QUALIFY]",
            )
            checkpoint()
            if not self._snapshot_scope_unchanged(client, epoch, client_id, connected=connected):
                raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_CHANGED")
            if cache is not None and rows:
                cache[key] = rows
                for row in rows:
                    cache[("qualified", id(self), contract_key(row), *scope)] = rows
            result.extend(rows)
        return result

    def snapshot_stock(self, contract_or_symbol, *, refresh: bool = False,
                       expected_client=None, expected_connection_epoch=None, single_attempt=False,
                       require_complete=False) -> MarketDataSnapshot:
        if type(single_attempt) is not bool or type(require_complete) is not bool:
            raise ValueError("Snapshot completion and attempt options must be boolean")
        if require_complete and not single_attempt:
            raise ValueError("Required snapshot completion requires a bound single attempt")
        if single_attempt and (expected_client is None or expected_connection_epoch is None
                               or self.market_data_type != "LIVE"):
            raise RuntimeError("SINGLE_ATTEMPT_REQUIRES_BOUND_LIVE_SOURCE")
        refresh = refresh or single_attempt
        checkpoint()
        strict = expected_client is not None or expected_connection_epoch is not None
        if strict:
            client = self._snapshot_request_client(expected_client, expected_connection_epoch)
            expected_connection_epoch = getattr(client, "_position_connection_epoch", None)
        else:
            # Do not connect merely to inspect a cache key. First acquisition
            # resolves normally; subsequent calls key its actual native scope.
            client = getattr(self, "ib", None)
        epoch = getattr(client, "_position_connection_epoch", None)
        client_id = self._snapshot_native_client_id(client)
        connected = callable(getattr(client, "isConnected", None)) and client.isConnected()
        cache = cycle_cache()
        def cache_key():
            current = getattr(self, "ib", None)
            return ("snapshot", id(self), id(current), getattr(current, "_position_connection_epoch", None),
                    self._snapshot_native_client_id(current), contract_key(contract_or_symbol), self.market_data_type)
        key = cache_key()
        if cache is not None and key in cache and not refresh:
            snapshot, debug = cache[key]
            cached_client_id = getattr(snapshot, "client_id", None)
            cached_epoch = getattr(snapshot, "connection_epoch", None)
            if strict and (self._snapshot_scope_integer(cached_client_id) is None
                           or self._snapshot_scope_integer(cached_epoch) is None
                           or cached_client_id != client_id or cached_epoch != expected_connection_epoch):
                raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_UNAVAILABLE")
            self.last_snapshot_debug = debug
            # Reuse data, never the age decision from the earlier acquisition.
            # Keep the original broker timestamp, authority and request evidence.
            assessed_at = datetime.now(timezone.utc)
            reason = quote_time_rejection(snapshot.timestamp_utc, getattr(snapshot, "timestamp_source", "UNKNOWN"), now=assessed_at)
            record_time_assessment(client, getattr(snapshot, 'request_id', None), timestamp=snapshot.timestamp_utc,
                source=getattr(snapshot, 'timestamp_source', 'UNKNOWN'), assessed_at=assessed_at, reason=reason,
                assessor='MarketDataClient.snapshot_stock.cache', timestamp_input=debug.get('timestamp_input'),
                completed_at=getattr(snapshot, 'request_completed_at_utc', None),
                attempts=getattr(snapshot, 'snapshot_attempts', ()), scope={key: getattr(snapshot, key, None)
                    for key in ('client_id', 'connection_epoch', 'con_id')})
            if reason and reason not in snapshot.data_quality_flags:
                snapshot.data_quality_flags.append(reason)
            if strict:
                self._snapshot_request_client(client, expected_connection_epoch)
            return snapshot
        options = {"single_attempt": True} if single_attempt else {}
        if require_complete:
            options["require_complete"] = True
        snapshot = (self._snapshot_stock_uncached(contract_or_symbol, expected_client=client,
                    expected_connection_epoch=expected_connection_epoch, **options) if strict else
                    self._snapshot_stock_uncached(contract_or_symbol))
        checkpoint()
        if strict:
            self._snapshot_request_client(client, expected_connection_epoch)
        elif client is not None and not self._snapshot_scope_unchanged(client, epoch, client_id, connected=connected):
            if "MD_SOURCE_SCOPE_CHANGED" not in snapshot.data_quality_flags:
                snapshot.data_quality_flags.append("MD_SOURCE_SCOPE_CHANGED")
        assessed_at = datetime.now(timezone.utc)
        reason = quote_time_rejection(snapshot.timestamp_utc, getattr(snapshot, "timestamp_source", "UNKNOWN"), now=assessed_at)
        timestamp_input = (next((attempt.get("timestamp_input") for attempt in snapshot.snapshot_attempts
                                 if attempt.get("request_id") == snapshot.request_id), None)
                           if require_complete else self.last_snapshot_debug.get("timestamp_input"))
        record_time_assessment(client, getattr(snapshot, 'request_id', None), timestamp=snapshot.timestamp_utc,
            source=getattr(snapshot, 'timestamp_source', 'UNKNOWN'), assessed_at=assessed_at, reason=reason,
            assessor='MarketDataClient.snapshot_stock.return', timestamp_input=timestamp_input,
            completed_at=getattr(snapshot, 'request_completed_at_utc', None),
            attempts=getattr(snapshot, 'snapshot_attempts', ()), scope={key: getattr(snapshot, key, None)
                for key in ('client_id', 'connection_epoch', 'con_id')})
        if reason and reason not in snapshot.data_quality_flags:
            snapshot.data_quality_flags.append(reason)
        if not require_complete and cache is not None and cache_key() == key and not any(flag in snapshot.data_quality_flags for flag in (
                "MD_TIMEOUT", "CONTRACT_QUALIFY_FAILED", "MD_EMPTY", "MD_SOURCE_SCOPE_CHANGED")):
            # Never relabel a request with a post-acquisition native scope.
            # Initially unbound acquisitions have no prior client witness and
            # become cacheable only on a subsequent already-bound request.
            cache[key] = (snapshot, self.last_snapshot_debug)
        return snapshot

    def _snapshot_stock_uncached(self, contract_or_symbol, *, expected_client=None,
                                 expected_connection_epoch=None, single_attempt=False,
                                 require_complete=False) -> MarketDataSnapshot:
        if type(single_attempt) is not bool:
            raise ValueError("single_attempt must be boolean")
        if single_attempt and (expected_client is None or expected_connection_epoch is None or self.market_data_type != "LIVE"):
            raise RuntimeError("SINGLE_ATTEMPT_REQUIRES_BOUND_LIVE_SOURCE")
        ib = self._snapshot_request_client(expected_client, expected_connection_epoch)
        epoch = getattr(ib, "_position_connection_epoch", None)
        client_id = self._snapshot_native_client_id(ib)
        connected = callable(getattr(ib, "isConnected", None)) and ib.isConnected()
        strict = expected_client is not None or expected_connection_epoch is not None
        base_flags = _market_data_type_flags("UNKNOWN")
        symbol = getattr(contract_or_symbol, "symbol", None) or str(contract_or_symbol or "").upper()
        debug = {
            "requested_symbol": symbol,
            "requested_market_data_type": self.market_data_type,
            "returned_market_data_type": "UNKNOWN",
            "market_data_type_confirmed": False,
            "attempts": [],
            "requested_contract": {
                name: getattr(contract_or_symbol, name, None)
                for name in ("symbol", "conId", "exchange", "primaryExchange", "tradingClass", "localSymbol")
            } if not isinstance(contract_or_symbol, str) else None,
        }
        self.last_snapshot_debug = debug
        try:
            contract = (self._canonicalize_history_contract(contract_or_symbol, expected_client=ib,
                        expected_connection_epoch=epoch) if strict else
                        self._canonicalize_history_contract(contract_or_symbol))
        except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
            raise
        except Exception as exc:
            debug.update(
                {"qualification_error": str(exc), "timeout_occurred": False, "waited_seconds": 0.0}
            )
            return self._empty_snapshot(symbol, base_flags + ["CONTRACT_QUALIFY_FAILED"], error=str(exc))
        if contract is None:
            debug.update(
                {"qualification_error": "contract_none", "timeout_occurred": False, "waited_seconds": 0.0}
            )
            return self._empty_snapshot(symbol, base_flags + ["CONTRACT_QUALIFY_FAILED"])
        debug["contract"] = {
            name: getattr(contract, name, None)
            for name in ("symbol", "conId", "exchange", "primaryExchange", "tradingClass", "localSymbol")
        }
        if not self._snapshot_scope_unchanged(ib, epoch, client_id, connected=connected):
            if strict:
                raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_CHANGED")
            return self._empty_snapshot(symbol, base_flags + ["MD_SOURCE_SCOPE_CHANGED"])
        con_id = self._snapshot_scope_integer(getattr(contract, "conId", None), minimum=1)
        attempts = [(self.market_data_type, "primary")]
        if not single_attempt:
            attempts.append((self.market_data_type, "snapshot_retry"))
        if not single_attempt and (self.market_data_type or "").upper() not in {"DELAYED", "DELAYED_FROZEN"}:
            attempts.append(("DELAYED", "delayed_fallback"))
        best_fields = None
        best_debug = None
        best_score = (-1, -1, -1, -1)
        final_flags = list(base_flags)
        snapshot_timestamp = None
        received_at = None
        required_fields = ("bid", "ask", "last", "close", "volume")
        wait_seconds = (_COMPLETED_SNAPSHOT_TIMEOUT_SECONDS if require_complete
                        else self.snapshot_timeout_seconds)
        for attempt_index, (requested_type, attempt_label) in enumerate(attempts, start=1):
            checkpoint()
            if not self._snapshot_scope_unchanged(ib, epoch, client_id, connected=connected):
                break
            req_market_data_type = getattr(ib, "reqMarketDataType", None)
            if callable(req_market_data_type):
                req_market_data_type(_market_data_type_code(requested_type))
            tracked = _track_insync_snapshot_callbacks(ib)
            request_started_at = datetime.now(timezone.utc)
            checkpoint()
            # Type selection calls the SDK and may invalidate this scope.
            # Refuse a new quote after that boundary loses its client witness.
            if not self._snapshot_scope_unchanged(ib, epoch, client_id, connected=connected):
                if strict:
                    raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_CHANGED")
                break
            dispatch_started_at = time.monotonic() if require_complete else None
            freeze = {"freeze_on_snapshot_end": True} if require_complete else {}
            ticker = ib.reqMktData(contract, genericTickList="", snapshot=True, regulatorySnapshot=False, **freeze)
            started_at = dispatch_started_at if require_complete else time.monotonic()
            snapshot_complete = False
            completion_reason = "timeout"
            attempt_finished = False
            try:
                _prepare_snapshot_ticker(ib, ticker, requested_type, tracked, request_started_at)
                while True:
                    checkpoint()
                    if require_complete and time.monotonic() - started_at >= wait_seconds:
                        break
                    if self._ticker_snapshot_complete(ticker):
                        snapshot_complete = True
                        completion_reason = "snapshot_end"
                        break
                    if (not require_complete and self._ticker_has_required_snapshot(ticker)
                            and _returned_market_data_type(ticker) != "UNKNOWN"):
                        completion_reason = "required_fields"
                        break
                    remaining = wait_seconds - (time.monotonic() - started_at)
                    if remaining <= 0:
                        break
                    ib.waitOnUpdate(timeout=bounded_timeout(min(0.2, remaining)))
                # Native callbacks run on the reader thread under this lock.
                # ib_insync callbacks share this event loop: copy without yielding.
                with getattr(ib, "_lock", None) or nullcontext():
                    observed = _copy_snapshot_ticker(ticker)
                    completed_at = datetime.now(timezone.utc)
                raw_fields = self._snapshot_debug_fields(observed)
                returned_type = _returned_market_data_type(observed)
                flags = _market_data_type_flags(returned_type)
                if require_complete and getattr(observed, "strictSnapshotNonLive", False):
                    flags.append("MD_NONLIVE_CALLBACK")
                timestamp = _resolve_snapshot_timestamp(observed)
                receipt = getattr(observed, "receivedAt", None) or getattr(observed, "time", None)
                if not isinstance(receipt, datetime):
                    receipt = None
                missing_fields = [name for name in required_fields if raw_fields.get(name) is None]
                attempt_debug = {
                    "attempt": attempt_index,
                    "label": attempt_label,
                    "market_data_type": returned_type,
                    "requested_market_data_type": requested_type,
                    "returned_market_data_type": returned_type,
                    "market_data_type_confirmed": returned_type != "UNKNOWN",
                    "waited_seconds": round(time.monotonic() - started_at, 3),
                    "timeout_occurred": completion_reason == "timeout",
                    "snapshot_complete": snapshot_complete,
                    "request_id": getattr(observed, "reqId", None),
                    "market_data_type_received_at_utc": (
                        observed.marketDataTypeReceivedAt.isoformat()
                        if getattr(observed, "marketDataTypeReceivedAt", None) else None
                    ),
                    "completion_reason": completion_reason,
                    "raw_fields": raw_fields,
                    "timestamp_input": dict(getattr(observed, "timestampInput", {}) or {}),
                    "missing_fields": missing_fields,
                    **_snapshot_authority_metadata(observed, raw_fields, completed_at=completed_at, completion_reason=completion_reason),
                }
                volume_evidence = getattr(ib, "snapshot_volume_evidence", None)
                if callable(volume_evidence):
                    attempt_debug["volume_evidence"] = volume_evidence(observed)
                debug["attempts"].append(attempt_debug)
                attempt_finished = True
                if completion_reason == "timeout":
                    flags.append("MD_TIMEOUT")
                if not snapshot_complete:
                    flags.append("MD_SNAPSHOT_INCOMPLETE")
                score = (len(required_fields) - len(missing_fields), int(returned_type != "UNKNOWN"), int(snapshot_complete), sum(v is not None for v in raw_fields.values()))
                if score > best_score:
                    best_score = score
                    best_fields = dict(raw_fields)
                    best_debug = dict(attempt_debug)
                    final_flags = flags
                    snapshot_timestamp = timestamp
                    received_at = receipt
            finally:
                record_completion = getattr(ib, "record_quote_completion", None)
                if callable(record_completion):
                    # An exception/stop must not be mislabeled a measured timeout.
                    reason = completion_reason if attempt_finished else "interrupted"
                    record_completion(getattr(ticker, "reqId", None), reason)
                # Copy all result fields first; cancel may remove or mutate ticker state.
                if tracked is not None:
                    req_id = getattr(ticker, "reqId", None)
                    tracked.pop(req_id, None)
                    if ib.wrapper.reqId2Ticker.get(req_id) is ticker:
                        # ib_insync leaves this mapping after endTicker. Removing
                        # our request prevents late ticks mutating a reused Ticker.
                        ib.wrapper.reqId2Ticker.pop(req_id, None)
                if tracked is not None and self._ticker_snapshot_complete(ticker):
                    ib.wrapper.endTicker(ticker, "mktData")
                else:
                    ib.cancelMktData(ticker.reqId if require_complete else contract)
            if not missing_fields and returned_type != "UNKNOWN":
                break
            print(
                f"[SNAPSHOT][RETRY] symbol={symbol} attempt={attempt_index}/{len(attempts)} "
                f"label={attempt_label} missing={missing_fields} requested_type={requested_type} returned_type={returned_type}"
            )
        if best_fields is None or best_debug is None:
            return self._empty_snapshot(symbol, base_flags + ["MD_EMPTY", "MD_SOURCE_SCOPE_CHANGED"])
        if not self._snapshot_scope_unchanged(ib, epoch, client_id, connected=connected):
            if strict:
                raise RuntimeError("SNAPSHOT_CLIENT_SCOPE_CHANGED")
            final_flags.append("MD_SOURCE_SCOPE_CHANGED")
        debug.update(best_debug)
        assessed_at = datetime.now(timezone.utc)
        reason = quote_time_rejection(snapshot_timestamp, "LAST_TRADE" if snapshot_timestamp is not None else "UNKNOWN", now=assessed_at)
        for attempt in debug['attempts']:
            if attempt.get('request_id') == best_debug['request_id']:
                attempt['timestamp_assessment'] = {
                    'assessor': 'MarketDataClient._snapshot_stock_uncached',
                    'request_id': best_debug['request_id'], 'client_id': client_id,
                    'connection_epoch': epoch, 'con_id': con_id,
                    'assessed_at_utc': assessed_at.isoformat(), 'reason': reason,
                    'timestamp_utc': snapshot_timestamp.isoformat() if snapshot_timestamp else None,
                    'request_completed_at_utc': best_debug.get('request_completed_at_utc')}
        record_time_assessment(ib, best_debug['request_id'], timestamp=snapshot_timestamp,
            source="LAST_TRADE" if snapshot_timestamp is not None else "UNKNOWN", assessed_at=assessed_at,
            reason=reason, assessor="MarketDataClient._snapshot_stock_uncached",
            timestamp_input=best_debug.get('timestamp_input'), completed_at=best_debug.get('request_completed_at_utc'),
            attempts=debug['attempts'], scope={'client_id': client_id, 'connection_epoch': epoch, 'con_id': con_id})
        if reason:
            final_flags.append(reason)
        if any(event["code"] == 10197 for attempt in debug["attempts"] for event in attempt["broker_errors"]):
            final_flags.append("MD_CONFLICT_10197")
        if all(best_fields[name] is None for name in ("bid", "ask", "last")):
            final_flags.append("MD_EMPTY")
        for name in required_fields:
            if best_fields[name] is None:
                final_flags.append(f"MD_MISSING_{name.upper()}")
        bid, ask = best_fields["bid"], best_fields["ask"]
        timestamp_source = "LAST_TRADE" if snapshot_timestamp is not None else "UNKNOWN"
        debug.update({
            "timestamp_source": timestamp_source,
            "timestamp_utc": snapshot_timestamp.isoformat() if snapshot_timestamp else None,
            "received_at_utc": received_at.isoformat() if received_at else None,
        })
        return MarketDataSnapshot(
            symbol=symbol,
            bid=bid,
            ask=ask,
            last=best_fields["last"],
            bid_size=best_fields["bid_size"],
            ask_size=best_fields["ask_size"],
            last_size=best_fields["last_size"],
            volume=best_fields["volume"],
            volume_evidence=best_debug.get("volume_evidence"),
            vwap=best_fields["vwap"],
            open=best_fields["open"],
            high=best_fields["high"],
            low=best_fields["low"],
            close=best_fields["close"],
            change_percent=best_fields["change_percent"],
            spread=(ask - bid) if bid is not None and ask is not None else None,
            timestamp_utc=snapshot_timestamp.isoformat() if snapshot_timestamp else None,
            data_quality_flags=list(dict.fromkeys(final_flags)),
            requested_market_data_type=best_debug["requested_market_data_type"],
            returned_market_data_type=best_debug["returned_market_data_type"],
            market_data_type_confirmed=best_debug["market_data_type_confirmed"],
            timestamp_source=timestamp_source,
            received_at_utc=received_at.isoformat() if received_at else None,
            market_data_type_received_at_utc=best_debug["market_data_type_received_at_utc"],
            request_id=best_debug["request_id"],
            snapshot_complete=best_debug["snapshot_complete"],
            **{key: best_debug[key] for key in (
                "market_data_type_confirmation_source", "request_started_at_utc",
                "request_completed_at_utc", "snapshot_completed_at_utc", "completion_reason",
                "field_availability", "field_received_at_utc", "missing_fields_observed_at_utc",
                "broker_errors",
            )},
            snapshot_attempts=list(debug["attempts"]),
            con_id=con_id,
            client_id=client_id,
            connection_epoch=self._snapshot_scope_integer(epoch),
        )

    @staticmethod
    def _ticker_has_data(ticker) -> bool:
        for attr in ("bid", "ask", "last", "close", "volume"):
            value = _clean(getattr(ticker, attr, None))
            if value is not None:
                return True
        return False

    @staticmethod
    def _ticker_has_required_snapshot(ticker) -> bool:
        fields = MarketDataClient._snapshot_debug_fields(ticker)
        return all(fields[name] is not None for name in ("bid", "ask", "last", "close", "volume"))

    @staticmethod
    def _ticker_snapshot_complete(ticker) -> bool:
        return bool(getattr(ticker, "snapshotEnd", False))

    @staticmethod
    def _snapshot_debug_fields(ticker) -> dict[str, Optional[float]]:
        fields = {
            name: _clean(getattr(ticker, name, None))
            for name in ("bid", "ask", "last", "close", "volume", "open", "high", "low", "vwap")
        }
        for name in ("bid", "ask", "last", "close", "open", "high", "low", "vwap"):
            if fields[name] is not None and fields[name] <= 0:
                fields[name] = None
        if fields["volume"] is not None and fields["volume"] < 0:
            fields["volume"] = None
        fields.update({
            name: _clean(getattr(ticker, attr, None))
            for name, attr in (("bid_size", "bidSize"), ("ask_size", "askSize"), ("last_size", "lastSize"), ("change_percent", "changePercent"))
        })
        for name in ("bid_size", "ask_size", "last_size"):
            if fields[name] is not None and fields[name] < 0:
                fields[name] = None
        return fields

    def _canonicalize_history_contract(self, contract_or_symbol, *, expected_client=None,
                                       expected_connection_epoch=None):
        contract = contract_or_symbol
        if isinstance(contract_or_symbol, str):
            try:
                contract = (self.qualify_contract(contract_or_symbol)
                    if expected_client is None and expected_connection_epoch is None else
                    self.qualify_contract(contract_or_symbol, expected_client=expected_client,
                                          expected_connection_epoch=expected_connection_epoch))
            except Exception:
                return None
            return contract
        if contract_or_symbol is None:
            return None
        con_id = getattr(contract_or_symbol, "conId", None)
        primary_exchange = getattr(contract_or_symbol, "primaryExchange", None)
        if con_id not in {None, 0} and primary_exchange not in {None, ""}:
            return contract_or_symbol
        qualified = (self.qualifyContracts(contract_or_symbol)
            if expected_client is None and expected_connection_epoch is None else
            self.qualifyContracts(contract_or_symbol, expected_client=expected_client,
                                  expected_connection_epoch=expected_connection_epoch))
        if not qualified:
            return None
        return qualified[0]

    @history_enrichment
    def _request_daily_history_with_fallback(self, contract, *, lookback_days: int, use_rth: bool = True, end_datetime: str = ""):
        return historical_result(self._daily_history_uncached(contract,
            lookback_days=lookback_days, use_rth=use_rth, end_datetime=end_datetime))

    def history_ownership_guard(self, identity):
        """Ephemeral, identity-scoped native request witness; never sends/caches data."""
        cache = history_attempt_cache()
        client = self.ib
        conflict = getattr(client, "_request_id_conflicted", None)
        if cache is None or not callable(conflict):
            return None
        con_id = getattr(identity, "con_id", None) or getattr(identity, "conId", None)
        symbol = str(getattr(identity, "symbol", "")).upper()
        with cache.lock:
            ids = tuple(value.request_id for key, value in cache.items()
                if key[0] == id(self) and key[1] == id(client)
                and ((con_id and key[3][0] == con_id) or
                     (not con_id and str(key[3][1]).upper() == symbol))
                and value.request_id is not None)
        if not ids:
            return None
        epoch = getattr(client, "_position_connection_epoch", None)
        def unavailable_reason():
            if (self.ib is not client or not client.isConnected()
                    or epoch != getattr(client, "_position_connection_epoch", None)
                    or client._stop_event.is_set()):
                return "DISCONNECTED"
            return "REQUEST_ID_CONFLICT" if any(conflict(req_id) for req_id in ids) else None
        def valid():
            return unavailable_reason() is None
        valid.unavailable_reason = unavailable_reason
        return valid

    def _history_request(self, contract, *, expected_client=None, expected_connection_epoch=None, **params):
        checkpoint()
        with historical_enrichment_attempt() as cache:
            try:
                client = (self._snapshot_request_client(expected_client, expected_connection_epoch)
                    if expected_client is not None or expected_connection_epoch is not None else self._resolve_ib_client())
            except Exception:
                return HistoricalDataResult("DISCONNECTED")
            if callable(getattr(client, "isConnected", None)) and not client.isConnected():
                return HistoricalDataResult("DISCONNECTED")
            wire_end = params["endDateTime"]
            if callable(getattr(client, "reqHistoricalDataAsync", None)):
                from ib_insync import util
                wire_end = util.formatIBDatetime(wire_end)
            expected_spec = historical_request_spec(end_date_time=wire_end,
                duration_str=params["durationStr"], bar_size_setting=params["barSizeSetting"],
                what_to_show=params["whatToShow"], use_rth=int(bool(params["useRTH"])),
                format_date=int(params["formatDate"]), keep_up_to_date=False, chart_options=[])
            key = (id(self), id(client), getattr(client, "_position_connection_epoch", None),
                   contract_key(contract), tuple(sorted(params.items())), False, ())
            with cache.lock:
                if cache.closed:
                    return HistoricalDataResult("ATTEMPT_CLOSED")
                if key in cache:
                    value = historical_binding_result(cache[key], contract, expected_spec)
                    conflict = getattr(client, "_request_id_conflicted", None)
                    if value.request_id is not None and callable(conflict) and conflict(value.request_id):
                        value = replace(value, status="REQUEST_ID_CONFLICT")
                        cache[key] = value
                    result = replace(value, reused=True)
                    print(f"[IBKR][HIST_REUSE] outcome={result.status} req_id={result.request_id}")
                    return result
                if len(cache) >= HISTORY_ATTEMPT_MAX_REQUESTS:
                    return HistoricalDataResult("ATTEMPT_CAPACITY")
                # Reserve before dispatch: reentrant/concurrent consumers cannot
                # create another send or renew the owner's deadline.
                cache[key] = HistoricalDataResult("IN_PROGRESS")
            try:
                if expected_client is not None or expected_connection_epoch is not None:
                    self._snapshot_request_client(expected_client, expected_connection_epoch)
                if callable(getattr(client, "reqHistoricalDataAsync", None)):
                    result = self._run_async(cooperative_await(self._cancellable_insync_history(client, contract, **params)))
                else:
                    result = client.reqHistoricalData(contract, **params)
                result = historical_binding_result(historical_result(result), contract, expected_spec)
            except (AcquisitionCancelled, AcquisitionDeadlineExceeded) as exc:
                with cache.lock:
                    if not cache.closed:
                        cache[key] = HistoricalDataResult("CANCELLED" if isinstance(exc, AcquisitionCancelled) else "TIMEOUT")
                raise
            except Exception:
                result = HistoricalDataResult("ERROR")
            checkpoint()
            if expected_client is not None or expected_connection_epoch is not None:
                try:
                    self._snapshot_request_client(expected_client, expected_connection_epoch)
                except Exception:
                    # Retain original wire/request/raw completion facts while
                    # refusing their use after original source ownership changed.
                    result = replace(result, status="SOURCE_SCOPE_CHANGED")
            with cache.lock:
                if cache.closed:
                    return HistoricalDataResult("ATTEMPT_CLOSED")
                cache[key] = result
            return result

    def _daily_history_uncached(self, contract, *, lookback_days: int, use_rth: bool = True, end_datetime: str = ""):
        result = self._history_request(contract, endDateTime=end_datetime,
            durationStr=f"{max(lookback_days, 3)} D", barSizeSetting="1 day",
            whatToShow="TRADES", useRTH=use_rth, formatDate=1)
        # Deliberate retry-policy change: unavailable is not confirmed absence.
        # Only an end-confirmed empty primary may request the existing fallback.
        if result.status == "COMPLETE_EMPTY" and result.completed and use_rth:
            explicit_end = end_datetime or f"{datetime.now().strftime('%Y%m%d')} 09:29:59 US/Eastern"
            result = self._history_request(contract, endDateTime=explicit_end,
                durationStr=f"{max(lookback_days, 3)} D", barSizeSetting="1 day",
                whatToShow="TRADES", useRTH=False, formatDate=1)
            result = replace(result, fallback_attempted=True)
        print(f"[IBKR][HIST_ATTEMPT_RESULT] symbol={getattr(contract, 'symbol', None)} "
              f"outcome={result.status} end_received={result.end_received} bars={len(result)}")
        return result

    @contextmanager
    def _insync_history_completion(self, wrapper, req_id, state):
        # ib_insync resolves request futures for BOTH end and error. Observe the
        # actual per-request callbacks; a resolved list/future is not an end witness.
        # All registration/restoration runs on its owning event loop without await.
        tracker = getattr(wrapper, "_ross_history_completion", None)
        if tracker is None:
            original_end = getattr(wrapper, "historicalDataEnd", None)
            original_error = getattr(wrapper, "error", None)
            if not callable(original_end) or not callable(original_error):
                yield False
                return
            tracker = {"owners": {}, "end": original_end, "error": original_error,
                       "end_instance": "historicalDataEnd" in vars(wrapper),
                       "error_instance": "error" in vars(wrapper)}
            def ended(request_id, *args):
                owner = tracker["owners"].get(request_id)
                if owner is not None and owner["status"] == "PENDING" and time.monotonic() <= owner["deadline"]:
                    owner.update(status="COMPLETE", end_received=True,
                        completed_at_utc=datetime.now(timezone.utc).isoformat(),
                        callback_start=args[0] if args else None,
                        callback_end=args[1] if len(args) > 1 else None)
                return original_end(request_id, *args)
            def errored(request_id, error_code, *args, **kwargs):
                owner = tracker["owners"].get(request_id)
                if owner is not None and owner["status"] == "PENDING":
                    owner.update(status="ERROR", error_code=error_code)
                return original_error(request_id, error_code, *args, **kwargs)
            tracker.update(end_hook=ended, error_hook=errored)
            wrapper._ross_history_completion = tracker
            wrapper.historicalDataEnd = ended
            wrapper.error = errored
        if req_id in tracker["owners"] or len(tracker["owners"]) >= 128:
            yield False
            return
        tracker["owners"][req_id] = state
        try:
            yield True
        finally:
            if tracker["owners"].get(req_id) is state:
                tracker["owners"].pop(req_id, None)
            if not tracker["owners"]:
                if wrapper.historicalDataEnd is tracker["end_hook"]:
                    if tracker["end_instance"]:
                        wrapper.historicalDataEnd = tracker["end"]
                    else:
                        del wrapper.historicalDataEnd
                if wrapper.error is tracker["error_hook"]:
                    if tracker["error_instance"]:
                        wrapper.error = tracker["error"]
                    else:
                        del wrapper.error
                del wrapper._ross_history_completion

    async def _cancellable_insync_history(self, ib, contract, **params):
        """Own one ib_insync history request so cancellation also stops its wire work.

        Preserve the synchronous IB history defaults (including its 60s timeout).
        reqHistoricalDataAsync does not cancel wire work on CancelledError.
        """
        from ib_insync import BarDataList, util
        from src.core.acquisition import AcquisitionCancelled
        req_id = ib.client.getReqId()
        bars = BarDataList()
        bars.reqId, bars.contract = req_id, contract
        for key, value in {**params, "keepUpToDate": False, "chartOptions": []}.items():
            setattr(bars, key, value)
        state = {"status": "PENDING", "end_received": False, "error_code": None,
                 "deadline": time.monotonic() + 60}
        future = None
        sent = False
        spec = identity = None
        epoch = getattr(ib.client, "_startTime", None)
        if req_id in getattr(ib.wrapper, "_futures", {}):
            return HistoricalDataResult("REQUEST_ID_CONFLICT", request_id=req_id)
        with self._insync_history_completion(ib.wrapper, req_id, state) as observed:
            if not observed:
                return HistoricalDataResult("UNVERIFIED", request_id=req_id)
            try:
                future = ib.wrapper.startReq(req_id, contract, container=bars)
                checkpoint()
                from src.market_data.candidate_identity import CandidateIdentity
                wire_end = util.formatIBDatetime(params["endDateTime"])
                spec = historical_request_spec(end_date_time=wire_end,
                    duration_str=params["durationStr"], bar_size_setting=params["barSizeSetting"],
                    what_to_show=params["whatToShow"], use_rth=int(bool(params["useRTH"])),
                    format_date=int(params["formatDate"]), keep_up_to_date=False, chart_options=[])
                identity = CandidateIdentity.from_contract(contract)
                state["request_dispatched_at_utc"] = datetime.now(timezone.utc).isoformat()
                sent = True
                ib.client.reqHistoricalData(
                    req_id, contract, wire_end,
                    params["durationStr"], params["barSizeSetting"], params["whatToShow"],
                    params["useRTH"], params["formatDate"], False, [])
                await asyncio.wait_for(future, 60)
                if state["status"] == "COMPLETE":
                    state["status"] = "COMPLETE_BARS" if bars else "COMPLETE_EMPTY"
                elif state["status"] == "PENDING":
                    state["status"] = "UNVERIFIED"
            except asyncio.TimeoutError:
                state["status"] = "TIMEOUT"
            except (asyncio.CancelledError, AcquisitionCancelled):
                state["status"] = "CANCELLED"
                raise
            except AcquisitionDeadlineExceeded:
                state["status"] = "TIMEOUT"
                raise
            except Exception as exc:
                connected = getattr(ib, "isConnected", lambda: True)()
                state["status"] = "DISCONNECTED" if isinstance(exc, ConnectionError) or not connected else "ERROR"
            finally:
                # Retire the result container before SDK cancellation can deliver
                # a synchronous/late callback. Preserve the original stop/error.
                futures = getattr(ib.wrapper, "_futures", {})
                current = futures.get(req_id)
                foreign = current is not None and current is not future
                if future is not None and current is future:
                    if not future.done():
                        future.cancel()
                    ib.wrapper._endReq(req_id)
                # SDK error completion may already remove the future while
                # leaving our bars. Never remove a newer/foreign container.
                results = getattr(ib.wrapper, "_results", {})
                if results.get(req_id) is bars:
                    results.pop(req_id, None)
                contracts = getattr(ib.wrapper, "_reqId2Contract", {})
                if not foreign and contracts.get(req_id) is contract:
                    contracts.pop(req_id, None)
                if futures.get(req_id) is future:
                    futures.pop(req_id, None)
                same_epoch = epoch == getattr(ib.client, "_startTime", None)
                cancellation = "NOT_ATTEMPTED"
                if sent and not state["end_received"] and state["status"] != "DISCONNECTED" and not foreign and same_epoch:
                    try:
                        ib.client.cancelHistoricalData(req_id)
                        cancellation = "SDK_CANCEL_RETURNED_NOT_BROKER_ACK"
                    except Exception as exc:
                        cancellation = "SDK_CANCEL_ERROR_" + type(exc).__name__
                        print(f"[IBKR][HIST_CANCEL_ERROR] req_id={req_id} error_type={type(exc).__name__}")
                record_premarket_history("ib_insync", req_id, spec if sent else None, state,
                                         owned=sent and not foreign and same_epoch, cancellation=cancellation)
        return HistoricalDataResult(state["status"], tuple(bars), state["end_received"],
            req_id, state["error_code"], len(bars) if not state["end_received"] else 0,
            contract_identity=identity if sent else None, dispatched_contract_identity=identity if sent else None,
            request_spec=spec if sent else None,
            request_dispatched_at_utc=state.get("request_dispatched_at_utc"),
            completed_at_utc=state.get("completed_at_utc"),
            callback_start=state.get("callback_start"), callback_end=state.get("callback_end"),
            raw_bar_timestamps=tuple(getattr(bar, "date", None) for bar in bars),
            source_bar_count=len(bars), raw_source_bars=historical_bar_facts(bars))

    def prev_close_from_history(self, symbol: str, use_rth: bool = True) -> Optional[float]:
        try:
            contract = self.qualify_contract(symbol)
        except Exception:
            return None
        if contract is None:
            return None
        bars = self._request_daily_history_with_fallback(contract, lookback_days=3, use_rth=use_rth)
        if not bars:
            return None
        latest = bars[-1]
        return _clean(getattr(latest, "close", None))

    def daily_bars_from_history(self, contract_or_symbol, *, lookback_days: int = 25, use_rth: bool = True, end_datetime: str = ""):
        contract = self._canonicalize_history_contract(contract_or_symbol)
        if contract is None:
            return HistoricalDataResult("UNVERIFIED")
        return self._request_daily_history_with_fallback(
            contract,
            lookback_days=lookback_days,
            use_rth=use_rth,
            end_datetime=end_datetime,
        )

    def intraday_bars_from_history(
        self,
        contract_or_symbol,
        *,
        timeframe: str = "1m",
        lookback_bars: int = 10,
        use_rth: bool = False,
        end_datetime: str = "",
    ):
        request = resolve_intraday_timeframe_request(
            timeframe=timeframe,
            requested_bars=lookback_bars,
        )
        contract = self._canonicalize_history_contract(contract_or_symbol)
        if contract is None:
            return HistoricalDataResult("UNVERIFIED")
        bars = self._history_request(contract, endDateTime=end_datetime,
            durationStr=f"{request.duration_seconds} S", barSizeSetting=request.bar_size_setting,
            whatToShow="TRADES", useRTH=use_rth, formatDate=1)
        return replace(bars, bars=tuple(bars.bars[-request.requested_bars:]))

    def average_daily_volume_from_history(
        self,
        contract_or_symbol,
        *,
        window: int = 20,
        use_rth: bool = True,
        lookback_days: int | None = None,
    ) -> tuple[Optional[int], Optional[int]]:
        requested_lookback = max(window, 3) if lookback_days is None else lookback_days
        if type(requested_lookback) is not int or requested_lookback < max(window, 3):
            raise ValueError("lookback_days must cover the requested volume window")
        bars = self.daily_bars_from_history(
            contract_or_symbol,
            lookback_days=requested_lookback,
            use_rth=use_rth,
        )
        average, sample_count = average_daily_bar_volume(bars, window)
        return HistoricalVolumeResult(average, sample_count, bars)

    def _empty_snapshot(
        self,
        symbol: str,
        flags: list[str],
        error: str | None = None,
    ) -> MarketDataSnapshot:
        if error:
            flags.append("MD_ERROR")
        return MarketDataSnapshot(
            symbol=symbol,
            bid=None,
            ask=None,
            last=None,
            bid_size=None,
            ask_size=None,
            last_size=None,
            volume=None,
            vwap=None,
            open=None,
            high=None,
            low=None,
            close=None,
            change_percent=None,
            spread=None,
            timestamp_utc=None,
            data_quality_flags=list(dict.fromkeys(flags + ["MD_TIMESTAMP_UNKNOWN"])),
            requested_market_data_type=self.market_data_type,
        )

    def snapshot_for_symbol(self, symbol: str) -> MarketDataSnapshot:
        return self.snapshot_stock(symbol)
