"""Verify benchmark metadata and, locally, the retained file commitments."""

import argparse
import hashlib
import json
import math
import re
import zipfile
from pathlib import Path

from src.ibkr.shutdown_evidence import BENCHMARK_PROFILE, SHUTDOWN_SCHEMA, validate_terminal
from src.runtime.process_identity import _validate_identity


_METADATA_LIMIT = 64 * 1024
_CAPTURE_LIMIT = 64 * 1024 * 1024
_PHASES = ("preparation_exit", "preflight_exit", "observation_exit", "package_exit", "final_exit")
_SYMBOLS = ("SPY", "QQQ")
_SHA256 = re.compile(r"[a-f0-9]{64}")


class BenchmarkReviewRefused(ValueError):
    """A fixed diagnostic code that can be shared without the captured data."""


def _require(condition, code):
    if not condition:
        raise BenchmarkReviewRefused(code)


def _unique_object(items):
    result = dict(items)
    _require(len(result) == len(items), "DUPLICATE_METADATA_KEY")
    return result


def _metadata(archive, name):
    info = archive.getinfo(name)
    _require(0 < info.file_size <= _METADATA_LIMIT, "METADATA_SIZE_INVALID")
    data = json.loads(archive.read(info).decode("utf-8-sig"), object_pairs_hook=_unique_object)
    _require(isinstance(data, dict), "METADATA_OBJECT_REQUIRED")
    return data


def _commitment(value, *, limit=_CAPTURE_LIMIT):
    _require(isinstance(value, dict) and set(value) == {"bytes", "sha256"}
             and type(value["bytes"]) is int and 0 < value["bytes"] <= limit
             and isinstance(value["sha256"], str) and _SHA256.fullmatch(value["sha256"]),
             "FILE_COMMITMENT_INVALID")
    return value


def _match_retained_files(directory, commitments):
    _require(directory.is_dir() and not directory.is_symlink(), "PRIVATE_CAPTURE_DIR_UNVERIFIED")
    _require(sum(item["bytes"] for item in commitments.values()) <= _CAPTURE_LIMIT,
             "PRIVATE_CAPTURE_SIZE_INVALID")
    for name, commitment in commitments.items():
        path = directory / name
        _require(path.is_file() and not path.is_symlink(), "PRIVATE_CAPTURE_FILE_UNVERIFIED")
        try:
            with path.open("rb") as stream:
                # Bound the read including the witness of excess bytes.
                data = stream.read(commitment["bytes"] + 1)
        except OSError:
            raise BenchmarkReviewRefused("PRIVATE_CAPTURE_FILE_UNVERIFIED") from None
        _require(len(data) == commitment["bytes"] and hashlib.sha256(data).hexdigest() == commitment["sha256"],
                 "PRIVATE_CAPTURE_COMMITMENT_MISMATCH")


def _verify_terminal(terminal, shutdown):
    identity = shutdown.get("process_identity")
    try:
        _validate_identity(identity)
        verdict = validate_terminal(terminal, expected_profile=BENCHMARK_PROFILE)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        raise BenchmarkReviewRefused("TERMINAL_EVIDENCE_INVALID") from None
    pids = (shutdown.get("pid"), terminal.get("pid"), terminal.get("runtime_pid"))
    events = shutdown.get("events")
    _require(
        verdict["passed"] and shutdown.get("schema") == terminal.get("schema") == SHUTDOWN_SCHEMA
        and shutdown.get("runtime_profile") == BENCHMARK_PROFILE
        and identity == terminal.get("process_identity") == terminal.get("runtime_identity")
        and all(type(pid) is int and pid == identity["pid"] for pid in pids)
        and terminal.get("child_shutdown_identity_matched") is True
        and terminal.get("supervisor_runtime_identity_verified") is True
        and shutdown.get("hooks") == terminal.get("hooks")
        and isinstance(events, list) and events and events == terminal["events"][:len(events)]
        and shutdown.get("mutation_attempts") == terminal.get("mutation_attempts"),
        "TERMINAL_EVIDENCE_INVALID",
    )


def review_capture(path, *, expected_head, private_capture=None):
    """Cross-check a successful capture's public receipts without giving it trading authority."""
    _require(isinstance(expected_head, str) and re.fullmatch(r"[a-f0-9]{40}", expected_head),
             "EXPECTED_SOURCE_PIN_INVALID")
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            _require(len(names) == len(set(names)), "DUPLICATE_ARCHIVE_ENTRY")
            phase = _metadata(archive, "phase-status.json")
            preflight = _metadata(archive, "preflight.json")
            operator = _metadata(archive, "operator-summary.json")
            terminal = _metadata(archive, "terminal/terminal_evidence.json")
            shutdown = _metadata(archive, "terminal/shutdown_evidence.json")
            capture = _metadata(archive, "terminal/benchmark-capture-summary.json")
            privacy = _metadata(archive, "shareable-evidence-scan.json")
    except BenchmarkReviewRefused:
        raise
    except (OSError, KeyError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile):
        raise BenchmarkReviewRefused("ARCHIVE_METADATA_UNAVAILABLE") from None

    _require(preflight.get("head") == operator.get("head") == expected_head, "SOURCE_PIN_MISMATCH")
    _require(preflight.get("mode") == "READ_ONLY" and preflight.get("write_guards_verified") is True
             and preflight.get("sdk_attempt_audit_verified") is True, "READ_ONLY_PREFLIGHT_UNVERIFIED")
    _require(all(type(phase.get(name)) is int and phase[name] == 0 for name in _PHASES)
             and phase.get("package_status") == "PASS"
             and phase.get("preflight_deadline_status") == "TIMELY_EXIT_VERIFIED",
             "ARCHIVE_PHASES_INCOMPLETE")
    _require(privacy.get("passed") is True and operator.get("observation_attempted") is True
             and operator.get("terminal_checks_passed") is True and operator.get("tracked_source_unchanged") is True
             and operator.get("operator_order_state_unchanged") is True, "OPERATOR_EVIDENCE_INCOMPLETE")
    _verify_terminal(terminal, shutdown)

    duration = capture.get("elapsed_seconds")
    _require(capture.get("profile") == BENCHMARK_PROFILE and capture.get("capture_completed") is True
             and capture.get("retention_complete") is True and type(duration) in (int, float)
             and 0 <= duration < math.inf, "BENCHMARK_CAPTURE_INCOMPLETE")
    _require(capture.get("approved_dataset") is False and capture.get("ATR_admission") == "UNKNOWN"
             and capture.get("PAPER_READY") is False and operator.get("PAPER_READY") is False
             and preflight.get("PAPER_READY") is False,
             "UNEXPECTED_TRADING_AUTHORITY")
    account = _commitment(capture.get("account_scope"), limit=4096)
    _require(account == terminal.get("capture_account_scope") == shutdown.get("capture_account_scope"),
             "CAPTURE_ACCOUNT_COMMITMENT_MISMATCH")
    commitments = {"original-account-scope.json": account}
    rows = capture.get("assets")
    _require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
             and tuple(row.get("symbol") for row in rows) == _SYMBOLS, "BENCHMARK_COHORT_INVALID")
    outcomes = []
    for row in rows:
        symbol = row["symbol"]
        commitments[symbol + "-raw.json"] = _commitment(row.get("raw"))
        status = row.get("status")
        if status == "MEASUREMENT_RECORDED":
            count = row.get("completed_1m")
            _require(type(count) is int and count > 0 and row.get("quote_available") is True
                     and row.get("costs_available") is False and row.get("reason") is None,
                     "BENCHMARK_MEASUREMENT_INVALID")
            commitments[symbol + "-offline-input.json"] = _commitment(row.get("input"))
            commitments[symbol + "-offline-report.json"] = _commitment(row.get("report"))
            outcomes.append({"symbol": symbol, "status": status, "completed_1m": count, "quote_available": True})
        else:
            _require(status == "REFUSED" and "input" not in row and "report" not in row,
                     "BENCHMARK_MEASUREMENT_INVALID")
            outcomes.append({"symbol": symbol, "status": "REFUSED"})

    if private_capture is not None:
        _match_retained_files(Path(private_capture), commitments)
    return {
        "status": "BENCHMARK_RECEIPTS_VERIFIED",
        "source_head": expected_head,
        "assets": outcomes,
        "private_files_verified": private_capture is not None,
        "approved_dataset": False,
        "ATR_admission": "UNKNOWN",
        "PAPER_READY": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--expected-head", required=True, help="Reviewed source commit for this run.")
    parser.add_argument("--private-capture", type=Path, help="Optional original local private/capture folder.")
    args = parser.parse_args(argv)
    try:
        report = review_capture(args.archive, expected_head=args.expected_head, private_capture=args.private_capture)
    except BenchmarkReviewRefused as exc:
        print(json.dumps({"status": "BENCHMARK_REVIEW_REFUSED", "reason": str(exc), "PAPER_READY": False}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
