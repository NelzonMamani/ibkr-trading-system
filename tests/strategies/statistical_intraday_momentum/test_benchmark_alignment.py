from dataclasses import replace
from datetime import timedelta
import hashlib
import json

import pytest

from scripts.certification.review_benchmark_capture import main as review_benchmark_main
from src.config import config_resolver as cfg
from src.strategies.statistical_intraday_momentum.signal_engine.features import (
    BENCHMARK_COMPANION_INPUT_SCHEMA, CompletedContextError, build_benchmark_completed_context,
    offline_atr_report, offline_benchmark_alignment,
)
from test_benchmark_volume_companion_context import benchmark_facts
from test_benchmark_capture_review import HEAD, capture
from test_completed_context import (
    END, NOW, build, bundle_for, chain, encoded, facts, owner, prohibit_acquisition_and_mutation,
)
from test_next_session_catalyst import receipt


@pytest.fixture
def benchmark_input(facts):
    cfg.set_config_overrides(dict(cfg._CONFIG_OVERRIDES,
                                 MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-11-12', '2026-11-16'))))

    def build_input(symbol, con_id, *, drop_last=False, following_session=False, classification="SYNTHETIC",
                    listing_facts=None):
        date_shift = timedelta(days=3) if following_session else timedelta()
        clock_shift = date_shift - (timedelta(minutes=1) if drop_last else timedelta())
        asof = NOW + clock_shift
        quote_time = END + clock_shift
        identity = replace(facts.identity, symbol=symbol, con_id=con_id, **dict.fromkeys(listing_facts or {}))
        history = facts.history
        count = len(history) - int(drop_last)
        bars = tuple(replace(bar, timestamp=bar.timestamp + date_shift) for bar in history.bars[:count])
        raw_times = tuple(str(int(bar.timestamp.timestamp())) for bar in bars)
        raw_rows = tuple({**row, "date": timestamp}
                         for row, timestamp in zip(history.raw_source_bars[:count], raw_times, strict=True))
        history = replace(history, contract_identity=identity, dispatched_contract_identity=identity,
                          bars=bars, raw_source_bars=raw_rows, raw_bar_timestamps=raw_times,
                          normalization_source_bars=raw_rows, normalized_raw_bar_timestamps=raw_times,
                          source_bar_count=count, normalization_selected_count=count,
                          request_dispatched_at_utc=(quote_time - timedelta(seconds=1)).isoformat(),
                          completed_at_utc=quote_time.isoformat())
        quote = replace(facts.quote, symbol=symbol, con_id=con_id, asof_utc=quote_time, received_at_utc=quote_time,
                        market_timestamp_utc=quote_time, request_completed_at_utc=quote_time.isoformat(),
                        snapshot_completed_at_utc=quote_time.isoformat(),
                        field_received_at_utc={"last": quote_time.isoformat()})
        reference = replace(facts.reference, symbol=symbol, identity_key=f"conid:{con_id}", qualified_identity=identity,
                            reference_trading_date="2026-11-13" if following_session else "2026-11-12")
        if listing_facts:
            history = replace(history, dispatched_contract_identity=replace(identity, **listing_facts))
        context = build(facts, history=history, identity=identity, quote=quote, reference=reference, assessed_at=asof)
        bundle = bundle_for(context, assessed_at=asof)
        bundle["classification"] = classification
        return encoded(bundle)

    return build_input


def _align(spy, qqq):
    return json.loads(offline_benchmark_alignment(
        spy, qqq, spy_sha256=hashlib.sha256(spy).hexdigest(), qqq_sha256=hashlib.sha256(qqq).hexdigest(),
    ))


def test_p02_aligns_only_the_minutes_completed_by_both_benchmarks(benchmark_input):
    short_spy = benchmark_input("SPY", 123, drop_last=True)
    long_qqq = benchmark_input("QQQ", 456)
    aligned = _align(short_spy, long_qqq)
    assert aligned == _align(short_spy, long_qqq)
    assert aligned["approved_dataset"] is aligned["eligible"] is False
    assert aligned["admission"] == "UNKNOWN" and aligned["classification"] == "SYNTHETIC"
    session, = aligned["sessions"]
    assert session["trading_date"] == "2026-11-13"
    assert len(session["minute_starts_utc"]) == 34
    assert session["covered_until_utc"] == "2026-11-13T15:04:00+00:00"
    spy, qqq = (session["members"][symbol] for symbol in ("SPY", "QQQ"))
    assert (spy["con_id"], qqq["con_id"]) == (123, 456)
    assert (spy["excluded_later_minutes"], qqq["excluded_later_minutes"]) == (0, 1)
    assert len(spy["closes"]) == len(qqq["closes"]) == 34
    assert list(spy["atr_pct_by_end"]) == list(qqq["atr_pct_by_end"])
    assert max(qqq["atr_pct_by_end"]) == session["covered_until_utc"]


def test_p02_alignment_supports_independently_verified_strict_and_companion_inputs(benchmark_input, benchmark_facts):
    spy = build_benchmark_completed_context(**benchmark_facts("SPY"))
    bundle = bundle_for(spy)
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    bundle["classification"] = "MARKET_UNVERIFIED"
    qqq_input = benchmark_input("QQQ", 456, classification="MARKET_UNVERIFIED")
    aligned = _align(encoded(bundle), qqq_input)
    assert aligned["approved_dataset"] is aligned["performance_claims"] is aligned["eligible"] is False
    assert aligned["costs_availability"] == "UNAVAILABLE" and aligned["admission"] == "UNKNOWN"
    session, = aligned["sessions"]
    assert session["members"]["SPY"]["source_sha256"] == spy.source_fingerprint
    assert session["members"]["SPY"]["excluded_later_minutes"] == 0


@pytest.mark.parametrize("fault, reason", [
    ("swapped", "SYMBOL_CONFLICT"), ("same_contract", "SECURITY_CONFLICT"),
    ("different_date", "SESSIONS_CONFLICT"), ("mixed_classification", "CLASSIFICATION_CONFLICT"),
])
def test_p02_offline_alignment_refuses_noncomparable_inputs(benchmark_input, fault, reason):
    spy = benchmark_input("SPY", 123)
    qqq = benchmark_input("QQQ", 123 if fault == "same_contract" else 456,
                          following_session=fault == "different_date",
                          classification="MARKET_UNVERIFIED" if fault == "mixed_classification" else "SYNTHETIC")
    if fault == "swapped":
        spy, qqq = qqq, spy
    with pytest.raises(CompletedContextError, match=reason):
        _align(spy, qqq)


def test_p02_offline_alignment_cannot_substitute_benchmark_bytes(benchmark_input):
    spy, qqq = benchmark_input("SPY", 123), benchmark_input("QQQ", 456)
    with pytest.raises(CompletedContextError, match="OFFLINE_HASH_CONFLICT"):
        offline_benchmark_alignment(spy, qqq, spy_sha256="0" * 64, qqq_sha256=hashlib.sha256(qqq).hexdigest())


def test_p02_offline_alignment_requires_the_committed_reports_to_reproduce(benchmark_input):
    spy, qqq = benchmark_input("SPY", 123), benchmark_input("QQQ", 456)
    spy_hash, qqq_hash = (hashlib.sha256(raw).hexdigest() for raw in (spy, qqq))
    expected_reports = {
        symbol: hashlib.sha256(offline_atr_report(raw, expected_sha256=digest)).hexdigest()
        for symbol, raw, digest in (("SPY", spy, spy_hash), ("QQQ", qqq, qqq_hash))
    }
    kwargs = {"spy_sha256": spy_hash, "qqq_sha256": qqq_hash, "expected_report_sha256": expected_reports}
    assert json.loads(offline_benchmark_alignment(spy, qqq, **kwargs)) == _align(spy, qqq)

    expected_reports["QQQ"] = expected_reports["SPY"]
    with pytest.raises(CompletedContextError, match="BENCHMARK_ALIGNMENT_REPORT_CONFLICT"):
        offline_benchmark_alignment(spy, qqq, **kwargs)


def _retain_capture_inputs(rows, private, inputs):
    for row in rows:
        symbol = row["symbol"]
        replay_input = inputs[symbol]
        replay_sha = hashlib.sha256(replay_input).hexdigest()
        report = offline_atr_report(replay_input, expected_sha256=replay_sha)
        row["completed_1m"] = json.loads(report)["sessions"][0]["coverage"]["completed_1m"]
        for key, data in (("input", replay_input), ("report", report)):
            (private / f"{symbol}-offline-{key}.json").write_bytes(data)
            row[key] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_private_replay_measures_p03_at_each_original_assessment(benchmark_input, capture, capsys):
    records, write_zip, private = capture
    inputs = {
        "SPY": benchmark_input("SPY", 123, drop_last=True, classification="MARKET_UNVERIFIED"),
        "QQQ": benchmark_input("QQQ", 456, classification="MARKET_UNVERIFIED"),
    }
    _retain_capture_inputs(records["terminal/benchmark-capture-summary.json"]["assets"], private, inputs)
    capsys.readouterr()

    argv = [str(write_zip()), "--expected-head", HEAD, "--private-capture", str(private), "--align-private"]
    assert review_benchmark_main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    review = report["private_alignment"]
    assert review["common_completed_1m"] == 34
    structure = review["p03_structure_research"]
    assert structure["admission"] == structure["major_macro_event_window"] == "UNKNOWN"
    assert structure["benchmarks"] == {
        "SPY": {"direction": "UP", "assessed_at_utc": "2026-11-13T15:04:05+00:00",
                "last_completed_5m_end_utc": "2026-11-13T15:00:00+00:00"},
        "QQQ": {"direction": "UP", "assessed_at_utc": "2026-11-13T15:05:05+00:00",
                "last_completed_5m_end_utc": "2026-11-13T15:05:00+00:00"},
    }
    assert report["PAPER_READY"] is report["approved_dataset"] is False
    assert report["ATR_admission"] == "UNKNOWN"


def test_private_research_keeps_p03_unknown_for_an_atr_only_companion(benchmark_input, benchmark_facts):
    spy = build_benchmark_completed_context(**benchmark_facts("SPY"))
    bundle = bundle_for(spy)
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    bundle["classification"] = "MARKET_UNVERIFIED"
    spy_input = encoded(bundle)
    qqq_input = benchmark_input("QQQ", 456, classification="MARKET_UNVERIFIED")
    report = json.loads(offline_benchmark_alignment(
        spy_input, qqq_input, spy_sha256=hashlib.sha256(spy_input).hexdigest(),
        qqq_sha256=hashlib.sha256(qqq_input).hexdigest(), include_p03_structure=True,
    ))
    members = report["sessions"][0]["members"]
    spy_structure = members["SPY"]["p03_opening_structure"]
    assert spy_structure["direction"] == "UNKNOWN" and spy_structure["last_completed_5m_end_utc"] is None
    assert members["QQQ"]["p03_opening_structure"]["direction"] == "UP"
    assert report["eligible"] is report["approved_dataset"] is False


@pytest.mark.parametrize("fault", [
    None, "missing_sidecar", "strict_with_sidecar", "contradictory_sidecar", "different_account_scope",
])
def test_private_replay_binds_sidecar_to_the_companion_input(
        benchmark_input, benchmark_facts, capture, capsys, fault,
):
    records, write_zip, private = capture
    parts = benchmark_facts("SPY")
    companion = parts["volume_companion"]
    summary = records["terminal/benchmark-capture-summary.json"]
    if fault != "different_account_scope":
        for owner in ("snapshot_scope", "stream_scope"):
            companion[owner]["account_scope_sha256"] = summary["account_scope"]["sha256"]
    context = build_benchmark_completed_context(**parts)
    bundle = bundle_for(context)
    bundle["schema"] = BENCHMARK_COMPANION_INPUT_SCHEMA
    bundle["classification"] = "MARKET_UNVERIFIED"
    inputs = {
        "SPY": (benchmark_input("SPY", 123, classification="MARKET_UNVERIFIED")
                if fault == "strict_with_sidecar" else encoded(bundle)),
        "QQQ": benchmark_input("QQQ", 456, classification="MARKET_UNVERIFIED"),
    }
    rows = summary["assets"]
    _retain_capture_inputs(rows, private, inputs)
    if fault != "missing_sidecar":
        if fault == "contradictory_sidecar":
            native = companion["native_volume"]
            companion = dict(companion, native_volume=dict(native, raw_value=native["raw_value"] + 1))
        witness = encoded(companion)
        (private / "SPY-volume-companion.json").write_bytes(witness)
        rows[0].update(quote_volume_source="LIVE_STREAM_COMPANION",
                       volume_companion={"bytes": len(witness), "sha256": hashlib.sha256(witness).hexdigest()})
    capsys.readouterr()

    argv = [str(write_zip()), "--expected-head", HEAD]
    assert review_benchmark_main(argv) == 0
    assert json.loads(capsys.readouterr().out)["private_files_verified"] is False
    exit_code = review_benchmark_main([*argv, "--private-capture", str(private), "--align-private"])
    result = json.loads(capsys.readouterr().out)
    if fault is None:
        assert exit_code == 0
        replay = result["private_alignment"]
        structure = replay["p03_structure_research"]
        assert replay["common_completed_1m"] == 35
        assert structure["benchmarks"]["SPY"]["direction"] == "UNKNOWN"
        assert structure["benchmarks"]["QQQ"]["direction"] == "UP"
    else:
        assert exit_code == 2
        reason = ("PRIVATE_ALIGNMENT_COMPANION_SCOPE_CONFLICT" if fault == "different_account_scope"
                  else "PRIVATE_ALIGNMENT_COMPANION_CONFLICT")
        assert result["reason"] == reason
    assert result["PAPER_READY"] is False


@pytest.mark.parametrize("later_spy_id, later_qqq_id, aligned", [
    pytest.param(123, 456, True, id="stable-identities"),
    pytest.param(321, 456, False, id="spy-identity-replacement"),
    pytest.param(456, 123, False, id="benchmark-identity-swap"),
])
def test_p02_multisession_alignment_requires_stable_benchmark_identities(
        benchmark_input, later_spy_id, later_qqq_id, aligned,
):
    inputs = []
    for symbol, first_id, later_id in (("SPY", 123, later_spy_id), ("QQQ", 456, later_qqq_id)):
        first = json.loads(benchmark_input(symbol, first_id))
        later = json.loads(benchmark_input(symbol, later_id, following_session=True))
        first["sessions"].extend(later["sessions"])
        inputs.append(encoded(first))

    if aligned:
        report = _align(*inputs)
        assert [row["trading_date"] for row in report["sessions"]] == ["2026-11-13", "2026-11-16"]
    else:
        with pytest.raises(CompletedContextError, match="BENCHMARK_ALIGNMENT_SECURITY_CONFLICT"):
            _align(*inputs)


@pytest.mark.parametrize("later_listing", ["ARCA", "NASDAQ", None])
def test_p02_multisession_alignment_checks_each_retained_listing_witness(benchmark_input, later_listing):
    bundles = []
    for symbol, con_id in (("SPY", 123), ("QQQ", 456)):
        first_listing = {"primary_exchange": "ARCA"} if symbol == "SPY" else None
        second_listing = {"primary_exchange": later_listing} if symbol == "SPY" else None
        first = json.loads(benchmark_input(symbol, con_id, listing_facts=first_listing))
        later = json.loads(benchmark_input(symbol, con_id, following_session=True, listing_facts=second_listing))
        first["sessions"].extend(later["sessions"])
        bundles.append(encoded(first))

    if later_listing == "NASDAQ":
        with pytest.raises(CompletedContextError, match="BENCHMARK_ALIGNMENT_LISTING_CONFLICT"):
            _align(*bundles)
    else:
        assert len(_align(*bundles)["sessions"]) == 2
