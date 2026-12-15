"""Feature extraction helpers for statistical intraday momentum."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from collections.abc import Iterator
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from statistics import pstdev
from typing import Iterable, Mapping

from src.domain.quote_freshness import snapshot_end_precedes_price


@dataclass(frozen=True)
class FeatureVector:
    """Lightweight container for deterministic features."""

    return_1m: float
    return_5m: float
    return_15m: float
    volatility: float
    volume_accel: float
    persistence: float
    time_of_day_bucket: str


def _extract_series(bars: Iterable[Mapping[str, float]], key: str) -> list[float]:
    return [float(bar[key]) for bar in bars if key in bar]


def compute_returns(prices: list[float]) -> list[float]:
    if len(prices) < 2:
        return []
    return [(prices[i] / prices[i - 1]) - 1.0 for i in range(1, len(prices))]


def compute_return(prices: list[float]) -> float:
    if len(prices) < 2:
        return 0.0
    return (prices[-1] / prices[0]) - 1.0


def realized_volatility(returns: list[float]) -> float:
    if len(returns) < 2:
        return 0.0
    return pstdev(returns)


def volume_acceleration(bars_1m: list[Mapping[str, float]], window: int = 5) -> float:
    volumes = _extract_series(bars_1m, "volume")
    if len(volumes) < window * 2:
        return 0.0
    recent = sum(volumes[-window:])
    prior = sum(volumes[-window * 2 : -window])
    if prior <= 0:
        return 0.0
    return (recent / prior) - 1.0


def persistence(returns: list[float], window: int = 10) -> float:
    if len(returns) < window:
        return 0.0
    recent = returns[-window:]
    positives = sum(1 for value in recent if value > 0)
    return positives / window


def build_feature_vector(
    bars_1m: list[Mapping[str, float]],
    bars_5m: list[Mapping[str, float]],
    time_of_day_bucket: str,
) -> FeatureVector:
    closes_1m = _extract_series(bars_1m, "close")
    closes_5m = _extract_series(bars_5m, "close")

    return_1m = compute_return(closes_1m[-2:])
    return_5m = compute_return(closes_1m[-6:])
    return_15m = compute_return(closes_1m[-16:])

    returns_1m = compute_returns(closes_1m)
    vol = realized_volatility(returns_1m[-15:])

    volume_accel = volume_acceleration(bars_1m)
    persistence_score = persistence(returns_1m, window=10)

    return FeatureVector(
        return_1m=return_1m,
        return_5m=return_5m,
        return_15m=return_15m,
        volatility=vol,
        volume_accel=volume_accel,
        persistence=persistence_score,
        time_of_day_bucket=time_of_day_bucket,
    )


# NEW project policy: validated completed context only. This is neither a setup
# nor executable admission; ATR and the native Core structural veto stay closed.
class CompletedContextError(ValueError):
    pass


BENCHMARK_COMPANION_INPUT_SCHEMA = "P02_ATR_BENCHMARK_COMPANION_OFFLINE_V1"
BENCHMARK_COMPANION_REPORT_SCHEMA = "P02_ATR_BENCHMARK_COMPANION_REPORT_V1"
BENCHMARK_COMPANION_MAX_SECONDS = 3


def _context_fingerprint(value) -> str:
    def encode(item):
        if isinstance(item, datetime):
            return {"datetime": item.isoformat(), "fold": item.fold}
        raise TypeError("Unsupported context source value")
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=encode,
        allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _context_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise CompletedContextError("TIME_UNKNOWN")
    return value.astimezone(timezone.utc)


def _context_number(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CompletedContextError("NONFINITE_OR_MISSING_NUMBER")
    if value < 0 or (positive and value == 0):
        raise CompletedContextError("INVALID_NUMBER")
    return value


def _context_identity(identity):
    if (type(identity.get("con_id")) is not int or identity["con_id"] <= 0
            or identity.get("sec_type") != "STK" or identity.get("currency") != "USD"
            or not isinstance(identity.get("symbol"), str) or not identity["symbol"]
            or identity["symbol"] != identity["symbol"].strip().upper()):
        raise CompletedContextError("SECURITY_UNKNOWN")
    return tuple(identity[key] for key in ("con_id", "symbol", "sec_type", "currency"))


def validate_quote_acquisition_clock(quote: Mapping, *, assessed_at: datetime) -> None:
    """Check that the market timestamp and receipts agree with the acquisition and decision clocks."""
    quote_asof = _context_utc(quote["asof_utc"])
    if quote_asof > assessed_at:
        raise CompletedContextError("QUOTE_ACQUISITION_CLOCK_CONFLICT")
    field_receipts = quote["field_received_at_utc"]
    if not isinstance(field_receipts, Mapping):
        raise CompletedContextError("QUOTE_ACQUISITION_CLOCK_CONFLICT")
    request_started_at = quote["request_started_at_utc"]
    request_completed_at = quote["request_completed_at_utc"]
    started_at = _context_utc(request_started_at) if request_started_at is not None else None
    completed_at = _context_utc(request_completed_at) if request_completed_at is not None else quote_asof
    callback_receipts = {name: _context_utc(quote[name]) for name in (
        "snapshot_completed_at_utc", "received_at_utc", "market_data_type_received_at_utc",
    ) if quote[name] is not None}
    field_receipts = {name: _context_utc(value) for name, value in field_receipts.items()}
    market_time = _context_utc(quote["market_timestamp_utc"])
    if (not market_time <= completed_at <= quote_asof or (started_at is not None and started_at > completed_at)
            or any((started_at is not None and stamp < started_at) or stamp > completed_at
                   for stamp in (*callback_receipts.values(), *field_receipts.values()))):
        raise CompletedContextError("QUOTE_ACQUISITION_CLOCK_CONFLICT")
    price_receipts = (field_receipts[field] for field in ("bid", "ask", "last") if field in field_receipts)
    if snapshot_end_precedes_price(callback_receipts.get("snapshot_completed_at_utc"), market_time, price_receipts):
        raise CompletedContextError("QUOTE_ACQUISITION_CLOCK_CONFLICT")


def _benchmark_companion_volume(source, identity, window, assessed_at, history_completed):
    """Validate an independent native day-volume callback against its completed quote."""
    from src.ibkr.sdk_profile import SUPPORTED_DIAGNOSTIC_SDKS

    companion, quote = source["volume_companion"], source["quote"]
    primary_exchange = source["identity"]["primary_exchange"]
    witness_fields = {
        "snapshot_request_id", "snapshot_assessed_at_utc", "snapshot_scope", "stream_scope",
        "request_mode", "requested_market_data_type", "returned_market_data_type",
        "market_data_type_confirmed", "request_started_at_utc", "request_completed_at_utc",
        "native_volume", "local_cancel_and_retirement_verified",
    }
    if (type(companion) is not dict or set(companion) != witness_fields
            or companion["request_mode"] != "STREAMING"
            or companion["requested_market_data_type"] != "LIVE"
            or companion["returned_market_data_type"] != "LIVE"
            or companion["market_data_type_confirmed"] is not True
            or companion["local_cancel_and_retirement_verified"] is not True):
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")

    required_price_fields = ("bid", "ask", "last", "close")
    availability = quote["field_availability"]
    field_receipts = quote["field_received_at_utc"]
    absent_fields = quote["missing_fields_observed_at_utc"]
    if (quote["volume"] is not None or quote["volume_evidence"] is not None
            or quote["completion_reason"] != "snapshot_end" or quote["broker_errors"] != []
            or quote["market_data_type_confirmation_source"] != "IBKR_MARKET_DATA_TYPE_CALLBACK"
            or type(quote["data_quality_flags"]) not in (tuple, list)
            or tuple(quote["data_quality_flags"]) != ("MD_MISSING_VOLUME",)
            or any(type(fields) is not dict for fields in (availability, field_receipts, absent_fields))
            or not field_receipts.keys().isdisjoint(absent_fields)
            or availability.get("volume") is not False or "volume" in field_receipts
            or "volume" not in absent_fields
            or any(availability.get(name) is not True or name in absent_fields
                   for name in required_price_fields)):
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")
    _context_number(quote["close"], positive=True)

    scope_fields = {"calendar_fingerprint", "account_scope_sha256", "account_generation", "connection_generation"}
    snapshot_scope, stream_scope = companion["snapshot_scope"], companion["stream_scope"]
    for metadata in (snapshot_scope, stream_scope):
        if (type(metadata) is not dict or set(metadata) != scope_fields
                or metadata["calendar_fingerprint"] != window.fingerprint
                or any(type(metadata[name]) is not int or metadata[name] < 0
                       for name in ("account_generation", "connection_generation"))
                or not isinstance(metadata["account_scope_sha256"], str)
                or re.fullmatch(r"[a-f0-9]{64}", metadata["account_scope_sha256"]) is None):
            raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")
    if snapshot_scope != stream_scope:
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")

    volume_fields = {
        "raw_value", "source", "tick_type", "session_basis", "symbol", "con_id", "security_type",
        "currency", "primary_exchange", "request_id", "client_id", "connection_epoch", "server_version",
        "sdk_distribution", "received_at_utc", "market_timestamp_utc", "market_data_status",
        "mixed_volume_tick_types", "nonlive_type_observed", "broker_error_observed", "unit",
        "unit_source", "shares",
    }
    volume = companion["native_volume"]
    if (type(volume) is not dict or set(volume) != volume_fields
            or volume["source"] != "IBKR_NATIVE_TICK_SIZE"
            or type(volume["tick_type"]) is not int or volume["tick_type"] != 8
            or volume["session_basis"] != "IBKR_CURRENT_TRADING_DAY_CUMULATIVE"
            or volume["market_data_status"] != "LIVE" or volume["sdk_distribution"] not in SUPPORTED_DIAGNOSTIC_SDKS
            or any(volume[name] is not False for name in
                   ("mixed_volume_tick_types", "nonlive_type_observed", "broker_error_observed"))
            or volume["unit"] != "UNKNOWN" or volume["unit_source"] != "UNVERIFIED_NATIVE_VOLUME_SETTING"
            or volume["shares"] is not None):
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")
    if (identity[1] not in ("SPY", "QQQ") or type(volume["con_id"]) is not int
            or (volume["con_id"], volume["symbol"], volume["security_type"], volume["currency"]) != identity
            or type(primary_exchange) is not str or not primary_exchange
            or volume["primary_exchange"] != primary_exchange
            or type(quote["client_id"]) is not int or quote["client_id"] != 71
            or type(volume["client_id"]) is not int or volume["client_id"] != quote["client_id"]
            or type(quote["connection_epoch"]) is not int or quote["connection_epoch"] < 0
            or type(volume["connection_epoch"]) is not int or volume["connection_epoch"] != quote["connection_epoch"]
            or type(volume["server_version"]) is not int or volume["server_version"] <= 0
            or type(companion["snapshot_request_id"]) is not int
            or companion["snapshot_request_id"] != quote["request_id"]
            or type(volume["request_id"]) is not int or volume["request_id"] <= quote["request_id"]
            or volume["request_id"] == source["history"]["request_id"]):
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT")

    try:
        start, end, quote_complete, quote_asof = (_context_utc(quote[name]) for name in (
            "request_started_at_utc", "snapshot_completed_at_utc", "request_completed_at_utc", "asof_utc"))
        first_assessment, stream_start, stream_end = (_context_utc(companion[name]) for name in (
            "snapshot_assessed_at_utc", "request_started_at_utc", "request_completed_at_utc"))
        volume_receipt = _context_utc(volume["received_at_utc"])
        # The native ticker stamps receivedAt on every field callback. The
        # later request retirement must not extend the snapshot callback window.
        last_receipt = _context_utc(quote["received_at_utc"])
        type_receipt = _context_utc(quote["market_data_type_received_at_utc"])
        market_time = volume["market_timestamp_utc"]
        if (not window.current_open <= history_completed <= start <= end <= quote_complete <= quote_asof <= first_assessment
                <= stream_start <= volume_receipt <= stream_end <= assessed_at
                or not start <= type_receipt <= end
                or not start <= last_receipt <= end
                or any(name not in field_receipts for name in (*required_price_fields, "market_timestamp"))
                # Optional ticks (including sizes) also update the ticker's final receipt.
                or any(not start <= _context_utc(stamp) <= last_receipt for stamp in field_receipts.values())
                or _context_utc(absent_fields["volume"]) != quote_complete
                or (stream_end - stream_start).total_seconds() > BENCHMARK_COMPANION_MAX_SECONDS
                or (market_time is not None and _context_utc(market_time) > stream_end)):
            raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED")
    except (KeyError, TypeError, ValueError, OverflowError):
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED") from None

    value = volume["raw_value"]
    # The official SDK's finite UNSET_DECIMAL is not a valid cumulative count.
    if type(value) not in (int, float) or not 0 <= value < 2**127 - 1:
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_VALUE_UNUSABLE")
    return value


def _completed_context_values(source, *, assessed_at, benchmark_companion=False):
    from src.market_data.session_pct_change import covered_opening_window
    from src.domain.quote_freshness import quote_evidence, evidence_rejection, snapshot_completion_consistent
    from src.risk.data_quality_contract import data_quality_blocking_causes
    from src.market_data.reference_resolver import _parse_trading_date
    from src.adapters.data.historical_data_provider import normalize_intraday_bar_timestamp
    from src.config.config_resolver import get_config
    now = _context_utc(assessed_at)
    window = covered_opening_window(now)
    if window is None or window.phase != "RTH_OPEN":
        raise CompletedContextError("COVERED_RTH_OPEN_UNKNOWN")
    if benchmark_companion and set(source) != {"history", "identity", "quote", "reference", "volume_companion"}:
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")
    if not benchmark_companion and "volume_companion" in source:
        raise CompletedContextError("BENCHMARK_VOLUME_COMPANION_UNVERIFIED")
    identity = _context_identity(source["identity"])
    history, quote, reference = (source[key] for key in ("history", "quote", "reference"))
    if (_context_identity(history["contract_identity"]) != identity
            or _context_identity(history["dispatched_contract_identity"]) != identity
            or _context_identity(reference["qualified_identity"]) != identity
            or reference["identity_key"] != f"conid:{identity[0]}"
            or reference["symbol"] != identity[1]
            or type(quote["con_id"]) is not int or quote["con_id"] != identity[0]
            or quote["symbol"] != identity[1]):
        raise CompletedContextError("SECURITY_CONFLICT")
    source_identities = (source["identity"], history["contract_identity"],
                         history["dispatched_contract_identity"], reference["qualified_identity"])
    for key in ("exchange", "primary_exchange", "trading_class", "local_symbol"):
        retained_values = {owner[key] for owner in source_identities if owner[key] is not None}
        if len(retained_values) > 1:
            raise CompletedContextError("SECURITY_ROUTING_CONFLICT")
    spec = history["request_spec"]
    if (history["status"] != "COMPLETE_BARS" or history["end_received"] is not True
            or history.get("error_code") is not None
            or type(history.get("partial_count")) is not int or history["partial_count"] != 0
            or type(history.get("callback_start")) is not str or type(history.get("callback_end")) is not str
            or type(history["request_id"]) is not int or history["request_id"] <= 0
            or not isinstance(spec, dict) or spec.get("bar_size_setting") != "1 min"
            or spec.get("what_to_show") != "TRADES" or type(spec.get("format_date")) is not int
            or spec["format_date"] != 2 or spec.get("timestamp_semantics") != "UTC_BAR_START"
            or type(spec.get("use_rth")) is not int or spec["use_rth"] not in {0, 1}
            or spec.get("keep_up_to_date") is not False or spec.get("chart_options_empty") is not True
            or not isinstance(spec.get("duration_str"), str) or not spec["duration_str"]
            or not isinstance(spec.get("end_date_time"), str)):
        raise CompletedContextError("HISTORY_REQUEST_UNVERIFIED")
    dispatched = _context_utc(history["request_dispatched_at_utc"])
    completed = _context_utc(history["completed_at_utc"])
    if not dispatched <= completed <= now:
        raise CompletedContextError("HISTORY_CLOCK_CONFLICT")
    if (not all(reference[key] is True for key in ("reference_resolved", "qualification_usable_reference",
            "execution_usable_reference", "continuity_usable_reference", "reference_is_previous_completed_session"))
            or reference["reference_semantics"] != "PREVIOUS_COMPLETED_RTH_CLOSE"
            or _parse_trading_date(reference["reference_trading_date"]) != datetime.fromisoformat(window.previous_session).date()
            or reference["reference_degraded"] is not False or reference["reference_synthetic"] is not False
            or reference["reference_quality_tier"] not in {"PRIMARY", "SECONDARY"}
            or reference["reference_failure_reason"]):
        raise CompletedContextError("REFERENCE_UNVERIFIED")
    _context_number(reference["reference_price"], positive=True)
    if (quote["snapshot_complete"] is not True or quote["snapshot_completed_at_utc"] is None
            or not snapshot_completion_consistent(
                quote["snapshot_complete"], snapshot_end=quote["snapshot_completed_at_utc"],
                reason=quote["completion_reason"], broker_errors=quote["broker_errors"])
            or quote["market_data_type_confirmed"] is not True
            or quote["returned_market_data_type"] != "LIVE" or quote["market_data_type"] != "LIVE"
            or quote["requested_market_data_type"] != "LIVE"
            or type(quote["request_id"]) is not int or quote["request_id"] <= 0
            or data_quality_blocking_causes(quote["data_quality_flags"])):
        raise CompletedContextError("QUOTE_UNVERIFIED")
    if evidence_rejection(quote_evidence(quote["market_timestamp_utc"], quote["timestamp_source"],
                                        quote["data_quality_flags"]), now=now):
        raise CompletedContextError("QUOTE_TIME_REJECTED")
    validate_quote_acquisition_clock(quote, assessed_at=now)
    if not benchmark_companion:
        availability = quote.get("field_availability", {})
        missing_fields = quote.get("missing_fields_observed_at_utc", {})
        # Legacy receipts can omit per-field metadata, but an explicit absence takes precedence.
        if (not isinstance(availability, Mapping) or not isinstance(missing_fields, Mapping)
                or any(availability.get(field, True) is not True or field in missing_fields
                       for field in ("bid", "ask", "last", "volume"))):
            raise CompletedContextError("QUOTE_FIELD_AVAILABILITY_CONFLICT")
    last, bid, ask = (_context_number(quote[key], positive=True) for key in ("last", "bid", "ask"))
    volume = (_benchmark_companion_volume(source, identity, window, now, completed)
              if benchmark_companion else _context_number(quote["volume"]))
    if bid > ask:
        raise CompletedContextError("QUOTE_CROSSED")
    bars = history["bars"]
    selected_count = history["normalization_selected_count"]
    raw_selected = history["normalization_source_bars"]
    raw_stamps = history["normalized_raw_bar_timestamps"]
    if (type(history["source_bar_count"]) is not int
            or history["source_bar_count"] != len(history["raw_bar_timestamps"])
            or type(selected_count) is not int or selected_count > history["source_bar_count"]
            or type(history["normalization_rejected_count"]) is not int
            or history["normalization_rejected_count"] != 0 or raw_selected is None
            or selected_count != len(bars) or selected_count != len(raw_selected)
            or selected_count != len(raw_stamps)
            or history["raw_source_bars"] is None
            or len(history["raw_source_bars"]) != history["source_bar_count"]
            or tuple(history["raw_source_bars"][-selected_count:]) != tuple(raw_selected)
            or tuple(row["date"] for row in raw_selected) != tuple(raw_stamps)
            or tuple(history["raw_bar_timestamps"][-selected_count:]) != tuple(raw_stamps)):
        raise CompletedContextError("NORMALIZATION_UNVERIFIED_OR_REJECTED")
    if len(bars) < 16:
        raise CompletedContextError("HISTORY_LOOKBACK_INCOMPLETE")
    projected = []
    expected = window.current_open
    for bar, raw_timestamp, raw_bar in zip(bars, raw_stamps, raw_selected):
        # The owner supplies normalized Candle timestamps. Do not guess numeric,
        # naive or ambiguous broker-local strings into UTC interval starts.
        if not isinstance(bar.get("timestamp"), datetime):
            raise CompletedContextError("BAR_START_UNKNOWN")
        start = _context_utc(bar["timestamp"])
        if isinstance(raw_timestamp, bool) or _context_utc(normalize_intraday_bar_timestamp(raw_timestamp)) != start:
            raise CompletedContextError("BAR_RAW_TIMESTAMP_CONFLICT")
        end = start + timedelta(minutes=1)
        if start != expected or end > completed:
            raise CompletedContextError("BAR_COVERAGE_OR_COMPLETION_CONFLICT")
        values = {key: _context_number(bar[key], positive=key != "volume")
                  for key in ("open", "high", "low", "close", "volume")}
        if any(isinstance(raw_bar[key], bool) or float(raw_bar[key]) != values[key] for key in values):
            raise CompletedContextError("NORMALIZATION_RAW_CONFLICT")
        if not values["low"] <= min(values["open"], values["close"]) <= max(values["open"], values["close"]) <= values["high"]:
            raise CompletedContextError("BAR_GEOMETRY_INVALID")
        projected.append(dict(values, timestamp=start, end_timestamp=end,
                              raw_timestamp=raw_timestamp))
        expected = end
    if not 0 <= (now - expected).total_seconds() < 60:
        raise CompletedContextError("HISTORY_STALE_OR_FUTURE")
    five = []
    for offset in range(0, len(projected) - 4, 5):
        block = projected[offset:offset + 5]
        five.append(dict(timestamp=block[0]["timestamp"], end_timestamp=block[-1]["end_timestamp"],
            open=block[0]["open"], high=max(b["high"] for b in block), low=min(b["low"] for b in block),
            close=block[-1]["close"], volume=sum(b["volume"] for b in block),
            source_timestamps=tuple(b["raw_timestamp"] for b in block)))
    return dict(symbol=identity[1], last_price=last, day_volume=volume,
        minutes_since_open=int((now - window.current_open).total_seconds() // 60),
        bars_1m=projected, bars_5m=five, spread_pct=(ask - bid) / last,
        now_ts=now.isoformat(), completed_context_calendar=window.snapshot(),
        completed_context_configuration={"quote_max_age_seconds": get_config("IBKR_SNAPSHOT_MAX_AGE_SECONDS")})


@dataclass(frozen=True)
class CompletedSignalContext(Mapping[str, object]):
    """Detached component facts. Revalidation is required before consumption."""
    source_facts: dict
    payload: dict
    source_fingerprint: str
    derived_fingerprint: str

    def __getitem__(self, key):
        return self.payload[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.payload)

    def __len__(self):
        return len(self.payload)

    def revalidated(self, *, assessed_at):
        return _revalidate_completed_context(self, assessed_at=assessed_at)


@dataclass(frozen=True)
class BenchmarkVolumeCompanionContext:
    """Detached evidence for benchmark ATR measurement only."""

    source_facts: dict
    payload: dict
    source_fingerprint: str
    derived_fingerprint: str

    def revalidated(self, *, assessed_at):
        return _revalidate_completed_context(self, assessed_at=assessed_at, benchmark_companion=True)


def _revalidate_completed_context(context, *, assessed_at, benchmark_companion=False):
    if (_context_fingerprint(context.source_facts) != context.source_fingerprint
            or _context_fingerprint(context.payload) != context.derived_fingerprint):
        raise CompletedContextError("CONTEXT_MUTATED")
    current = _completed_context_values(context.source_facts, assessed_at=assessed_at,
                                        benchmark_companion=benchmark_companion)
    if current["completed_context_calendar"] != context.payload["completed_context_calendar"]:
        raise CompletedContextError("CALENDAR_CHANGED")
    if current["completed_context_configuration"] != context.payload["completed_context_configuration"]:
        raise CompletedContextError("CONFIGURATION_CHANGED")
    return current


def _completed_context_source(*, history, identity, quote, reference):
    from src.ibkr.market_data_client import HistoricalDataResult
    from src.market_data.candidate_identity import CandidateIdentity
    from src.domain.market_snapshot import MarketSnapshot
    from src.market_data.reference_resolver import CanonicalReferenceResult
    if not (isinstance(history, HistoricalDataResult) and isinstance(identity, CandidateIdentity)
            and isinstance(quote, MarketSnapshot) and isinstance(reference, CanonicalReferenceResult)):
        raise CompletedContextError("SOURCE_TYPE_UNKNOWN")
    return deepcopy({key: asdict(value) for key, value in
                     dict(history=history, identity=identity, quote=quote, reference=reference).items()})


def build_completed_context(*, history, identity, quote, reference, assessed_at):
    """Validate real historical-owner metadata without acquiring external data."""
    try:
        source = _completed_context_source(history=history, identity=identity, quote=quote, reference=reference)
        values = _completed_context_values(source, assessed_at=assessed_at)
        return CompletedSignalContext(source, values, _context_fingerprint(source), _context_fingerprint(values))
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:
        if isinstance(exc, CompletedContextError):
            raise
        raise CompletedContextError("SOURCE_MALFORMED") from exc


def build_benchmark_completed_context(*, history, identity, quote, reference, volume_companion, assessed_at):
    """Build measurement evidence while retaining the genuine incomplete quote."""
    try:
        source = _completed_context_source(history=history, identity=identity, quote=quote, reference=reference)
        source["volume_companion"] = deepcopy(volume_companion)
        values = _completed_context_values(source, assessed_at=assessed_at, benchmark_companion=True)
        return BenchmarkVolumeCompanionContext(source, values, _context_fingerprint(source),
                                               _context_fingerprint(values))
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:
        if isinstance(exc, CompletedContextError):
            raise
        raise CompletedContextError("SOURCE_MALFORMED") from exc


@dataclass(frozen=True)
class CompletedATRMeasurement:
    """Measurement only. No numerical admission bounds have been adopted."""
    policy: str
    source_sha256: str
    derived_sha256: str
    member_starts: tuple[str, ...]
    true_ranges: tuple[float, ...]
    seed_at: str
    seed_usd: float
    update_at: tuple[str, ...]
    atr_usd: tuple[float, ...]
    atr_pct: tuple[float, ...]
    latest_completed_close: float
    admission: str = "UNKNOWN"
    eligible: bool = False
    lower_bound_pct: None = None
    upper_bound_pct: None = None


def measure_completed_atr(context, *, assessed_at) -> CompletedATRMeasurement:
    """Wilder14 over the original open-aligned completed stream, never a suffix."""
    if not isinstance(context, (CompletedSignalContext, BenchmarkVolumeCompanionContext)):
        raise CompletedContextError("CONTEXT_TYPE_UNKNOWN")
    values = context.revalidated(assessed_at=assessed_at)
    bars = values["bars_1m"]
    ranges = tuple(max(bar["high"] - bar["low"], abs(bar["high"] - prior["close"]),
                       abs(bar["low"] - prior["close"]))
                   for prior, bar in zip(bars, bars[1:]))
    if len(ranges) < 14:
        raise CompletedContextError("ATR_WARMUP_INCOMPLETE")
    seed = sum(ranges[:14]) / 14
    levels = [seed]
    for value in ranges[14:]:
        levels.append((13 * levels[-1] + value) / 14)
    percentages = tuple(100 * level / bar["close"] for level, bar in zip(levels, bars[14:]))
    if not all(math.isfinite(x) and x >= 0 for x in (*ranges, *levels, *percentages)):
        raise CompletedContextError("ATR_ARITHMETIC_INVALID")
    # Check the detached source and derived members again before returning evidence.
    context.revalidated(assessed_at=assessed_at)
    return CompletedATRMeasurement(
        policy="P02_ATR_MEASUREMENT_V1", source_sha256=context.source_fingerprint,
        derived_sha256=context.derived_fingerprint,
        member_starts=tuple(bar["timestamp"].isoformat() for bar in bars),
        true_ranges=ranges, seed_at=bars[14]["end_timestamp"].isoformat(), seed_usd=seed,
        update_at=tuple(bar["end_timestamp"].isoformat() for bar in bars[14:]),
        atr_usd=tuple(levels), atr_pct=percentages, latest_completed_close=bars[-1]["close"])


def offline_atr_report(raw: bytes, *, expected_sha256: str) -> bytes:
    """Validate immutable supplied evidence; no IO, acquisition or live permission.

    Recorded assessments are retrospective only. Effective existing calendar and
    configuration must reproduce each supplied derived fingerprint. No config is
    installed from the input. MARKET_UNVERIFIED is a label, never data approval.
    """
    report, _ = _replay_offline_atr(raw, expected_sha256=expected_sha256)
    return report


def _replay_offline_atr(raw, *, expected_sha256, include_p03_structure=False):
    def refuse(reason):
        raise CompletedContextError(reason)

    def digest(value):
        return (isinstance(value, str) and len(value) == 64
                and all(c in "0123456789abcdef" for c in value))

    if type(raw) is not bytes or not 0 < len(raw) <= 16 * 1024 * 1024:
        refuse("OFFLINE_BYTES_INVALID")
    actual_hash = hashlib.sha256(raw).hexdigest()
    if not digest(expected_sha256) or actual_hash != expected_sha256:
        refuse("OFFLINE_HASH_CONFLICT")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                refuse("OFFLINE_DUPLICATE_KEY")
            result[key] = value
        return result

    def decode(value):
        if isinstance(value, dict):
            if "datetime" in value or "fold" in value:
                if (set(value) != {"datetime", "fold"} or type(value["fold"]) is not int
                        or value["fold"] not in (0, 1) or not isinstance(value["datetime"], str)):
                    refuse("OFFLINE_DATETIME_INVALID")
                _context_utc(value["datetime"])  # validate awareness without rewriting original offset
                return datetime.fromisoformat(value["datetime"].replace("Z", "+00:00")).replace(fold=value["fold"])
            return {k: decode(v) for k, v in value.items()}
        if isinstance(value, list):
            return [decode(v) for v in value]
        return value

    try:
        bundle = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                            parse_constant=lambda _: refuse("OFFLINE_NONFINITE"))
        if (type(bundle) is not dict or set(bundle) != {"schema", "dataset_id", "classification", "sessions"}
                or bundle["schema"] not in ("P02_ATR_OFFLINE_V1", BENCHMARK_COMPANION_INPUT_SCHEMA)
                or bundle["classification"] not in ("SYNTHETIC", "MARKET_UNVERIFIED")
                or not isinstance(bundle["dataset_id"], str) or not bundle["dataset_id"].strip()
                or len(bundle["dataset_id"]) > 256 or type(bundle["sessions"]) is not list
                or not 1 <= len(bundle["sessions"]) <= 512):
            refuse("OFFLINE_SCHEMA_INVALID")
        benchmark_companion = bundle["schema"] == BENCHMARK_COMPANION_INPUT_SCHEMA
        reports, seen = [], set()
        opening_structure = {}
        for row in bundle["sessions"]:
            if (type(row) is not dict or set(row) != {"source_facts", "assessed_at",
                    "expected_source_sha256", "expected_derived_sha256"}
                    or not digest(row["expected_source_sha256"]) or not digest(row["expected_derived_sha256"])):
                refuse("OFFLINE_SESSION_SCHEMA_INVALID")
            source = decode(row["source_facts"])
            assessed = _context_utc(row["assessed_at"])
            source_hash = _context_fingerprint(source)
            if source_hash != row["expected_source_sha256"]:
                refuse("OFFLINE_SOURCE_CONFLICT")
            values = _completed_context_values(source, assessed_at=assessed,
                                                benchmark_companion=benchmark_companion)
            derived_hash = _context_fingerprint(values)
            if derived_hash != row["expected_derived_sha256"]:
                refuse("OFFLINE_DERIVED_CONFLICT")
            key = (source["reference"]["identity_key"], values["completed_context_calendar"]["target_session"])
            if key in seen:
                refuse("OFFLINE_DUPLICATE_SESSION")
            seen.add(key)
            context_type = BenchmarkVolumeCompanionContext if benchmark_companion else CompletedSignalContext
            context = context_type(source, values, source_hash, derived_hash)
            measurement = measure_completed_atr(context, assessed_at=assessed)
            if include_p03_structure:
                from src.strategies.mean_reversion.regime_permissions import classify_benchmark_opening_structure

                # The ATR-only volume companion does not satisfy the strict P03 quote prerequisite.
                blocks = () if benchmark_companion else values["bars_5m"][-3:]
                opening_structure[key] = dict(
                    direction=classify_benchmark_opening_structure(blocks).value,
                    assessed_at_utc=assessed.isoformat(),
                    last_completed_5m_end_utc=blocks[-1]["end_timestamp"].isoformat() if len(blocks) == 3 else None,
                )
            history = source["history"]
            reports.append(dict(measurement=asdict(measurement), identity=source["identity"],
                source_facts=source,
                calendar=values["completed_context_calendar"], configuration=values["completed_context_configuration"],
                assessed_at=assessed.isoformat(), assessment_use="HISTORICAL_REPLAY_ONLY",
                request_id=history["request_id"], request_spec=history["request_spec"],
                dispatched_at=history["request_dispatched_at_utc"], completed_at=history["completed_at_utc"],
                raw_member_timestamps=history["normalized_raw_bar_timestamps"],
                coverage=dict(completed_1m=len(values["bars_1m"]), complete_5m=len(values["bars_5m"]),
                    true_range_count=len(measurement.true_ranges), start=measurement.member_starts[0],
                    end=measurement.update_at[-1]),
                quote_availability=("VALIDATED_COMPLETED_QUOTE_AND_VOLUME_COMPANION" if benchmark_companion
                                    else "VALIDATED_CONTEXT_QUOTE"), costs_availability="UNAVAILABLE"))
        schema = BENCHMARK_COMPANION_REPORT_SCHEMA if benchmark_companion else "P02_ATR_REPORT_V1"
        report = json.dumps(dict(schema=schema, input_sha256=actual_hash,
            dataset_id=bundle["dataset_id"], classification=bundle["classification"],
            approved_dataset=False, performance_claims=False, sessions=reports),
            sort_keys=True, allow_nan=False, separators=(",", ":"),
            default=lambda value: {"datetime": value.isoformat(), "fold": value.fold}
                if isinstance(value, datetime) else refuse("OFFLINE_ENCODING_INVALID")).encode("utf-8")
        # Research results stay outside the original retained ATR report bytes.
        return report, opening_structure
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError, RecursionError) as exc:
        if isinstance(exc, CompletedContextError):
            raise
        raise CompletedContextError("OFFLINE_INPUT_MALFORMED") from exc


def offline_benchmark_alignment(
        spy_input: bytes, qqq_input: bytes, *, spy_sha256: str, qqq_sha256: str,
        expected_report_sha256: Mapping[str, str] | None = None,
        expected_companion_sha256: Mapping[str, str | None] | None = None,
        expected_account_scope_sha256: str | None = None,
        include_p03_structure: bool = False,
) -> bytes:
    """Align completed RTH minutes, with optional retained report and sidecar proofs.

    An expected companion mapping covers both symbols. A None entry commits to
    the strict input mode with no companion. When supplied, the original
    account scope commitment also binds each retained companion. P03 research
    uses each original assessment.
    """
    if expected_companion_sha256 is not None and set(expected_companion_sha256) != {"SPY", "QQQ"}:
        raise CompletedContextError("BENCHMARK_ALIGNMENT_COMPANION_CONFLICT")
    reports = {}
    sessions = {}
    for symbol, raw, expected in (("SPY", spy_input, spy_sha256), ("QQQ", qqq_input, qqq_sha256)):
        replay, opening_structure = _replay_offline_atr(
            raw, expected_sha256=expected, include_p03_structure=include_p03_structure,
        )
        if (expected_report_sha256 is not None
                and hashlib.sha256(replay).hexdigest() != expected_report_sha256.get(symbol)):
            raise CompletedContextError("BENCHMARK_ALIGNMENT_REPORT_CONFLICT")
        report = json.loads(replay)
        indexed = {}
        listing = {field: set() for field in ("primary_exchange", "trading_class", "local_symbol")}
        for session in report["sessions"]:
            if session["identity"]["symbol"] != symbol:
                raise CompletedContextError("BENCHMARK_ALIGNMENT_SYMBOL_CONFLICT")
            day = session["calendar"]["target_session"]
            if day in indexed:
                raise CompletedContextError("BENCHMARK_ALIGNMENT_DUPLICATE_SESSION")
            source = session["source_facts"]
            companion = source.get("volume_companion")
            if expected_companion_sha256 is not None:
                digest = _context_fingerprint(companion) if companion is not None else None
                if digest != expected_companion_sha256[symbol]:
                    raise CompletedContextError("BENCHMARK_ALIGNMENT_COMPANION_CONFLICT")
            if (companion is not None and expected_account_scope_sha256 is not None
                    and companion["snapshot_scope"]["account_scope_sha256"] != expected_account_scope_sha256):
                raise CompletedContextError("BENCHMARK_ALIGNMENT_COMPANION_SCOPE_CONFLICT")
            if include_p03_structure:
                key = (source["reference"]["identity_key"], day)
                session["p03_opening_structure"] = opening_structure[key]
            indexed[day] = session
            history = source["history"]
            for identity in (source["identity"], history["contract_identity"],
                             history["dispatched_contract_identity"], source["reference"]["qualified_identity"]):
                for field, retained in listing.items():
                    if identity[field] is not None:
                        retained.add(identity[field])
        if len({session["identity"]["con_id"] for session in indexed.values()}) != 1:
            raise CompletedContextError("BENCHMARK_ALIGNMENT_SECURITY_CONFLICT")
        # A broker route can legitimately vary. Conflicting retained listing
        # descriptors cannot prove a stable security solely from the con_id.
        if any(len(retained) > 1 for retained in listing.values()):
            raise CompletedContextError("BENCHMARK_ALIGNMENT_LISTING_CONFLICT")
        reports[symbol] = report
        sessions[symbol] = indexed

    classification = reports["SPY"]["classification"]
    if reports["QQQ"]["classification"] != classification:
        raise CompletedContextError("BENCHMARK_ALIGNMENT_CLASSIFICATION_CONFLICT")
    if sessions["SPY"].keys() != sessions["QQQ"].keys():
        raise CompletedContextError("BENCHMARK_ALIGNMENT_SESSIONS_CONFLICT")

    aligned = []
    for day, spy in sorted(sessions["SPY"].items()):
        qqq = sessions["QQQ"][day]
        if spy["identity"]["con_id"] == qqq["identity"]["con_id"]:
            raise CompletedContextError("BENCHMARK_ALIGNMENT_SECURITY_CONFLICT")
        if spy["calendar"] != qqq["calendar"]:
            raise CompletedContextError("BENCHMARK_ALIGNMENT_CALENDAR_CONFLICT")
        left, right = spy["measurement"], qqq["measurement"]
        count = min(len(left["member_starts"]), len(right["member_starts"]))
        minutes = left["member_starts"][:count]
        if minutes != right["member_starts"][:count]:
            raise CompletedContextError("BENCHMARK_ALIGNMENT_MINUTES_CONFLICT")
        covered_until = min(spy["coverage"]["end"], qqq["coverage"]["end"])
        members = {}
        for symbol, session in (("SPY", spy), ("QQQ", qqq)):
            measurement = session["measurement"]
            members[symbol] = dict(
                con_id=session["identity"]["con_id"], source_sha256=measurement["source_sha256"],
                derived_sha256=measurement["derived_sha256"], assessed_at=session["assessed_at"],
                excluded_later_minutes=len(measurement["member_starts"]) - count,
                closes=[bar["close"] for bar in session["source_facts"]["history"]["bars"][:count]],
                atr_pct_by_end={end: value for end, value in zip(measurement["update_at"], measurement["atr_pct"],
                                                                strict=True) if end <= covered_until},
            )
            if include_p03_structure:
                members[symbol]["p03_opening_structure"] = session["p03_opening_structure"]
        aligned.append(dict(trading_date=day, covered_until_utc=covered_until,
                            minute_starts_utc=minutes, members=members))

    return json.dumps(dict(
        schema="P02_BENCHMARK_ALIGNMENT_V1", classification=classification,
        input_sha256={symbol: report["input_sha256"] for symbol, report in reports.items()},
        approved_dataset=False, performance_claims=False, costs_availability="UNAVAILABLE",
        admission="UNKNOWN", eligible=False, sessions=aligned,
    ), sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")
