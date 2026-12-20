"""Offline durability and cross-process bounds for historical-data admission."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from src.ibkr import historical_pacing as pacing
from src.ibkr.historical_pacing import HistoricalPacingOwner


pytestmark = pytest.mark.real_historical_pacing


def trusted_ledger(path: Path, now: float) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE pacing_meta (id INTEGER PRIMARY KEY, "
                           "schema_version INTEGER NOT NULL, saved_at REAL NOT NULL, "
                           "quarantine_until REAL)")
        connection.execute("CREATE TABLE pacing_reservations (at REAL NOT NULL, "
                           "identical_hash TEXT NOT NULL, burst_hash TEXT NOT NULL, "
                           "weight INTEGER NOT NULL)")
        connection.execute("CREATE TABLE historical_active (token TEXT PRIMARY KEY, "
                           "created_at REAL NOT NULL, expires_at REAL NOT NULL)")
        connection.execute("INSERT INTO pacing_meta VALUES(1,1,?,NULL)", (now,))


def digests(index=1):
    return (
        HistoricalPacingOwner.digest(("identical", index)),
        HistoricalPacingOwner.digest(("burst", index)),
    )


def pacing_tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as connection:
        return {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }


def test_first_initialization_creates_complete_schema_before_quarantine(tmp_path):
    path = tmp_path / "first.sqlite3"
    wall = [100.0]
    owner = HistoricalPacingOwner(path, clock=lambda: wall[0], monotonic=lambda: 1.0)
    identical, burst = digests()

    assert not path.exists()
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "STARTUP_QUARANTINE_10_MINUTES"
    assert pacing_tables(path) == {
        "pacing_meta", "pacing_reservations", "historical_active",
    }
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT id,schema_version,saved_at,quarantine_until FROM pacing_meta"
        ).fetchall() == [(1, 1, 100.0, 700.0)]


@pytest.mark.skipif(
    not pacing._POSIX_STORAGE_PERMISSIONS,
    reason="POSIX owner-only mode enforcement",
)
def test_posix_storage_requires_private_directory_and_repairs_file(tmp_path):
    directory = tmp_path / "private-state"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    path = directory / "pacing.sqlite3"
    trusted_ledger(path, 100.0)
    path.chmod(0o666)
    identical, burst = digests()

    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) is None
    assert directory.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(
    not pacing._POSIX_STORAGE_PERMISSIONS,
    reason="POSIX owner-only mode enforcement",
)
def test_posix_explicit_shared_directory_fails_without_repermissioning(tmp_path):
    directory = tmp_path / "shared-state"
    directory.mkdir(mode=0o777)
    directory.chmod(0o777)
    path = directory / "pacing.sqlite3"
    identical, burst = digests()

    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"
    assert directory.stat().st_mode & 0o777 == 0o777
    assert not path.exists()


@pytest.mark.skipif(
    not pacing._POSIX_STORAGE_PERMISSIONS,
    reason="POSIX owner-only mode enforcement",
)
def test_posix_default_dedicated_directory_is_repaired(tmp_path, monkeypatch):
    base = tmp_path / "local-state"
    directory = base / "ibkr-trading-system"
    directory.mkdir(parents=True, mode=0o777)
    directory.chmod(0o777)
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    monkeypatch.delenv("IBKR_HISTORICAL_PACING_STATE_PATH", raising=False)
    identical, burst = digests()

    owner = HistoricalPacingOwner(
        clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "STARTUP_QUARANTINE_10_MINUTES"
    assert owner.path == directory / "historical-pacing.sqlite3"
    assert directory.stat().st_mode & 0o777 == 0o700
    assert owner.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(
    not pacing._POSIX_STORAGE_PERMISSIONS,
    reason="POSIX owner-only mode enforcement",
)
@pytest.mark.parametrize("denied_mode", (0o700, 0o600))
def test_posix_permission_hardening_failure_refuses_pacing_state(
    tmp_path, monkeypatch, denied_mode,
):
    path = tmp_path / f"deny-{denied_mode:o}" / "pacing.sqlite3"
    identical, burst = digests()
    real_fchmod = pacing.os.fchmod

    def reject_selected_mode(descriptor, mode):
        if mode == denied_mode:
            raise PermissionError("synthetic permission refusal")
        real_fchmod(descriptor, mode)

    monkeypatch.setattr(pacing.os, "fchmod", reject_selected_mode)
    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"


@pytest.mark.skipif(
    not pacing._POSIX_STORAGE_PERMISSIONS,
    reason="POSIX owner-only mode enforcement",
)
def test_posix_unchanged_insecure_mode_refuses_pacing_state(tmp_path, monkeypatch):
    directory = tmp_path / "unchanged-mode"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    path = directory / "pacing.sqlite3"
    trusted_ledger(path, 100.0)
    path.chmod(0o666)
    identical, burst = digests()

    monkeypatch.setattr(pacing.os, "fchmod", lambda _descriptor, _mode: None)
    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"
    assert path.stat().st_mode & 0o777 == 0o666


def test_non_posix_storage_uses_native_platform_security(tmp_path, monkeypatch):
    path = tmp_path / "native-security" / "pacing.sqlite3"
    identical, burst = digests()
    monkeypatch.setattr(pacing, "_POSIX_STORAGE_PERMISSIONS", False)

    def unexpected_posix_permission_call(*_args, **_kwargs):
        raise AssertionError("POSIX permission primitive used on non-POSIX storage")

    monkeypatch.setattr(
        pacing.os, "fchmod", unexpected_posix_permission_call, raising=False,
    )
    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "STARTUP_QUARANTINE_10_MINUTES"
    assert pacing_tables(path) == {
        "pacing_meta", "pacing_reservations", "historical_active",
    }


@pytest.mark.parametrize(
    "missing_table",
    ("pacing_meta", "pacing_reservations", "historical_active"),
)
def test_initialized_ledger_missing_required_table_is_not_reconstructed(
    tmp_path, missing_table,
):
    path = tmp_path / f"missing-{missing_table}.sqlite3"
    trusted_ledger(path, 100.0)
    identical, burst = digests()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO pacing_reservations VALUES(?,?,?,?)",
            (99.0, identical, burst, 1),
        )
        connection.execute(
            "INSERT INTO historical_active VALUES(?,?,?)",
            ("retained-lease", 99.0, 110.0),
        )
        connection.execute(f"DROP TABLE {missing_table}")
    tables_before = pacing_tables(path)

    restarted = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: 1.0,
    )
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"
    assert pacing_tables(path) == tables_before
    assert missing_table not in pacing_tables(path)


def test_missing_state_quarantines_all_restarts_for_ten_minutes(tmp_path):
    path = tmp_path / "missing.sqlite3"
    wall = [100.0]
    monotonic = [20.0]
    first = HistoricalPacingOwner(
        path, clock=lambda: wall[0], monotonic=lambda: monotonic[0],
    )
    identical, burst = digests()
    assert first.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=21.0,
    ) == "STARTUP_QUARANTINE_10_MINUTES"

    restarted = HistoricalPacingOwner(
        path, clock=lambda: wall[0], monotonic=lambda: monotonic[0],
    )
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=21.0,
    ) == "STARTUP_QUARANTINE_10_MINUTES"
    wall[0] = 700.0
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=21.0,
    ) is None


def test_restart_preserves_identical_and_weighted_pacing_boundaries(tmp_path):
    path = tmp_path / "restart.sqlite3"
    wall = [1_000.0]
    monotonic = [10.0]
    trusted_ledger(path, wall[0])
    owner = HistoricalPacingOwner(
        path, clock=lambda: wall[0], monotonic=lambda: monotonic[0],
    )
    identical, burst = digests()
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=2, deadline=11.0,
    ) is None

    restarted = HistoricalPacingOwner(
        path, clock=lambda: wall[0], monotonic=lambda: monotonic[0],
    )
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=2, deadline=11.0,
    ) == "IDENTICAL_15_SECONDS"
    for index in (2, 3):
        other_identical, _ = digests(index)
        expected = None if index == 2 else "SAME_CONTRACT_TICK_TYPE_2_SECONDS"
        assert restarted.reserve(
            identical_hash=other_identical, burst_hash=burst,
            weight=2, deadline=11.0,
        ) == expected
    wall[0] += 15.0
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=2, deadline=11.0,
    ) is None


def test_restart_preserves_global_bid_ask_weight_until_exact_ten_minutes(tmp_path):
    path = tmp_path / "global.sqlite3"
    wall = [2_000.0]
    trusted_ledger(path, wall[0])
    owner = HistoricalPacingOwner(path, clock=lambda: wall[0])
    for index in range(30):
        identical, burst = digests(index)
        assert owner.reserve(
            identical_hash=identical, burst_hash=burst, weight=2,
            deadline=time.monotonic() + 1.0,
        ) is None

    restarted = HistoricalPacingOwner(path, clock=lambda: wall[0])
    identical, burst = digests(100)
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=1,
        deadline=time.monotonic() + 1.0,
    ) == "GLOBAL_60_PER_10_MINUTES"
    wall[0] += 600.0
    assert restarted.reserve(
        identical_hash=identical, burst_hash=burst, weight=1,
        deadline=time.monotonic() + 1.0,
    ) is None


def test_corrupt_locked_and_future_state_fail_closed(tmp_path):
    identical, burst = digests()

    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")
    owner = HistoricalPacingOwner(corrupt, clock=lambda: 100.0, monotonic=lambda: 1.0)
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"

    future = tmp_path / "future.sqlite3"
    trusted_ledger(future, 101.0)
    owner = HistoricalPacingOwner(future, clock=lambda: 100.0, monotonic=lambda: 1.0)
    assert owner.acquire_active("future", deadline=2.0) == "PACING_STATE_UNAVAILABLE"

    locked = tmp_path / "locked.sqlite3"
    trusted_ledger(locked, time.time())
    blocker = sqlite3.connect(locked, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        owner = HistoricalPacingOwner(locked)
        started = time.monotonic()
        assert owner.reserve(
            identical_hash=identical, burst_hash=burst, weight=1,
            deadline=time.monotonic() + 1.0,
        ) == "PACING_STATE_UNAVAILABLE"
        assert time.monotonic() - started < 0.25
    finally:
        blocker.rollback()
        blocker.close()


def test_deadline_exhaustion_never_commits_reservation_or_active_lease(tmp_path):
    path = tmp_path / "deadline.sqlite3"
    trusted_ledger(path, 100.0)
    identical, burst = digests()
    ticks = iter((0.0, 2.0))
    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: next(ticks),
    )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=1.0,
    ) == "PACING_STATE_UNAVAILABLE"

    ticks = iter((0.0, 2.0))
    owner = HistoricalPacingOwner(
        path, clock=lambda: 100.0, monotonic=lambda: next(ticks),
    )
    assert owner.acquire_active("late", deadline=1.0) == "PACING_STATE_UNAVAILABLE"
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM pacing_reservations").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM historical_active").fetchone()[0] == 0


def test_future_reservation_and_malformed_rows_fail_closed(tmp_path):
    path = tmp_path / "rows.sqlite3"
    trusted_ledger(path, 100.0)
    identical, burst = digests()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO pacing_reservations VALUES(?,?,?,?)",
            (101.0, identical, burst, 1),
        )
    owner = HistoricalPacingOwner(path, clock=lambda: 100.0, monotonic=lambda: 1.0)
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"

    with sqlite3.connect(path) as connection:
        connection.execute("DELETE FROM pacing_reservations")
        connection.execute(
            "INSERT INTO pacing_reservations VALUES(?,?,?,?)",
            (99.0, "not-a-hash", burst, 1),
        )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"


def test_unknown_metadata_and_impossible_quarantine_fail_closed(tmp_path):
    identical, burst = digests()
    path = tmp_path / "metadata.sqlite3"
    trusted_ledger(path, 100.0)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO pacing_meta VALUES(2,1,100,NULL)")
    owner = HistoricalPacingOwner(path, clock=lambda: 100.0, monotonic=lambda: 1.0)
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"

    with sqlite3.connect(path) as connection:
        connection.execute("DELETE FROM pacing_meta WHERE id=2")
        connection.execute(
            "UPDATE pacing_meta SET quarantine_until=? WHERE id=1", (701.0,),
        )
    assert owner.reserve(
        identical_hash=identical, burst_hash=burst, weight=1, deadline=2.0,
    ) == "PACING_STATE_UNAVAILABLE"


def test_active_leases_survive_restart_and_expire_at_original_deadline(tmp_path):
    path = tmp_path / "active.sqlite3"
    wall = [500.0]
    monotonic = [20.0]
    trusted_ledger(path, wall[0])
    first = HistoricalPacingOwner(
        path, clock=lambda: wall[0], monotonic=lambda: monotonic[0],
    )
    assert first.acquire_active("crashed-owner", deadline=25.0) is None

    restarted = HistoricalPacingOwner(
        path, clock=lambda: wall[0], monotonic=lambda: monotonic[0],
    )
    for index in range(49):
        assert restarted.acquire_active(f"live-{index}", deadline=25.0) is None
    assert restarted.acquire_active("blocked", deadline=25.0) == "ATTEMPT_CAPACITY"
    wall[0] = 505.0
    monotonic[0] = 25.0
    assert restarted.acquire_active("after-expiry", deadline=26.0) is None


def test_active_cap_is_atomic_across_independent_owner_instances(tmp_path):
    path = tmp_path / "concurrent.sqlite3"
    trusted_ledger(path, time.time())
    owners = [HistoricalPacingOwner(path) for _ in range(51)]

    def acquire(index):
        return owners[index].acquire_active(
            f"owner-{index}", deadline=time.monotonic() + 5.0,
        )

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(acquire, range(51)))
    # Lock contention is an intentional no-send rejection, never an admission.
    assert outcomes.count(None) <= 50
    assert set(outcomes) <= {None, "ATTEMPT_CAPACITY", "PACING_STATE_UNAVAILABLE"}
    accepted = {index for index, outcome in enumerate(outcomes) if outcome is None}
    for index in range(51):
        if len(accepted) == 50:
            break
        if index not in accepted:
            assert acquire(index) is None
            accepted.add(index)
    assert len(accepted) == 50
    assert HistoricalPacingOwner(path).acquire_active(
        "beyond-cap", deadline=time.monotonic() + 5.0,
    ) == "ATTEMPT_CAPACITY"


def test_active_cap_is_atomic_across_processes(tmp_path):
    path = tmp_path / "processes.sqlite3"
    trusted_ledger(path, time.time())
    owner = HistoricalPacingOwner(path)
    for index in range(49):
        assert owner.acquire_active(
            f"seed-{index}", deadline=time.monotonic() + 60.0,
        ) is None

    gate = tmp_path / "gate"
    script = """
import sys, time
from pathlib import Path
from src.ibkr.historical_pacing import HistoricalPacingOwner
path, gate, token = sys.argv[1:]
while not Path(gate).exists():
    time.sleep(.001)
reason = HistoricalPacingOwner(Path(path)).acquire_active(
    token, deadline=time.monotonic() + 60.0)
print(reason or 'ACQUIRED', flush=True)
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    processes = [subprocess.Popen(
        [sys.executable, "-c", script, str(path), str(gate), f"child-{index}"],
        cwd=Path(__file__).resolve().parents[2], env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) for index in range(2)]
    gate.touch()
    results = [process.communicate(timeout=10) for process in processes]
    assert all(process.returncode == 0 for process in processes), results
    outcomes = [stdout.strip() for stdout, _stderr in results]
    assert outcomes.count("ACQUIRED") == 1
    # BEGIN IMMEDIATE waits at most 50 ms. A contending writer can fail
    # closed before reading the active count, particularly on Windows.
    winner = outcomes.index("ACQUIRED")
    assert outcomes[1 - winner] in {"ATTEMPT_CAPACITY", "PACING_STATE_UNAVAILABLE"}, results
    # Once both processes have exited, require the exact rejection and prove
    # the losing token never entered the ledger. Leases outlive communicate().
    assert HistoricalPacingOwner(path).acquire_active(
        f"child-{1 - winner}", deadline=time.monotonic() + 5.0,
    ) == "ATTEMPT_CAPACITY"
    with sqlite3.connect(path) as connection:
        tokens = {row[0] for row in connection.execute("SELECT token FROM historical_active")}
    assert tokens == {f"seed-{index}" for index in range(49)} | {f"child-{winner}"}


def test_release_is_durable_across_owner_instances(tmp_path):
    path = tmp_path / "release.sqlite3"
    trusted_ledger(path, time.time())
    first = HistoricalPacingOwner(path)
    second = HistoricalPacingOwner(path)
    assert first.acquire_active("released", deadline=time.monotonic() + 5.0) is None
    assert second.release_active("released") is True
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT token FROM historical_active WHERE token='released'"
        ).fetchone() is None


def test_failed_release_remains_charged_until_lease_expiry(tmp_path):
    path = tmp_path / "failed-release.sqlite3"
    # Keep the real SQLite lock but separate lease time from disk latency.
    wall, monotonic = [500.0], [20.0]
    trusted_ledger(path, wall[0])
    owner = HistoricalPacingOwner(path, clock=lambda: wall[0], monotonic=lambda: monotonic[0])
    assert owner.acquire_active("unreleased", deadline=30.0) is None

    blocker = sqlite3.connect(path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        assert owner.release_active("unreleased") is False
    finally:
        blocker.rollback()
        blocker.close()

    for index in range(49):
        assert owner.acquire_active(f"other-{index}", deadline=40.0) is None
    assert owner.acquire_active("unsafe-reopen", deadline=40.0) == "ATTEMPT_CAPACITY"
    wall[0], monotonic[0] = 509.99, 29.99
    assert owner.acquire_active("still-blocked", deadline=40.0) == "ATTEMPT_CAPACITY"
    wall[0], monotonic[0] = 510.0, 30.0
    assert owner.acquire_active("after-expiry", deadline=40.0) is None
    assert owner.acquire_active("only-one-slot", deadline=40.0) == "ATTEMPT_CAPACITY"
