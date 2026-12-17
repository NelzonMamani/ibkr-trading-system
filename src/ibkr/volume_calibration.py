"""Private same-contract calibration for the installed native IBKR source.

IBKR's watchlist tick and its filtered historical bars are distinct data series.
Each needs its own independent TWS display comparison in explicit shares.
"""
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from src.domain.quote_freshness import quote_time_rejection
from src.domain.volume_evidence import _valid_raw_volume, native_stock_volume_rejection

SCHEMA = "ROSS_IBKR_EXACT_CONTRACT_VOLUME_V2"
HISTORICAL_BASIS = "IBKR_RTH_TRADES_DAILY"
_MAX_BYTES = 32768
_MAX_BATCH_SIZE = 50
_NY = ZoneInfo("America/New_York")


def _read(path):
    def unique_object(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Duplicate volume receipt key")
        return value

    try:
        path = Path(path)
        if not path.is_file():
            raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED")
        with path.open("rb") as handle:
            data = handle.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_FORMAT")
        return json.loads(data, object_pairs_hook=unique_object), hashlib.sha256(data).hexdigest()
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise RuntimeError("PAPER_RELEASE_VOLUME_CALIBRATION_FORMAT") from exc


def _require(condition, gate):
    if not condition:
        raise RuntimeError("PAPER_RELEASE_VOLUME_" + gate)


def _time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is not None:
            return stamp
    except (TypeError, ValueError):
        pass
    raise RuntimeError("PAPER_RELEASE_VOLUME_COMPARISON_TIME")


def _same_number(api, independent):
    return type(independent) is int and _valid_raw_volume(api) and independent > 0 and api == independent


def validate_paper_volume_calibration(record, *, now=None):
    now = now or datetime.now(timezone.utc)
    _require(type(record) is dict and set(record) == {"schema", "probe", "comparison"}
             and record["schema"] == SCHEMA, "CALIBRATION_FORMAT")
    probe, comparison = record["probe"], record["comparison"]
    _require(type(probe) is dict and set(probe) == {"watchlist", "history"}
             and type(comparison) is dict, "CALIBRATION_FORMAT")
    _require(set(comparison) == {"tws_build", "con_id", "watchlist_observed_at", "watchlist_shares",
              "historical_bar_date", "historical_bar_shares", "watchlist_shares_setting",
              "historical_shares_setting"}, "COMPARISON_REQUIRED")
    _require(isinstance(comparison["tws_build"], str)
             and re.fullmatch(r"[0-9][0-9A-Za-z. -]{1,39}", comparison["tws_build"])
             and comparison["watchlist_shares_setting"] is True
             and comparison["historical_shares_setting"] is True, "TWS_BUILD_AND_SHARE_SETTINGS_REQUIRED")
    watch, history = probe["watchlist"], probe["history"]
    _require(type(watch) is dict and type(history) is dict, "NATIVE_PROBE_REQUIRED")
    _require(type(watch.get("request_id")) is int and watch["request_id"] >= 0,
             "WATCHLIST_REQUEST_ID")
    observed = _time(comparison["watchlist_observed_at"])
    received = _time(watch.get("received_at_utc"))
    market_timestamp = _time(watch.get("market_timestamp_utc"))
    captured = max(observed, received)
    symbol = watch.get("symbol")
    _require(isinstance(symbol, str) and symbol and symbol == symbol.strip().upper()
             and isinstance(watch.get("sdk_distribution"), str)
             and isinstance(watch.get("primary_exchange"), str)
             and market_timestamp <= received
             and native_stock_volume_rejection(watch, now=captured) is None
             and type(comparison["con_id"]) is int and comparison["con_id"] == watch["con_id"]
             and quote_time_rejection(observed, "LAST_TRADE", now=captured) is None
             and _same_number(watch.get("raw_value"), comparison["watchlist_shares"]), "WATCHLIST_COMPARISON_MISMATCH")
    trading_date = now.astimezone(_NY).date()
    _require(captured <= now and all(stamp.astimezone(_NY).date() == trading_date
                                     for stamp in (market_timestamp, received, observed)),
             "CALIBRATION_TRADING_DATE_CHANGED")
    _require(type(history.get("request_id")) is int and history["request_id"] >= 0,
             "HISTORICAL_REQUEST_ID")
    completed = _time(history.get("completed_at_utc"))
    _require(history.get("basis") == HISTORICAL_BASIS and history.get("end_received") is True
             and all(type(history.get(field)) is int and history[field] == watch[field]
                     for field in ("con_id", "connection_epoch", "client_id", "server_version"))
             and received <= completed <= now
             and completed.astimezone(_NY).date() == trading_date
             and isinstance(history.get("bars"), list), "HISTORICAL_PROBE_UNVERIFIED")
    bar_date = comparison["historical_bar_date"]
    _require(isinstance(bar_date, str) and re.fullmatch(r"[0-9]{8}", bar_date), "HISTORICAL_COMPARISON_DATE")
    try:
        historical_date = date.fromisoformat(bar_date)
    except ValueError:
        raise RuntimeError("PAPER_RELEASE_VOLUME_HISTORICAL_COMPARISON_DATE") from None
    _require(historical_date < trading_date, "HISTORICAL_COMPARISON_DATE")
    # Validate row structure before filtering so malformed duplicates cannot disappear.
    _require(all(type(row) is list and len(row) == 2 and type(row[0]) is str
                 and re.fullmatch(r"[0-9]{8}", row[0]) for row in history["bars"]),
             "HISTORICAL_COMPARISON_MISMATCH")
    matches = [row for row in history["bars"] if row[0] == bar_date]
    _require(len(matches) == 1 and _same_number(matches[0][1], comparison["historical_bar_shares"]),
             "HISTORICAL_COMPARISON_MISMATCH")
    return {
        "con_id": watch["con_id"], "symbol": symbol,
        "primary_exchange": watch["primary_exchange"],
        "client_id": watch["client_id"], "connection_epoch": watch["connection_epoch"],
        "server_version": watch["server_version"], "sdk_distribution": watch["sdk_distribution"],
        "watch_request_id": watch["request_id"], "history_request_id": history["request_id"],
        "trading_date": trading_date,
    }


def prepare_paper_volume_calibration(probe_path, comparison_path, output_path, *, now=None):
    probe, _ = _read(probe_path)
    comparison, _ = _read(comparison_path)
    record = {"schema": SCHEMA, "probe": probe, "comparison": comparison}
    validate_paper_volume_calibration(record, now=now)
    with Path(output_path).open("x", encoding="utf-8") as handle:
        json.dump(record, handle, sort_keys=True)


def load_paper_volume_calibration(path, *, now=None):
    record, digest = _read(path)
    return {**validate_paper_volume_calibration(record, now=now), "calibration_id": digest}



def _batch_clock(items, now):
    _require(isinstance(items, (list, tuple)) and items, "BATCH_EMPTY_OR_INVALID")
    _require(len(items) <= _MAX_BATCH_SIZE, "BATCH_TOO_LARGE")
    if now is None:
        now = datetime.now(timezone.utc)
    _require(isinstance(now, datetime) and now.utcoffset() is not None, "BATCH_CLOCK")
    return now



def _require_batch_scope(receipts):
    scopes = {
        (receipt["client_id"], receipt["connection_epoch"], receipt["server_version"],
         receipt["sdk_distribution"], receipt["trading_date"])
        for receipt in receipts.values()
    }
    _require(len(scopes) == 1, "BATCH_SCOPE_MISMATCH")
    return next(iter(scopes))


def _require_batch_request_ids(receipts):
    request_ids = [
        request_id
        for receipt in receipts.values()
        for request_id in (receipt["watch_request_id"], receipt["history_request_id"])
    ]
    _require(len(request_ids) == 2 * len(receipts)
             and len(set(request_ids)) == len(request_ids),
             "BATCH_REQUEST_ID_CONFLICT")


def load_volume_calibration_batch(paths, *, now=None):
    """Review independent exact-contract receipts at one instant, offline only."""
    now = _batch_clock(paths, now)
    receipts = {}
    for path in paths:
        receipt = load_paper_volume_calibration(path, now=now)
        con_id = receipt["con_id"]
        _require(con_id not in receipts, "BATCH_DUPLICATE_CONTRACT")
        receipts[con_id] = receipt
    _require_batch_scope(receipts)
    _require_batch_request_ids(receipts)
    return receipts


def prepare_volume_calibration_batch(pairs, output_dir, *, now=None):
    """Prepare separate receipts without selecting or enabling any for runtime.

    Each pair supplies a native probe and an independent TWS comparison.
    Validate every input before creating the private destination directory.
    """
    now = _batch_clock(pairs, now)
    payloads = {}
    receipts = {}
    for pair in pairs:
        _require(isinstance(pair, (list, tuple)) and len(pair) == 2, "BATCH_PAIR")
        probe, _ = _read(pair[0])
        comparison, _ = _read(pair[1])
        record = {"schema": SCHEMA, "probe": probe, "comparison": comparison}
        receipt = validate_paper_volume_calibration(record, now=now)
        con_id = receipt["con_id"]
        _require(con_id not in receipts, "BATCH_DUPLICATE_CONTRACT")
        payload = json.dumps(record, sort_keys=True).encode("utf-8")
        _require(len(payload) <= _MAX_BYTES, "CALIBRATION_FORMAT")
        payloads[con_id] = payload
        receipts[con_id] = {**receipt, "calibration_id": hashlib.sha256(payload).hexdigest()}
    _require_batch_scope(receipts)
    _require_batch_request_ids(receipts)

    directory = Path(output_dir)
    directory.mkdir(mode=0o700)
    created = []
    try:
        for con_id, payload in payloads.items():
            path = directory / f"{con_id}.json"
            with path.open("xb") as handle:
                created.append(path)
                handle.write(payload)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        directory.rmdir()
        raise
    return receipts


def batch_digest(receipts):
    """Bind the sorted set of individually validated contracts and file contents."""
    data = [(cid, receipts[cid]["calibration_id"]) for cid in sorted(receipts)]
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode("ascii")).hexdigest()


def read_only_batch(directory, digest, *, now=None):
    """Revalidate the complete bounded READ_ONLY bundle before any lookup."""
    from itertools import islice
    root = Path(directory)
    _require(root.is_dir() and not root.is_symlink(), "BATCH_CONTENTS")
    paths = list(islice(root.iterdir(), _MAX_BATCH_SIZE + 1))
    now = _batch_clock(paths, now)
    _require(0 < len(paths) <= _MAX_BATCH_SIZE and all(
        re.fullmatch(r"[1-9][0-9]*\.json", path.name) and not path.is_symlink()
        for path in paths), "BATCH_CONTENTS")
    receipts = {}
    for path in paths:
        receipt = load_paper_volume_calibration(path, now=now)
        con_id = receipt["con_id"]
        _require(path.name == f"{con_id}.json", "BATCH_FILENAME")
        _require(con_id not in receipts, "BATCH_DUPLICATE_CONTRACT")
        receipts[con_id] = receipt
    _require_batch_scope(receipts)
    _require_batch_request_ids(receipts)
    _require(batch_digest(receipts) == digest, "BATCH_DIGEST")
    return receipts
