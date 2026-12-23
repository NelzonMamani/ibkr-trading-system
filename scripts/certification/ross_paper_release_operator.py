"""Offline planning and bounded invocation of the ordinary Core PAPER runtime."""

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import ntpath
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Timer
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.certification.pr1090_terminal_observation_supervisor import runtime_inventory
from src.config.config_registry import CONFIG_REGISTRY
from src.config.config_resolver import ConfigResolutionError, _cast_env_value
from src.ibkr.evidence_safety import sanitize, write_json
from src.runtime.process_identity import WindowsProcessHandle, read_process_identity

_DURATION_SECONDS = 900
_STATE_FILES = ("ibkr_system.db", "order-id.json", "submission-guard.json")
_CALENDAR_ENVIRONMENT_FIELDS = {
    "holidays": "MARKET_HOLIDAYS",
    "half_days": "MARKET_HALF_DAYS",
    "early_close": "MARKET_EARLY_CLOSE_TIME",
}
_CALENDAR_FIELDS = {"coverage", *_CALENDAR_ENVIRONMENT_FIELDS}


class _ReleaseInputError(RuntimeError):
    """An operator input gate whose fixed code can be included in receipts."""


def _verified_sdk():
    # Source/protobuf attestation precedes every broker import. A retained
    # witness from the isolated SDK cannot authorize the old project interpreter.
    from src.ibkr.sdk_profile import require_supported_sdk

    try:
        return require_supported_sdk()
    except RuntimeError:
        raise RuntimeError("PAPER_RELEASE_SDK_PROFILE_UNVERIFIED") from None


def require_calibrated_sdk(calibration):
    if calibration.get("sdk_distribution") != _verified_sdk():
        raise RuntimeError("PAPER_RELEASE_VOLUME_SDK_MISMATCH")


def _verified_windows_venv_redirector(stack, pid, executable, base_executable):
    try:
        current = read_process_identity(pid)
        parent = read_process_identity(current["parent_pid"])
        if (ntpath.normcase(parent["argv"][0]) != ntpath.normcase(executable)
                or ntpath.normcase(current["argv"][0]) not in {
                    ntpath.normcase(executable), ntpath.normcase(base_executable)}
                or not current["argv"][1:]
                or current["argv"][1:] != parent["argv"][1:]
                or int(parent["creation_token"].removeprefix("windows-filetime:"))
                > int(current["creation_token"].removeprefix("windows-filetime:"))):
            return None
        handle = WindowsProcessHandle(parent["pid"], parent["creation_token"])
        stack.callback(handle.close)
        if handle.poll() is None and ntpath.normcase(handle.image_path()) == ntpath.normcase(executable):
            return handle
    except (OSError, RuntimeError, TypeError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
        pass
    return None


def _require_exclusive_process():
    pid = os.getpid()
    with ExitStack() as stack:
        redirector = None
        if os.name == "nt" and sys.prefix != sys.base_prefix:
            # CPython's Windows venv launcher stays alive with this invocation's
            # argv. Keep its verified process object through the census.
            redirector = _verified_windows_venv_redirector(stack, pid, sys.executable, sys._base_executable)
        owned = (pid,) if redirector is None else (pid, redirector.pid)
        inventory = runtime_inventory(include_controllers=True, owned_pids=owned)
        if (not inventory["completed"] or inventory["runtimes"]
                or (redirector is not None and redirector.poll() is not None)):
            raise _ReleaseInputError("PAPER_RELEASE_EXCLUSIVE_PROCESS_CHECK_FAILED")


def _load_reviewed_calendar(calendar, calendar_sha256):
    if calendar is None or not calendar.is_file():
        raise _ReleaseInputError("PAPER_RELEASE_REVIEWED_CALENDAR_REQUIRED")
    try:
        raw = calendar.read_bytes()
    except OSError:
        raise _ReleaseInputError("PAPER_RELEASE_REVIEWED_CALENDAR_REQUIRED") from None
    if hashlib.sha256(raw).hexdigest() != calendar_sha256:
        raise _ReleaseInputError("PAPER_RELEASE_CALENDAR_HASH_MISMATCH")
    try:
        receipt = json.loads(raw, object_pairs_hook=_unique_json_keys)
        if (type(receipt) is not dict or set(receipt) != _CALENDAR_FIELDS
                or type(receipt["coverage"]) is not dict):
            raise ValueError
        # Parse the exact reviewed overrides before the runtime config can
        # apply defaults or a malformed field can enter either environment.
        for field, key in _CALENDAR_ENVIRONMENT_FIELDS.items():
            value = receipt[field]
            if not isinstance(value, str):
                raise ValueError
            entry = CONFIG_REGISTRY[key]
            _cast_env_value(key, value, entry["type"], entry)
    except (ConfigResolutionError, ValueError, RecursionError):
        raise _ReleaseInputError("PAPER_RELEASE_CALENDAR_FORMAT_INVALID") from None
    return receipt


def _require_state_files(state):
    if state is None or not all((state / name).is_file() for name in _STATE_FILES):
        raise _ReleaseInputError("PAPER_RELEASE_EXISTING_STATE_FILES_REQUIRED")
    database, order_id, submission_guard = (state / name for name in _STATE_FILES)

    # Read the file header directly. Even SQLite's read-only connection can
    # create WAL sidecars. Database recovery remains the storage owner's job.
    database_error = "PAPER_RELEASE_STATE_DATABASE_FORMAT_INVALID"
    try:
        with database.open("rb") as handle:
            header = handle.read(100)
            size = os.fstat(handle.fileno()).st_size
    except OSError:
        raise _ReleaseInputError(database_error) from None
    page_size = int.from_bytes(header[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if (len(header) != 100 or not header.startswith(b"SQLite format 3\x00")
            or not 512 <= page_size <= 65536 or page_size & (page_size - 1) or size < page_size
            or size % page_size or header[21:24] != bytes((64, 32, 32))
            or header[18] not in {1, 2} or header[19] not in {1, 2}):
        raise _ReleaseInputError(database_error)
    # SQLite's in-header page count is authoritative only when nonzero
    # and version-valid-for matches the file change counter. Do not infer
    # a missing main-file page from a newer WAL or an obsolete header.
    pages = int.from_bytes(header[28:32], "big")
    if pages and header[24:28] == header[92:96] and pages > size // page_size:
        raise _ReleaseInputError(database_error)

    order_id_error = "PAPER_RELEASE_ORDER_ID_STATE_INVALID"
    reserved_id = _read_json_object(order_id, order_id_error).get("last_reserved_order_id")
    try:
        # A later reservation advances this value and must fit the native signed 32-bit ID.
        if type(reserved_id) not in {int, str} or not 0 < int(reserved_id) < 2**31 - 1:
            raise ValueError
    except ValueError:
        raise _ReleaseInputError(order_id_error) from None

    guard_error = "PAPER_RELEASE_SUBMISSION_GUARD_STATE_INVALID"
    guard = _read_json_object(submission_guard, guard_error)
    count_key, ids_key = "submitted_count", "client_order_ids"
    count = guard.get(count_key, 0)
    ids = guard.get(ids_key, [])
    if (not ({count_key, ids_key} & guard.keys()) or type(count) is not int or count < 0
            or not isinstance(ids, list) or any(not isinstance(value, str) or not value.strip() for value in ids)):
        raise _ReleaseInputError(guard_error)


def _unique_json_keys(pairs):
    payload = dict(pairs)
    if len(payload) != len(pairs):
        raise ValueError
    return payload


def _read_json_object(path, reason):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_keys)
    except (OSError, ValueError, RecursionError):
        raise _ReleaseInputError(reason) from None
    if not isinstance(payload, dict):
        raise _ReleaseInputError(reason)
    return payload


def _shutdown_committed(core, evidence):
    from src.ibkr.shutdown_evidence import SHUTDOWN_SCHEMA, ShutdownEvidence

    proof = getattr(core, "shutdown_evidence", None)
    if not isinstance(proof, ShutdownEvidence) or any(row.get("mode") == "PANIC" for row in proof.events):
        return False
    terminal = ("SHUTDOWN_COMPLETE", "TERMINAL_FLUSHED")
    markers = [row for row in proof.events if row.get("event") in terminal]
    if (tuple(row["event"] for row in markers) != terminal
            or any(row.get("completed") is not True for row in markers)):
        return False
    try:
        committed = _read_json_object(evidence / "shutdown_evidence.json", "PAPER_RELEASE_SHUTDOWN_INCOMPLETE")
    except _ReleaseInputError:
        return False
    if (committed.get("schema") != SHUTDOWN_SCHEMA
            or type(committed.get("pid")) is not int or committed["pid"] != os.getpid()):
        return False
    # Keep JSON's distinction between boolean markers and numeric values.
    published = [committed.get("events"), committed.get("hooks")]
    expected = sanitize([proof.events, proof.hooks])
    return json.dumps(published, sort_keys=True) == json.dumps(expected, sort_keys=True, default=str)


def _opening_envelope(start_time, read_window):
    start = read_window(start_time)
    end = read_window(start_time + timedelta(seconds=_DURATION_SECONDS + 360))
    if (start is None or end is None or start.phase != "RTH_OPEN" or end.phase != "RTH_OPEN"
            or start.fingerprint != end.fingerprint):
        raise _ReleaseInputError("PAPER_RELEASE_REVIEWED_OPENING_ENVELOPE_REQUIRED")
    return start


def _calendar_environment(receipt):
    return {
        "MARKET_SESSION_COVERAGE": json.dumps(receipt["coverage"], separators=(",", ":")),
        **{key: receipt[field] for field, key in _CALENDAR_ENVIRONMENT_FIELDS.items()},
    }


def _plan_opening_envelope(stamp, receipt):
    # The calendar owner consumes environment settings. Isolate the planned
    # date from the current process and keep the reviewed owner byte-identical.
    program = """
import contextlib, io, json, os, sys
from datetime import datetime

def offline(event, args):
    if event.startswith('socket.') or event in {'subprocess.Popen', 'os.system',
            'os.exec', 'os.posix_spawn', 'os.mkdir', 'os.remove', 'os.rename'}:
        raise PermissionError('offline calendar planner')
    if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
        raise PermissionError('offline calendar planner')

sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
with contextlib.redirect_stdout(io.StringIO()):
    from scripts.certification.ross_paper_release_operator import _opening_envelope, _ReleaseInputError
    from src.market_data.session_pct_change import covered_opening_window
    try:
        window = _opening_envelope(datetime.fromisoformat(sys.argv[2]), covered_opening_window)
    except _ReleaseInputError:
        window = None
print(json.dumps({'close': window.current_close.isoformat(), 'date': window.target_session} if window else None))
"""
    env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
    env.update(_calendar_environment(receipt))
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(ROOT), stamp.isoformat()],
                                capture_output=True, text=True, env=env, timeout=20, check=True)
        payload = json.loads(result.stdout)
        if payload is not None:
            return SimpleNamespace(current_close=datetime.fromisoformat(payload["close"]), target_session=payload["date"])
    except (OSError, TypeError, ValueError, KeyError, subprocess.SubprocessError):
        raise RuntimeError("PAPER_RELEASE_CALENDAR_PLAN_UNAVAILABLE") from None
    raise RuntimeError("PAPER_RELEASE_REVIEWED_OPENING_ENVELOPE_REQUIRED")


def _planned_start(value, now):
    if value is None:
        raise RuntimeError("PAPER_RELEASE_PLANNED_START_REQUIRED")
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None and stamp >= now:
            return stamp
    except ValueError:
        pass
    raise RuntimeError("PAPER_RELEASE_PLANNED_START_INVALID")


def _check_only(state, calendar, calendar_sha256, witness, planned_start):
    """Collect all local checks without enabling PAPER or writing any files."""
    from src.core.capital_management_authority import PaperEntryFeeCeiling
    from src.core.paper_release import ExternalPaperInventory
    from src.ibkr.volume_calibration import load_paper_volume_calibration

    checks = {}

    def check(name, action, passed):
        try:
            result = action()
        except (OSError, RuntimeError, TypeError, ValueError, OverflowError) as exc:
            reason = str(exc)
            checks[name] = (reason if isinstance(exc, RuntimeError)
                            and re.fullmatch(r"PAPER_RELEASE_[A-Z0-9_]+", reason)
                            else "PAPER_RELEASE_LOCAL_INPUT_INVALID")
            return None
        checks[name] = passed
        return result

    now = datetime.now(timezone.utc)
    account = os.environ.get("ROSS_PAPER_EXPECTED_ACCOUNT", "")
    account_valid = re.fullmatch(r"DUK?[0-9]+", account) is not None
    checks["account_format"] = ("PRESENT" if account_valid else "PAPER_RELEASE_EXPECTED_ACCOUNT_REQUIRED")
    check("process_inventory", _require_exclusive_process, "CLEAR_AT_CHECK_TIME")
    check("state_files", lambda: _require_state_files(state), "LOCAL_FORMAT_VERIFIED")
    sdk = check("sdk", _verified_sdk, "VERIFIED")
    receipt = check("calendar", lambda: _load_reviewed_calendar(calendar, calendar_sha256),
                    "HASH_AND_FORMAT_VERIFIED")

    def read_window():
        stamp = _planned_start(planned_start, now)
        if receipt is None:
            raise RuntimeError("PAPER_RELEASE_REVIEWED_CALENDAR_REQUIRED")
        return _plan_opening_envelope(stamp, receipt)

    window = check("opening_envelope", read_window, "VERIFIED_FOR_PLAN")

    fee_path = state / "entry-fee-ceiling.json" if state is not None else None

    def read_fee():
        if fee_path is not None and fee_path.is_file() and not account_valid:
            raise RuntimeError("PAPER_RELEASE_EXPECTED_ACCOUNT_REQUIRED")
        fee = PaperEntryFeeCeiling.load(fee_path, expected_account=account, now=now)
        if window is not None:
            fee.require_rth_close(window.current_close)

    check("entry_fee", read_fee, "VALID_THROUGH_PLANNED_CLOSE" if window is not None else "VALID_AT_CHECK_TIME")

    inventory_path = state / "external-positions.json" if state is not None else None
    external = check("external_positions", lambda: ExternalPaperInventory.load(
        inventory_path, expected_account=account, optional=True), "REVIEWED_FILE_VALID")
    if external is None and checks["external_positions"] == "REVIEWED_FILE_VALID":
        checks["external_positions"] = "FLAT_START_REQUIRED"

    def read_volume():
        witness_path = witness if witness is not None else state / "volume-witness.json" if state is not None else None
        if witness_path is None:
            raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED")
        calibration = load_paper_volume_calibration(witness_path, now=now)
        if sdk is None:
            raise RuntimeError("PAPER_RELEASE_SDK_PROFILE_UNVERIFIED")
        if calibration["sdk_distribution"] != sdk:
            raise RuntimeError("PAPER_RELEASE_VOLUME_SDK_MISMATCH")
        if window is not None and calibration["trading_date"].isoformat() != window.target_session:
            raise RuntimeError("PAPER_RELEASE_VOLUME_PLANNED_DATE_MISMATCH")

    check("current_volume_witness", read_volume, "VERIFIED_FOR_PLAN" if window is not None else "VERIFIED_AT_CHECK_TIME")
    blockers = [name for name, result in checks.items() if result.startswith("PAPER_RELEASE_")]
    return {
        "status": "PAPER_RELEASE_OFFLINE_PREFLIGHT_BLOCKED" if blockers else "PAPER_RELEASE_OFFLINE_PREFLIGHT_COMPLETE",
        "checks": checks,
        "blocked_checks": blockers,
        "native_acceptance": "PENDING",
        "paper_ready": False,
    }


def run(state, evidence, calendar, calendar_sha256, witness=None):
    from src.core.capital_management_authority import PaperEntryFeeCeiling
    from src.core.paper_release import ExternalPaperInventory
    from src.ibkr.volume_calibration import load_paper_volume_calibration
    from src.market_data.session_pct_change import covered_opening_window

    try:
        _require_exclusive_process()
        receipt = _load_reviewed_calendar(calendar, calendar_sha256)
        _require_state_files(state)
    except _ReleaseInputError as exc:
        return str(exc), 2
    witness = witness if witness is not None else state / "volume-witness.json"
    if not witness.is_file():
        return "PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED", 2
    fee_ceiling = state / "entry-fee-ceiling.json"
    if not fee_ceiling.is_file():
        return "PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED", 2
    account = os.environ.get("ROSS_PAPER_EXPECTED_ACCOUNT")
    inventory_path = state / "external-positions.json"
    external_inventory = ExternalPaperInventory.load(inventory_path, optional=True, expected_account=account)
    now = datetime.now(timezone.utc)
    calibration = load_paper_volume_calibration(witness, now=now)
    require_calibrated_sdk(calibration)
    fee_terms = PaperEntryFeeCeiling.load(fee_ceiling, expected_account=account, now=now)

    # Apply only the controlled PAPER profile and the explicit calendar receipt.
    env_keys = {name for item in CONFIG_REGISTRY.values() for name in item["env"]}
    for key in tuple(os.environ):
        if (key in env_keys or key.startswith(("PR1090_", "ROSS_", "DEV_", "FORCE_", "IBKR_"))
                or key in {"SESSION_OVERRIDE", "MARKET_SESSION_OVERRIDE", "FLATTEN_ON_STARTUP"}):
            if key not in {"ROSS_PAPER_EXPECTED_ACCOUNT", "ROSS_PAPER_EXCLUSIVE_START_ATTESTED"}:
                del os.environ[key]
    os.environ.update(
        RUN_MODE="PAPER", EXECUTION_ENABLED="true", RISK_PROFILE="MICRO",
        IBKR_HOST="127.0.0.1", IBKR_PORT="7497", IBKR_CLIENT_ID="71",
        IBKR_PAPER_HOST="127.0.0.1", IBKR_PAPER_PORT="7497",
        IBKR_READONLY_ENABLED="false", IBKR_API_WRITE_ALLOWED="true",
        IBKR_ORDER_SUBMISSION_ENABLED="true", IBKR_ORDER_TRANSLATION_ENABLED="true",
        IBKR_MARKET_DATA_TYPE="LIVE", IBKR_FALLBACK_ENABLED="false",
        SCANNER_DATA_SOURCE="IBKR", ROSS_PAPER_RELEASE_ENABLED="1",
        ROSS_TWS_VOLUME_COMPARATOR_PATH=str(witness),
        ROSS_TWS_VOLUME_CALIBRATION_SHA256=calibration["calibration_id"],
        ROSS_PAPER_ENTRY_FEE_CEILING_PATH=str(fee_ceiling),
        ROSS_PAPER_ENTRY_FEE_CEILING_SHA256=fee_terms.receipt_sha256,
        ROSS_PAPER_RECORD_DIR=str(evidence),
        DECISION_TRACE_PATH=str(evidence / "decision-trace.jsonl"),
        TRACE_LOG_DIR=str(evidence / "trace"),
        STATISTICAL_INTRADAY_MOMENTUM_STRATEGY_ENABLED="false",
        MEAN_REVERSION_STRATEGY_ENABLED="false",
        FORCE_CLEAN_START="false", FLATTEN_ON_STARTUP="false",
        FORCE_EXECUTION_ON_TRADE_READY="false", FORCE_RISK_APPROVAL_FOR_TRADE_READY="false",
        PERSISTENCE_SQLITE_PATH=str(state / "ibkr_system.db"),
        IBKR_ORDER_ID_STATE_PATH=str(state / "order-id.json"),
        IBKR_GUARD_PERSIST_PATH=str(state / "submission-guard.json"),
        PR1090_STOP_FILE=str(evidence / "stop"),
        PR1090_EVIDENCE_DIR=str(evidence),
        **_calendar_environment(receipt),
    )
    if external_inventory is not None:
        os.environ["ROSS_PAPER_EXTERNAL_INVENTORY_PATH"] = str(inventory_path)
        os.environ["ROSS_PAPER_EXTERNAL_INVENTORY_SHA256"] = external_inventory.receipt_sha256
    try:
        start = _opening_envelope(now, covered_opening_window)
    except _ReleaseInputError as exc:
        return str(exc), 2
    fee_terms.require_rth_close(start.current_close)

    from src.main import main

    stop = Timer(_DURATION_SECONDS, lambda: (evidence / "stop").touch())
    sys.argv = ["src.main", "--mode", "PAPER", "--strategy", "ross_momentum"]
    from src.core.ross_paper_journal import supervised_recording
    with supervised_recording(evidence) as journal:
        stop.start()
        try:
            core = main()
        finally:
            stop.cancel()
            stop.join()
    release = getattr(core, "_paper_release", None)
    if release is None:
        return "PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2
    if core.execution_engine._native_quarantined or (
            core.execution_engine._native_orders and not release.attempted):
        return "PAPER_RELEASE_NATIVE_STATE_REQUIRES_LOCAL_REVIEW", 2
    if not _shutdown_committed(core, evidence):
        return "PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2
    # Only run offline comparisons after broker shutdown has been verified.
    if journal.failed:
        return "PAPER_RELEASE_RECORDING_INCOMPLETE", 2
    try:
        from tools.ross.paper_experiments import publish
        publish(journal.path)
    except Exception:
        return "PAPER_RELEASE_EXPERIMENT_REVIEW_REQUIRED", 2
    if release.attempted:
        return "PAPER_RELEASE_ENTRY_ATTEMPT_REQUIRES_LOCAL_REVIEW", 0
    gate = release.last_gate
    # Only fixed gate tokens may leave the private log.
    if isinstance(gate, str) and re.fullmatch(
            r"(?:INSUFFICIENT_CAPITAL|(?:PAPER_RELEASE_|PAPER_CAPITAL_|ROSS_|POSITION_TRUTH_|"
            r"CAPITAL_|DAILY_RISK_|AUTONOMOUS_RECOVERY_)[A-Z0-9_]+)", gate):
        return "PAPER_RELEASE_NO_TRADE__" + gate, 2
    return "PAPER_RELEASE_NO_TRADE", 0


def cli():
    if len(sys.argv) > 1 and sys.argv[1] == "--check-only":
        parser = argparse.ArgumentParser(description="Check private Ross PAPER inputs offline.",
                                         allow_abbrev=False, exit_on_error=False)
        parser.add_argument("--state", type=Path)
        parser.add_argument("--calendar", type=Path)
        parser.add_argument("--calendar-sha256")
        parser.add_argument("--witness", type=Path)
        parser.add_argument("--planned-start")
        status = "PAPER_RELEASE_OFFLINE_PREFLIGHT_ARGUMENTS_INVALID"
        try:
            args, extra = parser.parse_known_args(sys.argv[2:])
            if extra:
                raise ValueError
            status = "PAPER_RELEASE_OFFLINE_PREFLIGHT_UNAVAILABLE"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                report = _check_only(args.state, args.calendar, args.calendar_sha256, args.witness, args.planned_start)
        except Exception:
            print(json.dumps({"status": status,
                              "native_acceptance": "PENDING", "paper_ready": False}, separators=(",", ":")))
            return 2
        print(json.dumps(report, separators=(",", ":")))
        return 2 if report["blocked_checks"] else 0

    state, evidence, calendar = map(Path, sys.argv[1:4])
    calendar_sha256 = sys.argv[4]
    witness = Path(sys.argv[5]) if len(sys.argv) == 6 else None
    reason, status = "PAPER_RELEASE_LOCAL_RUNTIME_ERROR", 2
    try:
        reason, status = run(state, evidence, calendar, calendar_sha256, witness)
    except RuntimeError as exc:
        if re.fullmatch(r"PAPER_RELEASE_[A-Z0-9_]+", str(exc)):
            reason = str(exc)
        raise
    finally:
        write_json(evidence / "sanitized-result.json", {"status": reason, "paper_ready": False})
    return status


if __name__ == "__main__":
    raise SystemExit(cli())
