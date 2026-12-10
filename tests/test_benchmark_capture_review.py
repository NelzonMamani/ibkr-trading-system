"""Verify the sealed metadata and original retained bytes without broker IO."""

import hashlib
import json
import zipfile

import pytest

from scripts.certification.review_benchmark_capture import BenchmarkReviewRefused, review_capture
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
