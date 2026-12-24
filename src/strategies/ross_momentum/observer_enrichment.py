"""Bounded P01 research workers. No broker objects or account data leave the collector."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
from html import unescape
import json
import os
from pathlib import Path
import re
import subprocess
import time


def utc():
    return datetime.now(timezone.utc).isoformat()


def _identity(row):
    if (not isinstance(row, dict) or not isinstance(row.get("symbol"), str)
            or not re.fullmatch("[A-Z][A-Z0-9]{0,8}", row["symbol"])
            or type(row.get("con_id")) is not int or row["con_id"] <= 0):
        return None
    return row["symbol"], row["con_id"]


def invoke(profile, lane, candidates, *, offline=False):
    """Run with the build interpreter so SDK and research dependencies stay separate."""
    if lane not in ("float", "news") or lane not in profile.get("enabled", ("float", "news")):
        raise ValueError("unknown research lane")
    root = Path(profile["root"])
    module = "src.strategies.ross_momentum.observer_" + lane + "_bridge"
    bridge = root.joinpath(*module.split(".")).with_suffix(".py")
    if hashlib.sha256(bridge.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != profile[lane]:
        raise ValueError("rebuild required")
    command = [profile["python"], "-I", "-c",
               "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));"
               "runpy.run_module(sys.argv.pop(1),run_name='__main__')", str(root), module]
    if offline:
        command.append("--offline")
    env = dict(os.environ, RUN_MODE="SIM", EXECUTION_ENABLED="false",
               IBKR_API_WRITE_ALLOWED="false", IBKR_ORDER_SUBMISSION_ENABLED="false",
               IBKR_ORDER_TRANSLATION_ENABLED="false", IBKR_READONLY_ENABLED="true")
    proc = subprocess.run(command, cwd=root, env=env, timeout=25,
                          input=json.dumps(candidates, allow_nan=False).encode(),
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    if len(proc.stdout) > 2_000_000:
        raise ValueError("oversized result")
    rows = json.loads(proc.stdout)
    expected = {_identity(c) for c in candidates}
    if (not isinstance(rows, list) or None in expected or len(expected) != len(candidates)
            or len(rows) != len(expected) or {_identity(r) for r in rows} != expected
            or any(r.get("execution_allowed") is not False or not isinstance(r.get("state"), str)
                   for r in rows)):
        raise ValueError("unbound worker result")
    json.dumps(rows, allow_nan=False)
    return rows


def _join_headlines(candidates, rows):
    """Link identical normalized headlines, never infer independent confirmation."""
    def title(text):
        return " ".join(re.sub(r"^\{[^}]{1,120}\}\s*\*?\s*", "", unescape(text)).casefold().split())

    inputs = {_identity(c): c for c in candidates}
    for row in rows:
        original = inputs[_identity(row)]
        known = {}
        # Current bridge snapshots supply a point-in-time review. Preserve
        # legacy title-only joins only for archived rows without worker clocks.
        review = row.get("ibkr_link_review")
        eligible = (review.get("eligible_ids", []) if isinstance(review, dict) else [])
        strict = "received_utc" in row or "ibkr_link_review" in row
        for item in original.get("ibkr_headlines", []):
            if not isinstance(item, dict):
                continue
            if strict and (not isinstance(eligible, list) or item.get("article_sha256") not in eligible):
                continue
            name = item.get("headline")
            if (isinstance(name, str) and title(name) and item.get("article_sha256")
                    and hashlib.sha256(name.encode()).hexdigest() == item.get("headline_sha256")):
                known.setdefault(title(name), set()).add(item["article_sha256"])
        for item in row.get("headlines", []):
            if isinstance(item.get("headline"), str):
                item["matching_ibkr_ids"] = sorted(known.get(title(item["headline"]), ()))


def _schedule_queries(candidates, last_slot, sequence):
    """Keep the leader and rotate remaining issuer searches by least recently scheduled."""
    ordered = sorted(candidates, key=lambda c: (c["rank"] != 1, last_slot.get(_identity(c), -1),
                                               c["rank"], c["symbol"]))
    for priority, item in enumerate(ordered, 1):
        item["query_priority"] = priority
        if priority <= 4:
            last_slot[_identity(item)] = sequence


class ResearchCapture:
    """Each connection owns two independent jobs. Rotate by replacing the output bucket."""

    def __init__(self, profile, epoch, *, offline=False):
        self.profile, self.epoch, self.offline = profile, epoch, offline
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="RossEvidence")
        self.pending = {}
        # Keep issuer rotation across archives on the same connection.
        self.last_query_slot = {}
        self.query_sequence = 0
        self.rotate()

    def rotate(self):
        self.records = []
        self.attempted = set()
        self.timeout_retry = {}
        self.retried = set()
        self.next_news = 0
        self.news_due = None
        self.next_poll = 0

    def _run(self, lane, candidates):
        result = invoke(self.profile, lane, candidates, offline=self.offline)
        if lane == "news":
            _join_headlines(candidates, result)
        return utc(), result

    def _collect(self, final=False, now=None):
        for lane, (future, bucket, record) in list(self.pending.items()):
            if future.done():
                del self.pending[lane]
                if bucket is not self.records:
                    continue
                try:
                    finished, rows = future.result()
                    record.update(state="RETURNED", received_utc=finished, rows=rows)
                except Exception as exc:
                    # Only retry a transient timeout once, still within this recording.
                    if not final and now is not None and isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                        for c in record["candidates"]:
                            key = (lane, _identity(c))
                            if key not in self.retried:
                                self.timeout_retry[key] = now + 30
                    record.update(state="WORKER_ERROR", issue=type(exc).__name__, received_utc=utc())
            elif final and bucket is self.records:
                record.update(state="INCOMPLETE_AT_SEAL")
                future.cancel()

    def tick(self, api, rows, seconds_left, *, clock=time.monotonic):
        now = clock()
        if now < self.next_poll:
            return
        self.next_poll = now + 1
        self._collect(now=now)
        if seconds_left < 28 or api.epoch != self.epoch:
            return
        with api.lock:
            context = [r for r in api.context.values() if r.get("state") == "COMPLETE"
                       and r.get("kind") in ("issuer", "news")]
            floats = list(api.float_results)
            prepared = set(getattr(api, "prepared_ids", ()))
        ranked = {}
        for row in rows:
            key = _identity(row)
            if not key or type(row.get("rank")) is not int:
                continue
            rank = row["rank"]
            if 1 <= rank <= 5 or (rank in (6, 7) and key[1] in prepared):
                ranked[key] = rank
        names, articles, receipts = {}, {}, {}
        for item in context:
            key = _identity(item)
            if key and item["kind"] == "issuer" and len(item["items"]) == 1:
                names[key] = item["items"][0].get("name", "")
            elif key and item["kind"] == "news":
                articles[key] = item["items"][:10]
        for item in floats:
            key = _identity(item)
            if key:
                receipts.setdefault(key, []).append(item)
        for lane in ("float", "news"):
            if lane in self.pending or lane not in self.profile.get("enabled", ("float", "news")):
                continue
            candidates = []
            keys = receipts if lane == "float" else ranked
            for symbol, cid in sorted(keys, key=lambda k: ranked.get(k, 999)):
                key = symbol, cid
                retry = (lane, key)
                due = self.timeout_retry.get(retry)
                focused = ranked.get(key, 999) <= 5
                eligible = due is not None and now >= due and focused
                if lane == "news" and now < self.next_news and not eligible:
                    continue
                c = dict(symbol=symbol, con_id=cid, rank=ranked.get(key), issuer=names.get(key, ""))
                if lane == "float":
                    if key in self.attempted and not eligible:
                        continue
                    c["float_receipts"] = receipts[key]
                    self.attempted.add(key)
                else:
                    if not names.get(key):
                        continue
                    c["ibkr_headlines"] = articles.get(key, [])
                candidates.append(c)
            if not candidates:
                continue
            if lane == "news":
                # Give the first issuer batch time to collect its news callbacks.
                if self.news_due is None:
                    self.news_due = now + 15
                ready = {_identity(c) for c in candidates if c["ibkr_headlines"]}
                focus = {k for k, rank in ranked.items() if rank <= 5}
                if now < self.news_due and (not focus or not focus.issubset(ready)):
                    continue
                if now >= self.next_news:
                    self.next_news = now + 90
                _schedule_queries(candidates, self.last_query_slot, self.query_sequence)
                self.query_sequence += 1
            for c in candidates:
                retry = (lane, _identity(c))
                if self.timeout_retry.pop(retry, None) is not None:
                    self.retried.add(retry)
            record = dict(lane=lane, connection_epoch=self.epoch, requested_utc=utc(),
                          state="PENDING", execution_allowed=False, offline=self.offline,
                          candidates=[{k: c[k] for k in ("symbol","con_id","rank","issuer")} for c in candidates])
            self.records.append(record)
            self.pending[lane] = (self.pool.submit(self._run, lane, candidates), self.records, record)

    def seal(self):
        self._collect(final=True)
        records = self.records
        self.records = []
        return records

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
