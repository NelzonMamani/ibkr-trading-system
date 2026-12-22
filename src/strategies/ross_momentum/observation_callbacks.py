"""Offline MDC V6 callback diagnostics. Silence can also mean unchanged prices
or a stock leaving the top five. Receipt spacing cannot prove exchange latency.
"""
import csv
from datetime import datetime, timedelta, timezone
from io import TextIOWrapper
from math import isfinite
from zipfile import BadZipFile

from .observation_replay import stamp


_FIELDS = ("sequence", "received_utc", "connection_epoch", "stream_id", "symbol", "con_id",
           "requested_utc", "field", "value", "market_data_type", "feed_conflict", "broker_error")


def callback_quality(archive, meta, symbol, con_id):
    """Check segment-wide integrity before reporting per-side, per-stream gaps."""
    result = dict(execution_allowed=False, status="INVALID")
    name = "quote_events.csv"
    copies = archive.namelist().count(name)
    if not copies:
        expected = ("quote_events" in meta or "quote_events_dropped" in meta
                    or meta.get("collector_version") in ("6.0", "7.0"))
        return dict(result, status="MISSING" if expected else "UNAVAILABLE")
    if copies != 1:
        return dict(result, reason="duplicate tape")
    try:
        with archive.open(name) as source, TextIOWrapper(source, encoding="utf-8", newline="") as text:
            return dict(result, **_measure(csv.reader(text, strict=True), meta, symbol, con_id))
    except (ValueError, TypeError, KeyError, OverflowError, csv.Error, BadZipFile, OSError) as exc:
        return dict(result, reason=str(exc)[:120])


def _measure(rows, meta, symbol, con_id):
    if tuple(next(rows, ())) != _FIELDS:
        raise ValueError("unexpected callback header")
    epoch, count, drops = (meta[k] for k in ("connection_epoch", "quote_events", "quote_events_dropped"))
    if (any(type(x) is not int or x < 0 for x in (epoch, count, drops)) or not epoch
            or meta["execution_allowed"] is not False or type(con_id) is not int or con_id <= 0):
        raise ValueError("invalid callback metadata")
    connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000)
    start, end = stamp(meta["capture_start_utc"]), stamp(meta["capture_end_utc"])
    # The collector truncates seal and request timestamps to milliseconds.
    if not connected <= start < end + timedelta(milliseconds=1):
        raise ValueError("invalid capture clocks")
    last_time, last_seq, seen = start, 0, 0
    streams, target, prior = {}, set(), {}
    sides = {s: dict(updates=0, max_gap_s=None, gaps_over_2s=0) for s in ("bid", "ask")}
    rejected = 0
    for row in rows:
        seq, received, connection, stream, ticker, cid, requested, field, value, feed, conflict, error = row
        seq, stream, cid = int(seq), int(stream), int(cid)
        at, request = stamp(received), stamp(requested)
        if int(connection) != epoch or min(stream, cid) <= 0 or not ticker or not field:
            raise ValueError("unbound callback")
        if not last_seq < seq <= count + drops:
            raise ValueError("invalid callback sequence")
        if not (last_time <= at < end + timedelta(milliseconds=1) and connected <= request <= at):
            raise ValueError("invalid callback clock")
        binding = ticker, cid, request
        if streams.setdefault(stream, binding) != binding:
            raise ValueError("stream identity changed")
        seen += 1
        last_time, last_seq = at, seq
        if (ticker, cid) != (symbol, con_id) or field not in sides:
            continue
        target.add(stream)
        price = float(value or "nan")
        if (feed != "1" or conflict not in ("", "False") or error or
                not isfinite(price) or not 0 < price < 1e10):
            rejected += 1
            continue
        key = stream, field
        side = sides[field]
        side["updates"] += 1
        if key in prior:
            gap = (at - prior[key]).total_seconds()
            side["max_gap_s"] = max(side["max_gap_s"] or 0, gap)
            side["gaps_over_2s"] += int(gap > 2)
        prior[key] = at
    if seen != count or last_seq - seen > drops:
        raise ValueError("unreconciled callback counts")
    paired = sum((i, "bid") in prior and (i, "ask") in prior for i in target)
    status = "DROPPED" if drops else "NO_TARGET_QUOTES" if not target else (
        "DEGRADED" if rejected or paired != len(target) else "RECORDED")
    return dict(status=status, segment_events=seen, segment_drops=drops,
                trailing_drops=count + drops - last_seq, target_streams=len(target),
                rejected_quotes=rejected, sides=sides)


class QuoteJournal:
    """One segment, one connection. All mutations happen under the feed lock.

    Buffer only scalar market fields. Drain under the lock and write outside
    it so disk latency cannot stall incoming quotes. Gaps disable replay.
    """
    def __init__(self, epoch, limit=50000):
        self.epoch = epoch
        self.limit = limit
        self.sequence = self.dropped = 0
        self.pending = []

    def record(self, item, field, value, at):
        self.sequence += 1
        if (len(self.pending) >= self.limit or not item.get("symbol") or not item.get("con_id")
                or not item.get("stream_id") or not item.get("requested_utc")):
            self.dropped += 1
            return
        self.pending.append((self.sequence, at.isoformat(), self.epoch, item["stream_id"],
                             item["symbol"], item["con_id"], item["requested_utc"], field, value,
                             item.get("market_data_type"), item.get("feed_conflict"), item.get("broker_error")))

    def drain(self):
        rows, self.pending = self.pending, []
        return rows

    def summary(self):
        return dict(quote_events=self.sequence-self.dropped, quote_events_dropped=self.dropped)


def append_review(path, previous_day):
    """Finish the offline diagnostic inside a private ZIP before CRC and rename."""
    from zipfile import ZipFile, ZIP_DEFLATED
    import json
    try:
        from .replay_mdc_evidence import audit
        from .audit_abcd_lifecycle import audit_lifecycle
        review = audit(path, previous_day)
        with ZipFile(path) as archive:
            review["abcd_within_window"] = audit_lifecycle(map(json.loads, archive.open("focus_bars.jsonl")))
        review["status"] = "REPLAYED"
        payload = json.dumps(review, allow_nan=False)
    except Exception as exc:
        # A malformed chart or incomplete callback stream must never erase
        # the original recording or appear as a successful analysis.
        payload = json.dumps(dict(status="INCOMPLETE", issue=type(exc).__name__, execution_allowed=False))
    with ZipFile(path, "a", ZIP_DEFLATED) as archive:
        if "decision_evidence.json" in archive.namelist():
            raise ValueError("duplicate MDC review")
        archive.writestr("decision_evidence.json", payload)
