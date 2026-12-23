"""Persistent MDC research receipts. Never write into scanner selection tables."""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4


def cache_path():
    return Path(os.getenv("ROSS_FLOAT_DB") or Path.home() / "RossObservationEvidence" / "float.sqlite3")


def _connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=2)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS ross_float_receipts (
            provider TEXT, symbol TEXT, cid INTEGER, expires REAL, token TEXT, payload TEXT,
            PRIMARY KEY(provider, symbol, cid))""")
        db.execute("""CREATE TABLE IF NOT EXISTS ross_float_pacing (
            provider TEXT PRIMARY KEY, resume REAL, token TEXT)""")
        db.execute("BEGIN IMMEDIATE")
        return db
    except Exception:
        db.close()
        raise


def invalidate(symbol, cid, *, path=None):
    """Remove prior evidence after a confirmed capital change, retaining provider cooldowns."""
    with closing(_connect(path or cache_path())) as db, db:
        db.execute("DELETE FROM ross_float_receipts WHERE symbol=? AND cid=?", (symbol, cid))


def _valid_receipt_time(item, now):
    """Check both newly fetched and persisted evidence, including after clock rollback."""
    try:
        received = datetime.fromisoformat(item["received_utc"])
        if received.utcoffset() is None or not 0 <= now - received.timestamp() < 86400:
            return None
        if "requested_utc" in item:
            requested = datetime.fromisoformat(item["requested_utc"])
            if requested.utcoffset() is None or requested > received:
                return None
        return received
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return None


def lookup(provider, symbol, cid, fetch, *, path=None, preparing=None):
    """Reserve before I/O. Concurrent callers never duplicate a request."""
    path = path or cache_path()
    key = provider, symbol, cid
    token = uuid4().hex
    def unavailable(reason):
        return dict(symbol=symbol, con_id=cid, provider=provider, issue=reason, status=reason)
    try:
        deadline = time.monotonic() + 6
        while True:
            with closing(_connect(path)) as db, db:
                now = time.time()
                row = db.execute("""SELECT expires,payload FROM ross_float_receipts
                    WHERE provider=? AND symbol=? AND cid=?""", key).fetchone()
                if row and now < row[0]:
                    if not row[1]:
                        return unavailable("IN_FLIGHT")
                    value = json.loads(row[1])
                    if (value.get("provider"), value.get("symbol"), value.get("con_id")) != key:
                        return unavailable("CACHE_MISMATCH")
                    # Yesterday's warm-up can expire just before today's open.
                    # Refresh only positive receipts near expiry, never bypass backoff.
                    if value.get("shares") and _valid_receipt_time(value, now) is None:
                        return unavailable("INVALID_CLOCK")
                    if not (preparing and value.get("shares") and row[0] <= now+600):
                        return dict(value, cached=True)
                pace = db.execute("SELECT resume,token FROM ross_float_pacing WHERE provider=?",
                                  (provider,)).fetchone()
                if preparing and not preparing():
                    return unavailable("PREP_ENDED")
                if not pace or pace[0] <= now:
                    db.execute("INSERT OR REPLACE INTO ross_float_receipts VALUES (?,?,?,?,?,NULL)",
                               (*key, now+60, token))
                    db.execute("INSERT OR REPLACE INTO ross_float_pacing VALUES (?,?,?)",
                               (provider, now+60, token))
                    break
                if not pace[1] and pace[0] - now > 1:
                    return unavailable("PROVIDER_COOLDOWN")
            if time.monotonic() >= deadline:
                return unavailable("PROVIDER_BUSY")
            time.sleep(.2)
        try:
            item = fetch()
        except OSError as exc:
            item = dict(unavailable(type(exc).__name__), http_status=getattr(exc, "code", None))
        if (not isinstance(item, dict) or item.get("provider") != provider
                or item.get("symbol", symbol) != symbol or item.get("con_id", cid) != cid):
            item = unavailable("INVALID_RESPONSE")
        item = dict(item, symbol=symbol, con_id=cid)
        status = item.get("issue") or item.get("status")
        blocked = (item.get("http_status") in (401, 403, 429)
                   or status in ("HTTP_401", "HTTP_403", "HTTP_429", "RATE_LIMITED", "ACCESS_DENIED"))
        success = (not blocked and status in (None, "OK") and type(item.get("shares")) is int
                   and 0 < item["shares"] < 10**13)
        now = time.time()
        ttl = 900
        if success:
            received = _valid_receipt_time(item, now)
            if received is None:
                item = unavailable("INVALID_CLOCK")
            else:
                ttl = received.timestamp()+86400-now
        # Yahoo's existing adapter masks HTTP status on generic failures.
        delay = 3600 if blocked else (60 if status == "REQUEST_ERROR" else 1)
        if blocked and type(item.get("retry_after_s")) is int:
            delay = max(delay, item["retry_after_s"])
        with closing(_connect(path)) as db, db:
            db.execute("UPDATE ross_float_pacing SET resume=?,token=NULL WHERE provider=? AND token=?",
                       (now+delay, provider, token))
            updated = db.execute("""UPDATE ross_float_receipts SET expires=?,payload=?
                WHERE provider=? AND symbol=? AND cid=? AND token=?""",
                (now+ttl, json.dumps(item, allow_nan=False), *key, token))
            if not updated.rowcount:
                return unavailable("INVALIDATED")
        return item
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return unavailable("CACHE_UNAVAILABLE")


def prepare(leaders, public_float, research, start, cancelled, *, clock=time.time):
    """One background worker during verified scanner warm-up, never a trading gate."""
    import re
    def active():
        return not cancelled.is_set() and start - clock() > 30

    attempted = set()
    batch = []
    # Leave more than the existing 25s bridge timeout before recording.
    while not cancelled.is_set() and start - clock() > 30 and len(attempted) < 50:
        ranked = sorted((rank, symbol, cid) for rank, symbol, cid in leaders()
                        if type(rank) is int and 1 <= rank <= 50
                        and type(cid) is int and cid > 0 and isinstance(symbol, str)
                        and re.fullmatch("[A-Z][A-Z0-9]{0,8}", symbol)
                        and (symbol, cid) not in attempted)
        if ranked and len(batch) < 5:
            rank, symbol, cid = ranked[0]
            attempted.add((symbol, cid))
            receipts = []
            for name in ("STOCKANALYSIS", "FINVIZ"):
                if cancelled.is_set() or start - clock() <= 30:
                    return
                receipts.append(lookup(name, symbol, cid,
                                       lambda symbol=symbol, cid=cid, name=name: public_float(symbol, cid, name)[0], preparing=active))
            batch.append(dict(symbol=symbol, con_id=cid, rank=rank, float_receipts=receipts))
            if len(batch) < 5 and len(attempted) < 50:
                continue
        if batch and not cancelled.is_set() and start - clock() > 30:
            try:
                research(batch)
            except Exception as exc:
                # Research subprocess errors must not end the verified feed.
                print("MDC float preparation incomplete", type(exc).__name__, flush=True)
            batch = []
        elif not ranked:
            cancelled.wait(.5)
