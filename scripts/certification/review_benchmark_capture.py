"""Verify benchmark metadata, optionally replaying the locally retained benchmark inputs."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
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


def _match_retained_files(directory, commitments, *, retain=()):
    _require(directory.is_dir() and not directory.is_symlink(), "PRIVATE_CAPTURE_DIR_UNVERIFIED")
    _require(sum(item["bytes"] for item in commitments.values()) <= _CAPTURE_LIMIT,
             "PRIVATE_CAPTURE_SIZE_INVALID")
    retained = {}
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
        if name in retain:
            retained[name] = data
    return retained


def _review_alignment(retained, rows, *, account_scope_sha256):
    from src.config.config_resolver import ConfigResolutionError
    from src.strategies.statistical_intraday_momentum.signal_engine.features import (
        CompletedContextError, offline_benchmark_alignment,
    )

    spy, qqq = rows
    try:
        aligned = offline_benchmark_alignment(
            retained["SPY-offline-input.json"], retained["QQQ-offline-input.json"],
            spy_sha256=spy["input"]["sha256"], qqq_sha256=qqq["input"]["sha256"],
            expected_report_sha256={row["symbol"]: row["report"]["sha256"] for row in rows},
            expected_companion_sha256={row["symbol"]: row.get("volume_companion", {}).get("sha256") for row in rows},
            expected_account_scope_sha256=account_scope_sha256,
            include_p03_structure=True,
        )
    except ConfigResolutionError:
        raise BenchmarkReviewRefused("PRIVATE_ALIGNMENT_CONFIGURATION_UNVERIFIED") from None
    except CompletedContextError as exc:
        if str(exc) == "BENCHMARK_ALIGNMENT_REPORT_CONFLICT":
            raise BenchmarkReviewRefused("PRIVATE_ALIGNMENT_REPORT_CONFLICT") from None
        if str(exc) == "BENCHMARK_ALIGNMENT_COMPANION_CONFLICT":
            raise BenchmarkReviewRefused("PRIVATE_ALIGNMENT_COMPANION_CONFLICT") from None
        if str(exc) == "BENCHMARK_ALIGNMENT_COMPANION_SCOPE_CONFLICT":
            raise BenchmarkReviewRefused("PRIVATE_ALIGNMENT_COMPANION_SCOPE_CONFLICT") from None
        raise BenchmarkReviewRefused("PRIVATE_ALIGNMENT_REPLAY_REFUSED") from None
    report = json.loads(aligned)
    _require(report["classification"] == "MARKET_UNVERIFIED" and len(report["sessions"]) == 1,
             "PRIVATE_ALIGNMENT_COHORT_CONFLICT")
    session = report["sessions"][0]
    count = len(session["minute_starts_utc"])
    _require(all(count + session["members"][row["symbol"]]["excluded_later_minutes"] == row["completed_1m"]
                 for row in rows), "PRIVATE_ALIGNMENT_COVERAGE_CONFLICT")
    return {
        "status": "P02_PRIVATE_ALIGNMENT_VERIFIED",
        "trading_date": session["trading_date"],
        "common_completed_1m": count,
        "sha256": hashlib.sha256(aligned).hexdigest(),
        "p03_structure_research": {
            "admission": "UNKNOWN",
            "major_macro_event_window": "UNKNOWN",
            "benchmarks": {symbol: session["members"][symbol]["p03_opening_structure"] for symbol in _SYMBOLS},
        },
    }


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


def review_capture(path, *, expected_head, private_capture=None, align_private=False):
    """Cross-check a successful capture's public receipts without giving it trading authority."""
    _require(isinstance(expected_head, str) and re.fullmatch(r"[a-f0-9]{40}", expected_head),
             "EXPECTED_SOURCE_PIN_INVALID")
    _require(not align_private or private_capture is not None, "PRIVATE_ALIGNMENT_REQUIRES_CAPTURE")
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
        has_volume_companion = "volume_companion" in row
        if has_volume_companion:
            commitments[symbol + "-volume-companion.json"] = _commitment(row["volume_companion"])

        status = row.get("status")
        if status == "MEASUREMENT_RECORDED":
            expected_volume_source = "LIVE_STREAM_COMPANION" if has_volume_companion else None
            _require(row.get("quote_volume_source") == expected_volume_source,
                     "BENCHMARK_VOLUME_SOURCE_INVALID")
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

    result = {
        "status": "BENCHMARK_RECEIPTS_VERIFIED",
        "source_head": expected_head,
        "assets": outcomes,
        "private_files_verified": private_capture is not None,
        "approved_dataset": False,
        "ATR_admission": "UNKNOWN",
        "PAPER_READY": False,
    }
    if private_capture is not None:
        if align_private:
            _require(all(row["status"] == "MEASUREMENT_RECORDED" for row in rows),
                     "PRIVATE_ALIGNMENT_REQUIRES_BOTH_MEASUREMENTS")
        retained = _match_retained_files(
            Path(private_capture), commitments,
            retain=tuple(f"{symbol}-offline-input.json" for symbol in _SYMBOLS) if align_private else (),
        )
        if align_private:
            # The configuration resolver can print effective values when
            # replay initializes. Only the bounded review result is shareable.
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result["private_alignment"] = _review_alignment(retained, rows, account_scope_sha256=account["sha256"])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--expected-head", required=True, help="Reviewed source commit for this run.")
    parser.add_argument("--private-capture", type=Path, help="Optional original local private/capture folder.")
    parser.add_argument("--align-private", action="store_true",
                        help="Replay both retained measurements using the original reviewed calendar configuration.")
    args = parser.parse_args(argv)
    try:
        report = review_capture(args.archive, expected_head=args.expected_head, private_capture=args.private_capture,
                                align_private=args.align_private)
    except BenchmarkReviewRefused as exc:
        print(json.dumps({"status": "BENCHMARK_REVIEW_REFUSED", "reason": str(exc), "PAPER_READY": False}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
