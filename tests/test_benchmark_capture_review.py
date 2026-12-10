"""Verify the sealed metadata and original retained bytes without broker IO."""

import hashlib
import json
import zipfile

import pytest

from scripts.certification.review_benchmark_capture import BenchmarkReviewRefused, main, review_capture
from src.ibkr.shutdown_evidence import (
    BENCHMARK_PROFILE, BENCHMARK_REQUIRED_HOOKS, ShutdownEvidence, complete_after_process_exit,
)
from test_pr1090_evidence_safety import verified_process


HEAD = "1" * 40


@pytest.fixture
def capture(tmp_path):
    private = tmp_path / "private" / "capture"
    private.mkdir(parents=True)

    def retain(name, data):
        (private / name).write_bytes(data)
        return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}

    scope = retain("original-account-scope.json", b"private fixture account scope")
    proof = ShutdownEvidence(runtime_profile=BENCHMARK_PROFILE)
    proof.record("GRACEFUL_STOP_REQUESTED", completed=True)
    proof.record("SHUTDOWN_STARTED", completed=True)
    for hook in BENCHMARK_REQUIRED_HOOKS:
        proof.attempt(hook, lambda: True)
    proof.record("SHUTDOWN_COMPLETE", completed=True)
    proof.record("TERMINAL_FLUSHED", completed=True)
    process = verified_process(lambda: 0)
    shutdown = proof.payload()
    shutdown.update(pid=process.pid, process_identity=process.runtime_identity, capture_account_scope=scope)
    terminal_dir = tmp_path / "terminal"
    terminal_dir.mkdir()
    (terminal_dir / "shutdown_evidence.json").write_text(json.dumps(shutdown))
    result = complete_after_process_exit(terminal_dir, process, lambda: True,
        lambda: {"query_completed": True, "disconnected": True}, expected_profile=BENCHMARK_PROFILE)
    assert result["passed"]
    terminal = json.loads((terminal_dir / "terminal_evidence.json").read_text())

    assets = []
    for symbol in ("SPY", "QQQ"):
        assets.append({
            "symbol": symbol, "status": "MEASUREMENT_RECORDED", "reason": None,
            "completed_1m": 43, "quote_available": True, "costs_available": False,
            "raw": retain(f"{symbol}-raw.json", b"private fixture market data"),
            "input": retain(f"{symbol}-offline-input.json", b"private fixture input"),
            "report": retain(f"{symbol}-offline-report.json", b"private fixture report"),
        })
    records = {
        "phase-status.json": {
            "preparation_exit": 0, "preflight_exit": 0, "observation_exit": 0, "package_exit": 0, "final_exit": 0,
            "package_status": "PASS", "preflight_deadline_status": "TIMELY_EXIT_VERIFIED",
        },
        "preflight.json": {"head": HEAD, "mode": "READ_ONLY", "write_guards_verified": True,
                           "sdk_attempt_audit_verified": True, "PAPER_READY": False},
        "operator-summary.json": {"head": HEAD, "observation_attempted": True, "terminal_checks_passed": True,
                                  "tracked_source_unchanged": True, "operator_order_state_unchanged": True,
                                  "PAPER_READY": False},
        "terminal/terminal_evidence.json": terminal,
        "terminal/shutdown_evidence.json": shutdown,
        "terminal/benchmark-capture-summary.json": {
            "profile": BENCHMARK_PROFILE, "account_scope": scope, "elapsed_seconds": 75.0,
            "capture_completed": True, "retention_complete": True,
            "approved_dataset": False, "ATR_admission": "UNKNOWN", "PAPER_READY": False, "assets": assets,
        },
        "shareable-evidence-scan.json": {"passed": True},
    }

    def write_zip():
        path = tmp_path / "observation.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, value in records.items():
                archive.writestr(name, json.dumps(value).encode("utf-8-sig"))
        return path

    return records, write_zip, private


def test_review_public_receipt_and_private_commitments(capture):
    _, write_zip, private = capture
    archive = write_zip()
    public = review_capture(archive, expected_head=HEAD)
    local = review_capture(archive, expected_head=HEAD, private_capture=private)
    assert public["private_files_verified"] is False
    assert local == dict(public, private_files_verified=True)
    assert [row["completed_1m"] for row in local["assets"]] == [43, 43]
    assert local["approved_dataset"] is local["PAPER_READY"] is False
    assert local["ATR_admission"] == "UNKNOWN"


def test_private_alignment_requires_retained_originals_and_both_measurements(capture):
    records, write_zip, private = capture
    with pytest.raises(BenchmarkReviewRefused, match="PRIVATE_ALIGNMENT_REQUIRES_CAPTURE"):
        review_capture(write_zip(), expected_head=HEAD, align_private=True)

    qqq = records["terminal/benchmark-capture-summary.json"]["assets"][1]
    qqq.update(status="REFUSED", reason="SOURCE_REFUSED")
    del qqq["input"], qqq["report"]
    with pytest.raises(BenchmarkReviewRefused, match="PRIVATE_ALIGNMENT_REQUIRES_BOTH_MEASUREMENTS"):
        review_capture(write_zip(), expected_head=HEAD, private_capture=private, align_private=True)


def test_private_review_checks_the_original_volume_companion(capture):
    records, write_zip, private = capture
    row = records["terminal/benchmark-capture-summary.json"]["assets"][0]
    companion = private / "SPY-volume-companion.json"
    witness = b'{"value":100}'
    companion.write_bytes(witness)
    row["volume_companion"] = {"bytes": len(witness), "sha256": hashlib.sha256(witness).hexdigest()}
    row["quote_volume_source"] = "LIVE_STREAM_COMPANION"
    archive = write_zip()

    assert review_capture(archive, expected_head=HEAD, private_capture=private)["private_files_verified"]
    companion.write_bytes(b'{"value":200}')
    with pytest.raises(BenchmarkReviewRefused, match="PRIVATE_CAPTURE_COMMITMENT_MISMATCH"):
        review_capture(archive, expected_head=HEAD, private_capture=private)


def test_measured_companion_requires_a_commitment_in_the_public_receipt(capture):
    records, write_zip, _ = capture
    row = records["terminal/benchmark-capture-summary.json"]["assets"][0]
    row["quote_volume_source"] = "LIVE_STREAM_COMPANION"

    with pytest.raises(BenchmarkReviewRefused, match="BENCHMARK_VOLUME_SOURCE_INVALID"):
        review_capture(write_zip(), expected_head=HEAD)


def test_private_alignment_uses_verified_bytes_and_emits_only_summary(capture, monkeypatch, capsys):
    records, write_zip, private = capture
    rows = records["terminal/benchmark-capture-summary.json"]["assets"]
    rows[0]["completed_1m"] = 42
    calls = []

    def align(spy, qqq, *, spy_sha256, qqq_sha256, expected_report_sha256,
              expected_companion_sha256, expected_account_scope_sha256, include_p03_structure):
        assert spy == qqq == b"private fixture input"
        assert (spy_sha256, qqq_sha256) == tuple(row["input"]["sha256"] for row in rows)
        assert expected_report_sha256 == {row["symbol"]: row["report"]["sha256"] for row in rows}
        assert expected_companion_sha256 == {"SPY": None, "QQQ": None}
        assert expected_account_scope_sha256 == records["terminal/benchmark-capture-summary.json"]["account_scope"]["sha256"]
        assert include_p03_structure is True
        calls.append(True)
        print("private diagnostic")
        return json.dumps({
            "classification": "MARKET_UNVERIFIED",
            "sessions": [{
                "trading_date": "2026-12-10",
                "minute_starts_utc": list(range(42)),
                "members": {symbol: {"excluded_later_minutes": excluded, "closes": ["private price"],
                                     "p03_opening_structure": {"direction": "UNKNOWN"}}
                            for symbol, excluded in (("SPY", 0), ("QQQ", 1))},
            }],
        }).encode()

    monkeypatch.setattr("src.strategies.statistical_intraday_momentum.signal_engine.features.offline_benchmark_alignment",
                        align)
    argv = [str(write_zip()), "--expected-head", HEAD, "--private-capture", str(private), "--align-private"]
    assert main(argv) == 0
    report = json.loads(capsys.readouterr().out)
    alignment = report["private_alignment"]
    assert set(alignment) == {"status", "trading_date", "common_completed_1m", "sha256", "p03_structure_research"}
    assert alignment["status"] == "P02_PRIVATE_ALIGNMENT_VERIFIED"
    assert alignment["trading_date"] == "2026-12-10" and alignment["common_completed_1m"] == 42
    assert report["PAPER_READY"] is report["approved_dataset"] is False
    assert report["ATR_admission"] == "UNKNOWN" and calls == [True]

    rows[0]["completed_1m"] += 1
    write_zip()
    assert main(argv) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "PRIVATE_ALIGNMENT_COVERAGE_CONFLICT"

    (private / "SPY-offline-input.json").write_bytes(b"private fixture tampered")
    assert main(argv) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "PRIVATE_CAPTURE_COMMITMENT_MISMATCH"
    assert calls == [True, True]


def test_private_alignment_redacts_configuration_errors(capture, monkeypatch, capsys):
    from src.config.config_resolver import ConfigResolutionError

    def fail(*args, **kwargs):
        raise ConfigResolutionError("private configuration")

    _, write_zip, private = capture
    monkeypatch.setattr("src.strategies.statistical_intraday_momentum.signal_engine.features.offline_benchmark_alignment",
                        fail)
    argv = [str(write_zip()), "--expected-head", HEAD, "--private-capture", str(private), "--align-private"]
    assert main(argv) == 2
    output = capsys.readouterr()
    assert json.loads(output.out) == {
        "status": "BENCHMARK_REVIEW_REFUSED",
        "reason": "PRIVATE_ALIGNMENT_CONFIGURATION_UNVERIFIED",
        "PAPER_READY": False,
    }
    assert output.err == ""


@pytest.mark.parametrize(("file", "key", "value", "code"), [
    ("preflight.json", "head", "2" * 40, "SOURCE_PIN_MISMATCH"),
    ("preflight.json", "mode", "PAPER", "READ_ONLY_PREFLIGHT_UNVERIFIED"),
    ("preflight.json", "PAPER_READY", True, "UNEXPECTED_TRADING_AUTHORITY"),
    ("phase-status.json", "observation_exit", False, "ARCHIVE_PHASES_INCOMPLETE"),
    ("terminal/terminal_evidence.json", "audit_mutation_attempts", {"place": 0, "cancel": 1, "modify": 0},
     "TERMINAL_EVIDENCE_INVALID"),
    ("terminal/benchmark-capture-summary.json", "approved_dataset", True, "UNEXPECTED_TRADING_AUTHORITY"),
    ("terminal/benchmark-capture-summary.json", "retention_complete", False, "BENCHMARK_CAPTURE_INCOMPLETE"),
    ("terminal/benchmark-capture-summary.json", "account_scope", {"bytes": 1, "sha256": "0"*64},
     "CAPTURE_ACCOUNT_COMMITMENT_MISMATCH"),
])
def test_review_rejects_contradictory_receipts(capture, file, key, value, code):
    records, write_zip, _ = capture
    records[file][key] = value
    with pytest.raises(BenchmarkReviewRefused, match=code):
        review_capture(write_zip(), expected_head=HEAD)


def test_review_preserves_refusal_and_checks_private_integrity(capture):
    records, write_zip, private = capture
    qqq = records["terminal/benchmark-capture-summary.json"]["assets"][1]
    qqq.update(status="REFUSED", reason="SOURCE_REFUSED")
    del qqq["input"], qqq["report"]
    # Capture can retain a volume witness before a later source validation refuses the asset.
    companion = b'{"value":100}'
    (private / "QQQ-volume-companion.json").write_bytes(companion)
    qqq["volume_companion"] = {"bytes": len(companion), "sha256": hashlib.sha256(companion).hexdigest()}
    archive = write_zip()
    result = review_capture(archive, expected_head=HEAD, private_capture=private)
    assert result["assets"][1] == {"symbol": "QQQ", "status": "REFUSED"}

    raw = private / "QQQ-raw.json"
    raw.write_bytes(raw.read_bytes().replace(b"market", b"prices"))
    with pytest.raises(BenchmarkReviewRefused, match="PRIVATE_CAPTURE_COMMITMENT_MISMATCH"):
        review_capture(archive, expected_head=HEAD, private_capture=private)


@pytest.mark.parametrize("contradiction", ["missing_identity", "mismatched_runtime", "other_shutdown_profile", "missing_child_hooks"])
def test_review_binds_the_original_child_shutdown_to_terminal_evidence(capture, contradiction):
    records, write_zip, _ = capture
    shutdown = records["terminal/shutdown_evidence.json"]
    terminal = records["terminal/terminal_evidence.json"]
    if contradiction == "missing_identity":
        del shutdown["process_identity"], terminal["process_identity"]
    elif contradiction == "mismatched_runtime":
        terminal["runtime_identity"] = dict(terminal["runtime_identity"], pid=123)
    elif contradiction == "other_shutdown_profile":
        shutdown["runtime_profile"] = "PAPER"
    else:
        shutdown["hooks"] = []

    with pytest.raises(BenchmarkReviewRefused, match="TERMINAL_EVIDENCE_INVALID"):
        review_capture(write_zip(), expected_head=HEAD)


def test_review_does_not_select_between_duplicate_archive_members(capture):
    records, write_zip, _ = capture
    archive = write_zip()
    with zipfile.ZipFile(archive, "a") as duplicate, pytest.warns(UserWarning, match="Duplicate name"):
        duplicate.writestr("preflight.json", json.dumps(records["preflight.json"]))
    with pytest.raises(BenchmarkReviewRefused, match="DUPLICATE_ARCHIVE_ENTRY"):
        review_capture(archive, expected_head=HEAD)
