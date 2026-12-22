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
                    or meta.get("collector_version") == "6.0")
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
