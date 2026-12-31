"""Read sealed MDC windows into independent research reports. No network or broker imports."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
import zlib
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .activity import review as expansion
from .review import AdvCache, prepare, report
from .sessions import prior_sessions, session

UK = ZoneInfo("Europe/London")
UTC = timezone.utc
MIB = 1024 * 1024
# Only read specific members. Never extract names or include original files in the result.
LIMITS = {
    "metadata.json": 12, "history.json": 32, "engine1_selection.csv": 24,
    "p01_evidence.jsonl": 64, "seconds.csv": 96, "quote_events.csv": 512,
    "focus_bars.jsonl": 32, "Ross78_patterns.jsonl": 32,
}
INPUT_ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError,
                csv.Error, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError)


def _clock(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("Missing timezone")
    return dt.astimezone(UTC)


def _validate(archive):
    names = archive.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Duplicate members")
    for item in archive.infolist():
        if item.filename in LIMITS and (item.file_size > LIMITS[item.filename] * MIB
                                        or item.flag_bits & 1):
            raise ValueError("Unsupported member")
    meta = json.loads(archive.read("metadata.json"))
    if (meta["execution_allowed"] is not False or meta["client_id"] != 71
            or type(meta["connection_epoch"]) is not int
            or meta["phase"] not in ("PRE", "RTH", "AH", "ON_PROBE", "CLOSED")):
        raise ValueError("Expected read-only MDC client 71")
    start = _clock(meta["capture_start_utc"])
    end = _clock(meta["capture_end_utc"])
    if not start < end <= start + timedelta(minutes=20):
        raise ValueError("Invalid segment interval")
    return meta, start, end


def _check_csv(text):
    """Output consists only of market identifiers, numerical measurements and fixed enums."""
    for row in csv.DictReader(io.StringIO(text)):
        # Some broker instruments use a single space before a one-letter
        # suffix. Preserve that exact identity without accepting arbitrary text.
        if (not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}|[A-Z]{1,6} [A-Z]", row["symbol"])
                or re.search(r"(?:DUK?|U|F|I)[0-9]", row["symbol"])
                or not row["con_id"].isdigit() or row["execution_allowed"] != "False"):
            raise ValueError("Unsupported market identity")
        if "prior_state" in row:
            if (row["prior_state"] not in {"REVIEW", "ZERO_VOLUME", "WARMUP", "NO_REFERENCE"}
                    or not row["request_id"].isdigit()):
                raise ValueError("Invalid pattern fields")
        if row.get("frozen_utc"):
            _clock(row["frozen_utc"])
        for field, value in row.items():
            if field == "symbol":
                continue
            if (len(value) > 128 or value.lstrip().startswith(("=", "@", "+", "-"))
                    or not re.fullmatch(r"[A-Za-z0-9.:_+|\-]*", value)):
                raise ValueError("Unsupported CSV value")


def _supplements(archive, meta, context, path, entry_review=None):
    pillars = archive.read("p01_evidence.jsonl").decode("utf-8-sig")
    selection = archive.read("engine1_selection.csv").decode("utf-8-sig")
    wanted = {json.loads(line)["request_id"] for line in pillars.splitlines() if line}
    quotes = []
    if wanted:
        with archive.open("seconds.csv") as data:
            samples = csv.DictReader(io.TextIOWrapper(data, encoding="utf-8-sig", newline=""))
            quotes = [dict(row, request_id=i) for i, row in enumerate(samples, 1) if i in wanted]
    with archive.open("quote_events.csv") as events:
        reports = report(meta, context, quotes, selection, pillars, events, path,
                         prior_sessions, session)
    patterns = (archive.open("Ross78_patterns.jsonl") if "Ross78_patterns.jsonl" in archive.namelist()
                else nullcontext(()))
    with archive.open("focus_bars.jsonl") as bars, patterns as baseline:
        reports.update(expansion(meta["connection_epoch"], bars, baseline))
    for name in ("selection79.csv", "expansion79.csv"):
        _check_csv(reports[name])
    if entry_review is not None:
        try:
            evidence, health = entry_review(archive, meta, reports["selection79.csv"])
            _check_csv(evidence)
            reports["entry_evidence.csv"] = evidence
        except INPUT_ERRORS:
            health = dict(status="INCOMPATIBLE", source_client=71, execution_allowed=False)
        reports["entry_health.json"] = json.dumps(health, sort_keys=True, allow_nan=False)
    return {name: content.encode("utf-8") for name, content in reports.items()}


def _json(record):
    return json.dumps(record, sort_keys=True, allow_nan=False).encode("utf-8")


def process(archive: zipfile.ZipFile, cache: Path, since: datetime, *, entry_review=None) -> dict[str, bytes]:
    """Process a single open individual ZIP. Overlapping segments are reported in full."""
    meta, start, end = _validate(archive)
    if since.utcoffset() is None:
        raise ValueError("An aware run start is required")
    if end <= since - timedelta(days=9):
        return {}
    raw_only = meta["phase"] in ("CLOSED", "ON_PROBE") or meta.get("research_mode") == "RAW_ONLY"
    output = {}
    if not raw_only:
        context = json.loads(archive.read("history.json"))
        if end <= since:
            with closing(AdvCache(cache)) as db:
                prepare(db, meta, context, prior_sessions, session)
            return {}
        output = _supplements(archive, meta, context, cache, entry_review)
    elif end <= since:
        return {}
    summary = dict(source_client=71, execution_allowed=False, broker_clearance=False,
                   phase=meta["phase"], start_utc=start.isoformat(), end_utc=end.isoformat(),
                   mode="RAW_ONLY" if raw_only else "POST_WINDOW_RESEARCH",
                   overnight_venue_verified=False, overlaps_run_start=start < since)
    for field in ("recorded_seconds", "missing_window_seconds", "quote_events",
                  "quote_events_dropped", "upstream_down_seconds"):
        if type(meta.get(field)) is int and meta[field] >= 0:
            summary[field] = meta[field]
    output["coverage.json"] = _json(summary)
    key = hashlib.sha256(f"{start.isoformat()}:{meta['connection_epoch']}".encode()).hexdigest()[:16]
    prefix = f"mdc/{start:%Y%m%dT%H%M%SZ}_{key}/"
    return {prefix + name: data for name, data in output.items()}


def _link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _archives(root, since):
    first = (since.astimezone(UK).date() - timedelta(days=9)).strftime("%Y%m%d")
    for folder in sorted(root.iterdir()):
        day = folder.name
        if day < first or not re.fullmatch(r"[0-9]{8}", day) or _link(folder) or not folder.is_dir():
            continue
        for path in sorted(folder.glob(day + "_*_MDC7_*.zip")):
            if not _link(path) and path.is_file():
                yield path


def collect(state_dir: Path, since: datetime, *, root: Path | None = None,
            limit: int = 2, entry_review=None) -> dict[str, bytes]:
    """Poll every minute from one background worker with a private per-run state directory.

    Only completed individual MDC ZIPs are read. Each poll handles at most 32 historical
    inputs plus up to limit current reports. The caller archives returned items immediately.
    """
    if since.utcoffset() is None or type(limit) is not int or limit <= 0:
        raise ValueError("Invalid run clock or limit")
    if root is None:
        root = Path.home() / "RossObservationEvidence" / "P01_Samples" / "MarketData"
    if _link(root) or _link(root.parent) or not root.is_dir():
        return {}
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "supplements.sqlite"
    if _link(state_dir) or _link(path):
        raise ValueError("Untrusted cache directory")
    result = {}
    emitted = handled = 0
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS processed (stamp TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS delivered (name TEXT PRIMARY KEY)")
        for source in _archives(root, since):
            try:
                status = source.stat()
                key = hashlib.sha256(
                    f"{source.name}:{status.st_size}:{status.st_mtime_ns}".encode()
                ).hexdigest()
                if db.execute("SELECT 1 FROM processed WHERE stamp=?", (key,)).fetchone():
                    continue
                try:
                    with zipfile.ZipFile(source) as archive:
                        rows = process(archive, path, since, entry_review=entry_review)
                except INPUT_ERRORS:
                    rows = {"mdc/skipped_" + key[:16] + ".json": _json(
                        dict(reason="INVALID_OR_INCOMPATIBLE_SEGMENT", execution_allowed=False))}
            except OSError:
                # A writer or virus scanner can temporarily hold a Windows file lock.
                continue
            with db:
                db.execute("INSERT INTO processed VALUES (?)", (key,))
                if rows:
                    name = next(iter(rows)).rsplit("/", 1)[0]
                    if name != "mdc" and not db.execute(
                            "INSERT OR IGNORE INTO delivered VALUES (?)", (name,)).rowcount:
                        rows = {}
            handled += 1
            if rows:
                result.update(rows)
                emitted += 1
            if emitted >= limit or handled >= 32:
                break
    return result
