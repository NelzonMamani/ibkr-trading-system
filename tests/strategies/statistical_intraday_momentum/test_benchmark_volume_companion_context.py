"""Replay a bounded benchmark-only volume source without enabling P02 intents."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from test_completed_context import (
    END, NOW, activated, bundle_for, chain, facts, owner, prohibit_acquisition_and_mutation, report,
)
from src.market_data.session_pct_change import covered_opening_window
from src.strategies.statistical_intraday_momentum.signal_engine.features import (
    BENCHMARK_COMPANION_INPUT_SCHEMA,
    BENCHMARK_COMPANION_MAX_SECONDS,
    BENCHMARK_COMPANION_REPORT_SCHEMA,
    BenchmarkVolumeCompanionContext,
    CompletedContextError,
    _context_fingerprint,
    build_benchmark_completed_context,
    build_completed_context,
    measure_completed_atr,
)
from src.strategies.statistical_intraday_momentum.signal_engine.signal_decision import decide_completed_intent
from src.strategy_portfolio.contracts import SignalIntent


@pytest.fixture
def benchmark_facts(facts):
    def at(seconds):
        return (END + timedelta(seconds=seconds)).isoformat()

    def assemble(symbol="SPY"):
        primary_exchange = "ARCA" if symbol == "SPY" else "NASDAQ"
        identity = replace(facts.identity, symbol=symbol, primary_exchange=primary_exchange,
                           local_symbol=symbol, trading_class=symbol)
        history = replace(facts.history, contract_identity=identity, dispatched_contract_identity=identity)
        reference = replace(facts.reference, symbol=symbol, qualified_identity=identity)
        prices = ("bid", "ask", "last", "close")
        quote = replace(
            facts.quote, symbol=symbol, close=facts.quote.last, volume=None, client_id=71, connection_epoch=2,
            asof_utc=END + timedelta(seconds=.35), market_data_type_received_at_utc=END + timedelta(seconds=.1),
            received_at_utc=END + timedelta(seconds=.2),
            market_data_type_confirmation_source="IBKR_MARKET_DATA_TYPE_CALLBACK",
            request_started_at_utc=at(.05), snapshot_completed_at_utc=at(.25), request_completed_at_utc=at(.3),
            completion_reason="snapshot_end", field_availability={**dict.fromkeys(prices, True), "volume": False},
            field_received_at_utc=dict.fromkeys((*prices, "market_timestamp"), at(.2)),
            missing_fields_observed_at_utc={"volume": at(.3)}, data_quality_flags=("MD_MISSING_VOLUME",),
        )
        scope = {
            "calendar_fingerprint": covered_opening_window(NOW).fingerprint,
            "account_scope_sha256": "a" * 64, "account_generation": 1, "connection_generation": 4,
        }
        companion = {
            "snapshot_request_id": quote.request_id, "snapshot_assessed_at_utc": at(.4),
            "snapshot_scope": dict(scope), "stream_scope": dict(scope), "request_mode": "STREAMING",
            "requested_market_data_type": "LIVE", "returned_market_data_type": "LIVE",
            "market_data_type_confirmed": True, "request_started_at_utc": at(1),
            "request_completed_at_utc": at(2.5), "local_cancel_and_retirement_verified": True,
            "native_volume": {
                "raw_value": 1_800_042, "source": "IBKR_NATIVE_TICK_SIZE", "tick_type": 8,
                "session_basis": "IBKR_CURRENT_TRADING_DAY_CUMULATIVE", "symbol": symbol,
                "con_id": identity.con_id, "security_type": "STK", "currency": "USD",
                "primary_exchange": primary_exchange, "request_id": 802, "client_id": 71,
                "connection_epoch": 2, "server_version": 219, "sdk_distribution": "10.50.2",
                "received_at_utc": at(2), "market_timestamp_utc": None, "market_data_status": "LIVE",
                "mixed_volume_tick_types": False, "nonlive_type_observed": False,
                "broker_error_observed": False, "unit": "UNKNOWN",
                "unit_source": "UNVERIFIED_NATIVE_VOLUME_SETTING", "shares": None,
            },
        }
        return dict(history=history, identity=identity, reference=reference, quote=quote,
                    volume_companion=companion, assessed_at=NOW)

    return assemble


@pytest.mark.parametrize("symbol", ["SPY", "QQQ"])
def test_companion_replay_preserves_both_sources_and_grants_no_signal_authority(benchmark_facts, symbol):
    parts = benchmark_facts(symbol)
    genuine_quote = parts["quote"]
    context = build_benchmark_completed_context(**parts)
    assert isinstance(context, BenchmarkVolumeCompanionContext)
    assert context.payload["day_volume"] == parts["volume_companion"]["native_volume"]["raw_value"]
    assert context.source_facts["quote"]["volume"] is None
    assert context.source_facts["quote"]["data_quality_flags"] == ("MD_MISSING_VOLUME",)
    assert genuine_quote.volume is None and genuine_quote.snapshot_complete
    assert context.source_facts["volume_companion"]["native_volume"]["shares"] is None
    assert decide_completed_intent(context, activated(), assessed_at=NOW).signal_intent == SignalIntent.NO_TRADE

    bundle = bundle_for(context)
    with pytest.raises(CompletedContextError, match="BENCHMARK_VOLUME_COMPANION_UNVERIFIED"):
        report(bundle)  # Existing strict replay cannot consume the companion schema.
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    output = json.loads(report(bundle))
    assert output["schema"] == BENCHMARK_COMPANION_REPORT_SCHEMA
    assert output["approved_dataset"] is output["performance_claims"] is False
    session, = output["sessions"]
    assert session["measurement"]["admission"] == "UNKNOWN"
    assert session["measurement"]["eligible"] is False
    assert session["source_facts"]["quote"]["volume"] is None
    assert session["quote_availability"] == "VALIDATED_COMPLETED_QUOTE_AND_VOLUME_COMPANION"

    standard_quote = replace(
        genuine_quote, volume=1_800_042, data_quality_flags=(),
        field_availability={**genuine_quote.field_availability, "volume": True},
        field_received_at_utc={**genuine_quote.field_received_at_utc,
                               "volume": genuine_quote.field_received_at_utc["last"]},
        missing_fields_observed_at_utc={},
    )
    standard = build_completed_context(**{name: value for name, value in parts.items()
        if name != "volume_companion"} | {"quote": standard_quote})
    assert measure_completed_atr(context, assessed_at=NOW).atr_usd == measure_completed_atr(
        standard, assessed_at=NOW).atr_usd


def test_companion_rejects_snapshot_receipt_before_request(benchmark_facts):
    parts = benchmark_facts()
    parts["quote"] = replace(parts["quote"], received_at_utc=END)
    with pytest.raises(CompletedContextError, match="QUOTE_ACQUISITION_CLOCK_CONFLICT"):
        build_benchmark_completed_context(**parts)


@pytest.mark.parametrize("contradiction", [{"error_code": 162}, {"partial_count": 2}])
def test_companion_rejects_a_rehashed_contradictory_history_receipt(benchmark_facts, contradiction):
    context = build_benchmark_completed_context(**benchmark_facts())
    bundle = bundle_for(context)
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    row, = bundle["sessions"]
    row["source_facts"]["history"].update(contradiction)
    row["expected_source_sha256"] = _context_fingerprint(row["source_facts"])

    with pytest.raises(CompletedContextError, match="HISTORY_REQUEST_UNVERIFIED"):
        report(bundle)


@pytest.mark.parametrize(("field", "value", "code"), [
    ("native_volume.symbol", "SPY", "SCOPE_CONFLICT"),
    ("native_volume.con_id", 987, "SCOPE_CONFLICT"),
    ("native_volume.connection_epoch", 3, "SCOPE_CONFLICT"),
    ("native_volume.request_id", 801, "SCOPE_CONFLICT"),
    ("native_volume.request_id", 800, "SCOPE_CONFLICT"),
    ("snapshot_request_id", 802, "SCOPE_CONFLICT"),
    ("stream_scope.account_scope_sha256", "b" * 64, "SCOPE_CONFLICT"),
    ("stream_scope.account_generation", 2, "SCOPE_CONFLICT"),
    ("stream_scope.connection_generation", 5, "SCOPE_CONFLICT"),
    ("stream_scope.calendar_fingerprint", "f" * 64, "SCOPE_CONFLICT"),
    ("native_volume.tick_type", 74, "UNVERIFIED"),
    ("native_volume.market_data_status", "DELAYED", "UNVERIFIED"),
    ("native_volume.nonlive_type_observed", True, "UNVERIFIED"),
    ("native_volume.unit", "SHARES", "UNVERIFIED"),
    ("native_volume.raw_value", 2**127 - 1, "VALUE_UNUSABLE"),
    ("native_volume.raw_value", -1, "VALUE_UNUSABLE"),
    ("native_volume.raw_value", "1000.25", "VALUE_UNUSABLE"),
    ("native_volume.raw_value", float("inf"), "VALUE_UNUSABLE"),
    ("native_volume.received_at_utc", "2026-11-13T15:05:02+00:00", "TIMING_UNVERIFIED"),
    ("native_volume.received_at_utc", "2026-11-13T15:05:04.500001+00:00", "TIMING_UNVERIFIED"),
    ("request_started_at_utc", "2026-11-13T15:05:03", "TIMING_UNVERIFIED"),
    ("local_cancel_and_retirement_verified", False, "UNVERIFIED"),
])
def test_companion_conflicting_or_unusable_facts_refuse(benchmark_facts, field, value, code):
    parts = benchmark_facts("QQQ")
    current = parts["volume_companion"]
    *parents, field = field.split(".")
    for parent in parents:
        current = current[parent]
    current[field] = value
    with pytest.raises(CompletedContextError, match=f"BENCHMARK_VOLUME_COMPANION_{code}"):
        build_benchmark_completed_context(**parts)


@pytest.mark.parametrize("extra_microseconds", [0, 1])
def test_companion_replay_respects_the_stream_duration_boundary(benchmark_facts, extra_microseconds):
    parts = benchmark_facts()
    stream_end = END + timedelta(seconds=1 + BENCHMARK_COMPANION_MAX_SECONDS, microseconds=extra_microseconds)
    parts["volume_companion"]["request_completed_at_utc"] = stream_end.isoformat()
    parts["assessed_at"] = stream_end + timedelta(seconds=1)
    if extra_microseconds:
        with pytest.raises(CompletedContextError, match="BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED"):
            build_benchmark_completed_context(**parts)
    else:
        context = build_benchmark_completed_context(**parts)
        bundle = bundle_for(context, assessed_at=parts["assessed_at"])
        bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
        assert json.loads(report(bundle))["schema"] == BENCHMARK_COMPANION_REPORT_SCHEMA


def test_rehashed_foreign_companion_and_renewed_assessment_refuse_offline(benchmark_facts):
    parts = benchmark_facts()
    context = build_benchmark_completed_context(**parts)
    parts["volume_companion"]["native_volume"]["raw_value"] = 0
    assert context.source_facts["volume_companion"]["native_volume"]["raw_value"] == 1_800_042
    bundle = deepcopy(bundle_for(context))
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    row, = bundle["sessions"]
    row["source_facts"]["volume_companion"]["native_volume"]["client_id"] = 73
    row["expected_source_sha256"] = _context_fingerprint(row["source_facts"])
    with pytest.raises(CompletedContextError, match="BENCHMARK_VOLUME_COMPANION_SCOPE_CONFLICT"):
        report(bundle)
    bundle = bundle_for(context, assessed_at=NOW + timedelta(seconds=15))
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    with pytest.raises(CompletedContextError, match="QUOTE_TIME_REJECTED"):
        report(bundle)


@pytest.mark.parametrize("extra_flag", ["MD_MISSING_BID", "MD_NONLIVE_CALLBACK"])
def test_companion_requires_the_sole_original_volume_omission(benchmark_facts, extra_flag):
    parts = benchmark_facts()
    parts["quote"] = replace(parts["quote"], data_quality_flags=("MD_MISSING_VOLUME", extra_flag))
    with pytest.raises(CompletedContextError, match="BENCHMARK_VOLUME_COMPANION_UNVERIFIED"):
        build_benchmark_completed_context(**parts)


@pytest.mark.parametrize("symbol", ["SPY", "QQQ"])
@pytest.mark.parametrize(("offset_us", "allowed"), [
    (None, False), (199999, False), (200000, True), (250000, True), (250001, False),
])
def test_companion_final_receipt_binds_fields_and_snapshot_end(benchmark_facts, symbol, offset_us, allowed):
    parts = benchmark_facts(symbol)
    stamp = None if offset_us is None else END + timedelta(microseconds=offset_us)
    parts["quote"] = replace(parts["quote"], received_at_utc=stamp)
    if allowed:
        context = build_benchmark_completed_context(**parts)
        assert context.payload["day_volume"] == 1_800_042
    else:
        with pytest.raises(CompletedContextError, match="BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED"):
            build_benchmark_completed_context(**parts)


@pytest.mark.parametrize("symbol", ["SPY", "QQQ"])
@pytest.mark.parametrize("offset_us", [200000, 200001, 250001])
def test_optional_size_callback_cannot_follow_final_receipt(benchmark_facts, symbol, offset_us):
    parts = benchmark_facts(symbol)
    quote = parts["quote"]
    receipts = dict(quote.field_received_at_utc, bid_size=(END + timedelta(microseconds=offset_us)).isoformat())
    parts["quote"] = replace(quote, bid_size=100, field_received_at_utc=receipts,
                             field_availability=dict(quote.field_availability, bid_size=True))
    if offset_us == 200000:
        assert build_benchmark_completed_context(**parts).payload["day_volume"] == 1_800_042
    else:
        with pytest.raises(CompletedContextError, match="BENCHMARK_VOLUME_COMPANION_TIMING_UNVERIFIED"):
            build_benchmark_completed_context(**parts)


@pytest.mark.parametrize("symbol", ["SPY", "QQQ"])
@pytest.mark.parametrize("field", ["market_timestamp", "bid_size"])
def test_contradictory_callback_cannot_be_both_received_and_missing(benchmark_facts, symbol, field):
    parts = benchmark_facts(symbol)
    quote = parts["quote"]
    missing = dict(quote.missing_fields_observed_at_utc, **{field: quote.missing_fields_observed_at_utc["volume"]})
    receipts = dict(quote.field_received_at_utc, bid_size=quote.field_received_at_utc["bid"])
    parts["quote"] = replace(quote, bid_size=100, field_received_at_utc=receipts,
                             field_availability=dict(quote.field_availability, bid_size=True),
                             missing_fields_observed_at_utc=missing)
    with pytest.raises(CompletedContextError):
        build_benchmark_completed_context(**parts)
