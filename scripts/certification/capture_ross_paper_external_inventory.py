"""Capture a local candidate for review using only a scoped Paper observation.

Use the verified IBKR SDK Python with -I -B and set ROSS_PAPER_EXPECTED_ACCOUNT
to the confirmed simulated account. Review external-positions.candidate.json
locally before naming any approved copy external-positions.json.
"""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

CANDIDATE_NAME = "external-positions.candidate.json"


class CaptureRefusal(RuntimeError):
    """A fixed, shareable status with no account or order details."""


def _observe(observer, expected_account):
    from src.config.runtime_config import RunMode, get_ibkr_snapshot_max_age_seconds
    from src.core.paper_release import EXTERNAL_PAPER_INVENTORY_SCHEMA, ExternalPaperInventory
    from src.execution.position_truth import PositionTruthConfig, collect_broker_position_snapshot

    scope = observer._order_observer_scope(expected_account)
    if scope is None:
        raise CaptureRefusal("PAPER_EXTERNAL_ACCOUNT_UNVERIFIED")

    def position_read():
        started = datetime.now(timezone.utc)
        snapshot = collect_broker_position_snapshot(observer, as_of=started,
            config=PositionTruthConfig(broker_required=True, run_mode=RunMode.READ_ONLY))
        if (snapshot.status != "COMPLETE" or snapshot.completed_at < started
                or snapshot.account != expected_account or snapshot.scope_identity != scope):
            raise CaptureRefusal("PAPER_EXTERNAL_POSITIONS_UNVERIFIED")
        return snapshot

    first = position_read()
    started = datetime.now(timezone.utc)
    orders = observer.account_open_order_snapshot(expected_account=expected_account)
    if (orders.status != "COMPLETE" or orders.completed_at is None or orders.completed_at < started
            or orders.account != expected_account or orders.scope_identity != scope):
        raise CaptureRefusal("PAPER_EXTERNAL_ORDERS_UNVERIFIED")
    summary = {"positions": len(first), "working_orders": len(orders.rows)}
    if orders.rows:
        return {"status": "PAPER_EXTERNAL_WORKING_ORDERS_PRESENT", **summary}, None

    last = position_read()
    now = datetime.now(timezone.utc)
    max_age = get_ibkr_snapshot_max_age_seconds()
    if (observer._order_observer_scope(expected_account) != scope
            or any(not 0 <= (now - stamp).total_seconds() <= max_age
                   for stamp in (first.completed_at, orders.completed_at, last.completed_at))):
        raise CaptureRefusal("PAPER_EXTERNAL_OBSERVATION_STALE_OR_UNSCOPED")

    def rows(snapshot):
        return [{"con_id": position.con_id, "quantity": format(Decimal(str(position.quantity)), "f")}
                for _, position in sorted(snapshot.items())]

    latest_rows = rows(last)
    if latest_rows != rows(first):
        raise CaptureRefusal("PAPER_EXTERNAL_POSITIONS_CHANGED")
    if not latest_rows:
        return {"status": "PAPER_EXTERNAL_ACCOUNT_FLAT", **summary}, None
    candidate = {"schema": EXTERNAL_PAPER_INVENTORY_SCHEMA, "account": expected_account,
                 "positions": latest_rows}
    try:
        ExternalPaperInventory.from_receipt(candidate, expected_account=expected_account)
    except RuntimeError:
        raise CaptureRefusal("PAPER_EXTERNAL_INVENTORY_NOT_ELIGIBLE") from None
    return {"status": "PAPER_EXTERNAL_CANDIDATE_SAVED", **summary}, candidate


def _capture(expected_account):
    from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION, require_supported_sdk

    try:
        supported = require_supported_sdk() == OFFICIAL_SDK_VERSION
    except RuntimeError:
        supported = False
    if not supported:
        raise CaptureRefusal("PAPER_EXTERNAL_SDK_UNVERIFIED")

    with TemporaryDirectory(prefix="ross-paper-external-") as temporary:
        os.environ.update(RUN_MODE="READ_ONLY", FORCE_RUN_MODE="READ_ONLY",
            RUN_MODE_EFFECTIVE="READ_ONLY", EXECUTION_ENABLED="false",
            EXECUTION_ENABLED_EFFECTIVE="false", IBKR_READONLY_ENABLED="true",
            IBKR_ORDER_SUBMISSION_ENABLED="false", IBKR_API_WRITE_ALLOWED="false",
            IBKR_KILL_SWITCH="true", ROSS_PAPER_RELEASE_ENABLED="0",
            IBKR_ORDER_ID_STATE_PATH=str(Path(temporary, "order-id.json")),
            IBKR_GUARD_PERSIST_PATH=str(Path(temporary, "guard.json")))
        from src.adapters.brokers.ibkr.open_order_observer import AccountOpenOrderObserver
        from src.core.acquisition import wait_event
        from src.ibkr.mutation_audit import require_zero_attempts, snapshot

        observer = AccountOpenOrderObserver("127.0.0.1", 7497, 73, 8)
        try:
            try:
                observer.connect()
            except (OSError, RuntimeError):
                raise CaptureRefusal("PAPER_EXTERNAL_CONNECTION_UNAVAILABLE") from None
            if not wait_event(observer._managed_accounts_event, observer.snapshot_timeout_seconds):
                raise CaptureRefusal("PAPER_EXTERNAL_ACCOUNT_UNVERIFIED")
            result = _observe(observer, expected_account)
        finally:
            observer.disconnect()
            if observer.is_connected() or (observer._thread is not None and observer._thread.is_alive()):
                raise CaptureRefusal("PAPER_EXTERNAL_DISCONNECT_UNVERIFIED")
            try:
                require_zero_attempts(snapshot())
            except RuntimeError:
                raise CaptureRefusal("PAPER_EXTERNAL_MUTATION_AUDIT_UNVERIFIED") from None
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", type=Path, required=True,
        help="Existing folder outside the checkout for the candidate file. Existing files are preserved.")
    args = parser.parse_args(argv)
    expected_account = os.environ.get("ROSS_PAPER_EXPECTED_ACCOUNT", "")
    status = "PAPER_EXTERNAL_CAPTURE_UNVERIFIED"
    try:
        if re.fullmatch(r"DUK?[0-9]+", expected_account) is None:
            raise CaptureRefusal("PAPER_EXTERNAL_EXPECTED_ACCOUNT_REQUIRED")
        directory = args.private_dir.resolve()
        if not directory.is_dir() or directory == ROOT or ROOT in directory.parents:
            raise CaptureRefusal("PAPER_EXTERNAL_PRIVATE_DIRECTORY_REQUIRED")
        target = directory / CANDIDATE_NAME
        if target.exists() or target.is_symlink():
            raise CaptureRefusal("PAPER_EXTERNAL_CANDIDATE_EXISTS")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            report, candidate = _capture(expected_account)
        if candidate is not None:
            from src.core.paper_release import EXTERNAL_PAPER_INVENTORY_MAX_CHARS

            contents = json.dumps(candidate, indent=2) + "\n"
            if len(contents) > EXTERNAL_PAPER_INVENTORY_MAX_CHARS:
                raise CaptureRefusal("PAPER_EXTERNAL_INVENTORY_NOT_ELIGIBLE")
            # Publish the completed private file without replacing another
            # observer's candidate if both finish at the same time.
            staged = None
            published = False
            try:
                with NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="\n", dir=directory,
                    prefix=".ross-paper-inventory-", delete=False,
                ) as output:
                    staged = Path(output.name)
                    output.write(contents)
                if os.name == "nt":
                    os.rename(staged, target)  # Windows rename refuses an existing destination.
                    staged = None
                else:
                    os.link(staged, target)
                published = True
            except FileExistsError:
                raise CaptureRefusal("PAPER_EXTERNAL_CANDIDATE_EXISTS") from None
            except OSError:
                raise CaptureRefusal("PAPER_EXTERNAL_CANDIDATE_WRITE_FAILED") from None
            finally:
                if staged is not None:
                    try:
                        staged.unlink(missing_ok=True)
                    except OSError:
                        # Keep the destination untouched. It may already be
                        # under review or belong to another observer.
                        cleanup_status = (
                            "PAPER_EXTERNAL_CANDIDATE_PUBLISHED_CLEANUP_FAILED"
                            if published else "PAPER_EXTERNAL_CANDIDATE_CLEANUP_FAILED"
                        )
                        raise CaptureRefusal(cleanup_status) from None
        print(json.dumps(report, separators=(",", ":")))
        return 0 if report["status"] in {"PAPER_EXTERNAL_CANDIDATE_SAVED", "PAPER_EXTERNAL_ACCOUNT_FLAT"} else 2
    except CaptureRefusal as exc:
        status = str(exc)
    except Exception:
        # Library paths, raw callbacks and account details belong on the laptop.
        pass
    print(json.dumps({"status": status}, separators=(",", ":")))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
