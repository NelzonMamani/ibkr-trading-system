"""Durable, fail-closed IBKR historical request pacing and active leases."""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import sqlite3
import stat
import time


SCHEMA_VERSION = 1
STARTUP_QUARANTINE_SECONDS = 600.0
ACTIVE_LIMIT = 50

_POSIX_STORAGE_PERMISSIONS = os.name == "posix"
_PRIVATE_DIRECTORY_MODE = 0o700
_PRIVATE_FILE_MODE = 0o600

_REQUIRED_TABLES = frozenset({
    "pacing_meta",
    "pacing_reservations",
    "historical_active",
})


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _digest(value) -> bool:
    return (type(value) is str and len(value) == 64
            and all(character in "0123456789abcdef" for character in value))


class HistoricalPacingOwner:
    """One user-level SQLite authority shared by cooperating local processes."""

    def __init__(self, path: Path | None = None, *, clock=None, monotonic=None):
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "state"))
        configured = os.environ.get("IBKR_HISTORICAL_PACING_STATE_PATH") or None
        self.path = Path(path or configured or
                         (base / "ibkr-trading-system" / "historical-pacing.sqlite3"))
        self._managed_directory = path is None and configured is None
        self._clock = clock or time.time
        self._monotonic = monotonic or time.monotonic

    @staticmethod
    def digest(value) -> str:
        return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()

    @staticmethod
    def _secure_descriptor(descriptor, *, directory, repair_mode):
        expected_mode = _PRIVATE_DIRECTORY_MODE if directory else _PRIVATE_FILE_MODE
        details = os.fstat(descriptor)
        expected_kind = stat.S_ISDIR if directory else stat.S_ISREG
        if not expected_kind(details.st_mode):
            raise PermissionError("historical pacing storage has the wrong type")
        if hasattr(os, "geteuid") and details.st_uid != os.geteuid():
            raise PermissionError("historical pacing storage has a foreign owner")
        if repair_mode:
            os.fchmod(descriptor, expected_mode)
            details = os.fstat(descriptor)
        if stat.S_IMODE(details.st_mode) != expected_mode:
            raise PermissionError("historical pacing storage is not owner-only")

    def _secure_storage(self):
        directory_existed = self.path.parent.exists()
        self.path.parent.mkdir(
            parents=True, exist_ok=True, mode=_PRIVATE_DIRECTORY_MODE,
        )
        # Windows chmod does not secure ACLs. LocalAppData retains the user's
        # native ACL; do not apply POSIX mode assumptions on that platform.
        if not _POSIX_STORAGE_PERMISSIONS:
            return

        no_follow = getattr(os, "O_NOFOLLOW", 0)
        close_on_exec = getattr(os, "O_CLOEXEC", 0)
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | no_follow | close_on_exec
        directory_descriptor = os.open(self.path.parent, directory_flags)
        try:
            # The default application directory is dedicated to this ledger.
            # For an explicit path, never chmod an unrelated existing parent;
            # require the operator-provided directory to already be private.
            self._secure_descriptor(
                directory_descriptor,
                directory=True,
                repair_mode=self._managed_directory or not directory_existed,
            )
        finally:
            os.close(directory_descriptor)

        file_flags = os.O_RDWR | no_follow | close_on_exec
        try:
            file_descriptor = os.open(self.path, file_flags)
        except FileNotFoundError:
            try:
                file_descriptor = os.open(
                    self.path, file_flags | os.O_CREAT | os.O_EXCL,
                    _PRIVATE_FILE_MODE,
                )
            except FileExistsError:
                file_descriptor = os.open(self.path, file_flags)
        try:
            self._secure_descriptor(
                file_descriptor, directory=False, repair_mode=True,
            )
        finally:
            os.close(file_descriptor)

    def _connect(self, remaining):
        self._secure_storage()
        connection = sqlite3.connect(
            self.path, timeout=max(0.0, min(0.05, remaining)), isolation_level=None,
        )
        try:
            connection.execute("BEGIN IMMEDIATE")
            tables = frozenset(
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            )
            if tables:
                # Never reconstruct one missing table in an initialized ledger:
                # its absence can represent lost pacing or active-lease facts.
                if tables != _REQUIRED_TABLES:
                    raise ValueError("incomplete or unknown pacing schema")
            else:
                connection.execute("CREATE TABLE pacing_meta ("
                                   "id INTEGER PRIMARY KEY, schema_version INTEGER NOT NULL, "
                                   "saved_at REAL NOT NULL, quarantine_until REAL)")
                connection.execute("CREATE TABLE pacing_reservations ("
                                   "at REAL NOT NULL, identical_hash TEXT NOT NULL, "
                                   "burst_hash TEXT NOT NULL, weight INTEGER NOT NULL)")
                connection.execute("CREATE TABLE historical_active ("
                                   "token TEXT PRIMARY KEY, created_at REAL NOT NULL, "
                                   "expires_at REAL NOT NULL)")
            return connection
        except BaseException:
            connection.close()
            raise

    def _validated_state(self, connection, now):
        metadata = list(connection.execute(
            "SELECT id,schema_version,saved_at,quarantine_until FROM pacing_meta"
        ))
        if not metadata:
            until = now + STARTUP_QUARANTINE_SECONDS
            connection.execute(
                "INSERT INTO pacing_meta(id,schema_version,saved_at,quarantine_until) "
                "VALUES(1,?,?,?)", (SCHEMA_VERSION, now, until),
            )
            connection.commit()
            return None, None, "STARTUP_QUARANTINE_10_MINUTES"
        if len(metadata) != 1 or metadata[0][0] != 1:
            raise ValueError("unknown pacing metadata")
        _, schema, saved_at, quarantine_until = metadata[0]
        if (schema != SCHEMA_VERSION or not _finite(saved_at) or saved_at > now
                or (quarantine_until is not None
                    and (not _finite(quarantine_until) or quarantine_until < saved_at
                         or quarantine_until > saved_at + STARTUP_QUARANTINE_SECONDS))):
            raise ValueError("invalid pacing metadata")
        if quarantine_until is not None and quarantine_until > now:
            return None, None, "STARTUP_QUARANTINE_10_MINUTES"
        reservations = list(connection.execute(
            "SELECT at,identical_hash,burst_hash,weight FROM pacing_reservations ORDER BY rowid"
        ))
        active = list(connection.execute(
            "SELECT token,created_at,expires_at FROM historical_active"
        ))
        for at, identical_hash, burst_hash, weight in reservations:
            if (not _finite(at) or at > now or not _digest(identical_hash)
                    or not _digest(burst_hash) or weight not in (1, 2)):
                raise ValueError("invalid pacing reservation")
        for token, created_at, expires_at in active:
            if (type(token) is not str or not token or not _finite(created_at)
                    or not _finite(expires_at) or created_at > now
                    or expires_at < created_at):
                raise ValueError("invalid active historical lease")
        connection.execute("DELETE FROM pacing_reservations WHERE at <= ?", (now - 600.0,))
        connection.execute("DELETE FROM historical_active WHERE expires_at <= ?", (now,))
        reservations = [row for row in reservations if now - row[0] < 600.0]
        active = [row for row in active if row[2] > now]
        return reservations, active, None

    def _remaining(self, deadline):
        return max(0.0, deadline - self._monotonic())

    def reserve(self, *, identical_hash, burst_hash, weight, deadline) -> str | None:
        if not _digest(identical_hash) or not _digest(burst_hash) or weight not in (1, 2):
            return "PACING_STATE_UNAVAILABLE"
        remaining = self._remaining(deadline)
        if remaining <= 0:
            return "PACING_STATE_UNAVAILABLE"
        connection = None
        try:
            connection = self._connect(remaining)
            now = float(self._clock())
            if not _finite(now):
                raise ValueError("invalid wall clock")
            reservations, _, reason = self._validated_state(connection, now)
            if reason is not None:
                if connection.in_transaction:
                    connection.commit()
                return reason
            if any(row[1] == identical_hash and now - row[0] < 15.0
                   for row in reservations):
                connection.rollback()
                return "IDENTICAL_15_SECONDS"
            burst_weight = sum(row[3] for row in reservations
                               if row[2] == burst_hash and now - row[0] < 2.0)
            if burst_weight + weight >= 6:
                connection.rollback()
                return "SAME_CONTRACT_TICK_TYPE_2_SECONDS"
            if sum(row[3] for row in reservations) + weight > 60:
                connection.rollback()
                return "GLOBAL_60_PER_10_MINUTES"
            if self._remaining(deadline) <= 0:
                connection.rollback()
                return "PACING_STATE_UNAVAILABLE"
            connection.execute("INSERT INTO pacing_reservations VALUES(?,?,?,?)",
                               (now, identical_hash, burst_hash, weight))
            connection.execute(
                "UPDATE pacing_meta SET saved_at=?,quarantine_until=NULL WHERE id=1", (now,)
            )
            connection.commit()
            return None
        except (OSError, sqlite3.Error, ValueError):
            if connection is not None and connection.in_transaction:
                connection.rollback()
            return "PACING_STATE_UNAVAILABLE"
        finally:
            if connection is not None:
                connection.close()

    def acquire_active(self, token: str, *, deadline) -> str | None:
        if type(token) is not str or not token:
            return "PACING_STATE_UNAVAILABLE"
        remaining = self._remaining(deadline)
        if remaining <= 0:
            return "PACING_STATE_UNAVAILABLE"
        connection = None
        try:
            connection = self._connect(remaining)
            now = float(self._clock())
            if not _finite(now):
                raise ValueError("invalid wall clock")
            _, active, reason = self._validated_state(connection, now)
            if reason is not None:
                if connection.in_transaction:
                    connection.commit()
                return reason
            if len(active) >= ACTIVE_LIMIT:
                connection.rollback()
                return "ATTEMPT_CAPACITY"
            remaining = self._remaining(deadline)
            if remaining <= 0:
                connection.rollback()
                return "PACING_STATE_UNAVAILABLE"
            expires_at = now + remaining
            connection.execute("INSERT INTO historical_active VALUES(?,?,?)",
                               (token, now, expires_at))
            connection.execute(
                "UPDATE pacing_meta SET saved_at=?,quarantine_until=NULL WHERE id=1", (now,)
            )
            connection.commit()
            return None
        except (OSError, sqlite3.Error, ValueError):
            if connection is not None and connection.in_transaction:
                connection.rollback()
            return "PACING_STATE_UNAVAILABLE"
        finally:
            if connection is not None:
                connection.close()

    def release_active(self, *tokens: str) -> bool:
        if not tokens:
            return True
        connection = None
        try:
            connection = self._connect(0.05)
            connection.executemany("DELETE FROM historical_active WHERE token=?",
                                   ((token,) for token in tokens))
            connection.commit()
            return True
        except (OSError, sqlite3.Error, ValueError):
            if connection is not None and connection.in_transaction:
                connection.rollback()
            return False
        finally:
            if connection is not None:
                connection.close()
