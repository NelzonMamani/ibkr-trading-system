"""P01 read-only liquidity and activity metrics. No position or execution authority."""

from collections import defaultdict, Counter
from csv import DictReader
from io import TextIOWrapper
from decimal import Decimal
from zoneinfo import ZoneInfo
import json

from src.market_data.ross_book_clock import book_rejection
from .focus_bidask import instant, paired_quote


def acceleration(samples, at):
    """Compare two complete adjacent 30s blocks as known at this instant, within one subscription."""
    edge = int(at.timestamp()) // 5 * 5
    if edge - 5 not in samples or samples[edge - 5][0] > at:
        edge -= 5
    values = []
    for t in range(edge - 60, edge, 5):
        item = samples.get(t)
        if not item or item[0] > at or item[0].timestamp() < t + 5 or item[1] is None:
            return None
        values.append(item[1])
    prev, current = sum(values[:6]), sum(values[6:])
    return dict(
        end=edge,
        previous=prev,
        current=current,
        active_bars=sum(v > 0 for v in values[6:]),
        latest_5s=values[-1],
        idle_tail_s=5 * next((i for i, v in enumerate(reversed(values[6:])) if v), 6),
        largest_bar_fraction=max(values[6:]) / current if current else None,
        ratio=current / prev if prev else None,
        change_per_second=(current - prev) / 30,
    )


def activity_series(z, epoch):
    streams = defaultdict(dict)
    for line in z.open("focus_bars.jsonl"):
        b = json.loads(line)
        if (
            b.get("kind") != "TRADES_5S"
            or b.get("connection_epoch") != epoch
            or b.get("execution_allowed") is not False
        ):
            continue
        samples = streams[b["symbol"], b["con_id"], b["request_id"]]
        start = int(b["start"])
        v = Decimal(b["volume"])
        if start % 5 or not v.is_finite() or not 0 <= v < 10**15 or v != int(v):
            continue
        received = instant(b["received_utc"])
        prev = samples.get(start)
        if prev and prev[1] != int(v):
            samples[start] = (received, None)
        elif not prev:
            samples[start] = (received, int(v))
    for (symbol, cid, rid), samples in streams.items():
        for t, (at, _) in sorted(samples.items()):
            a = acceleration(samples, at)
            if a and a["end"] == t + 5:
                yield dict(symbol=symbol, con_id=cid, request_id=rid, available=at.isoformat(), **a)


def paired_index(z, meta):
    """Only accept paired observations corroborated by the raw callback journal."""
    index = {}
    if meta.get("quote_events_dropped") != 0:
        return index
    for e in DictReader(TextIOWrapper(z.open("quote_events.csv"))):
        if e["field"] != "paired_book":
            continue
        if (
            e["market_data_type"] != "1"
            or e["broker_error"]
            or e["feed_conflict"] not in ("", "False")
            or int(e["connection_epoch"]) != meta["connection_epoch"]
        ):
            continue
        sample = json.loads(e["value"])
        key = (e["symbol"], int(e["con_id"]), int(e["stream_id"]), e["requested_utc"], e["received_utc"])
        if sample.get("received") != e["received_utc"] or key in index:
            index[key] = None
        else:
            index[key] = sample
    return index


def paired_valid(r, index, at, epoch):
    primary = dict(
        r,
        con_id=int(r["con_id"]),
        stream_id=int(r["stream_id"]),
        connection_epoch=epoch,
        market_data_type=int(r["market_data_type"] or 0),
    )
    key = (
        r["symbol"],
        primary["con_id"],
        primary["stream_id"],
        r["requested_utc"],
        r["bid_received_utc"],
    )
    for k in ("bid", "ask", "bid_received_utc", "ask_received_utc"):
        primary[k] = r["primary_" + k]
    q = paired_quote(primary, index.get(key) or {}, at)
    return bool(
        q
        and all(
            str(q[k]) == r[k]
            for k in (
                "book_request_id",
                "book_market_utc",
                "bid_received_utc",
                "ask_received_utc",
                "bid_size",
                "ask_size",
            )
        )
        and all(Decimal(str(q[k])) == Decimal(r[k]) for k in ("bid", "ask"))
    )


def rotate_pairs(index, meta, previous, *, audit_only=None):
    """Carry raw receipts only across a clean rotation. Never refresh their timestamps."""
    old = previous.copy()
    previous.clear()
    required = ("run", "connection_epoch", "phase", "ny_date", "collector_build")
    scope = tuple(meta.get(k) for k in required)
    if (not all(scope) or meta.get("execution_allowed") is not False
            or meta.get("quote_events_dropped") != 0):
        return set()
    start = instant(meta["capture_start_utc"])
    end = instant(meta["capture_end_utc"])
    if meta.get("end_reason") == "ROTATE":
        previous.update(scope=scope, source=meta.get("source_sha256"), end=end, tail={
            k: v for k, v in index.items()
            if start <= instant(k[-1]) and 0 <= (end - instant(k[-1])).total_seconds() <= 2
        })
    # Permit receipt attribution only at the documented 7.6 opening rotation.
    # The previous phase must never supply a usable RTH liquidity observation.
    local = start.astimezone(ZoneInfo("America/New_York"))
    opening = (
        audit_only is not None and scope[2] == "RTH" and scope[4] == "7.6-pulse"
        and local.date().isoformat() == scope[3] and (local.hour, local.minute, local.second) == (9, 30, 0)
        and old.get("scope") == (*scope[:2], "PRE", *scope[3:])
        and old.get("source") and old["source"] == meta.get("source_sha256")
    )
    if (old.get("scope") != scope and not opening) or abs((start - old["end"]).total_seconds()) > 0.1:
        return set()
    carried = set()
    for k, sample in old["tail"].items():
        if k in index:
            index[k] = None
        elif sample and 0 < (start - instant(k[-1])).total_seconds() <= 2:
            index[k] = sample
            carried.add(k)
            if opening:
                audit_only.add(k)
    return carried


def liquidity(z, meta, *, previous_pairs=None):
    from .market_attention import Attention

    attention = Attention()
    version = meta.get("collector_build", "")
    index = paired_index(z, meta) if version else {}
    audit_only = set()
    carried = rotate_pairs(index, meta, previous_pairs, audit_only=audit_only) if previous_pairs is not None else set()
    c = Counter(rows=0, live_trade=0, both_recent=0, joint=0, paired=0)
    totals = Counter()
    ranks = {str(i) for i in range(1, 51)}
    for r in DictReader(TextIOWrapper(z.open("seconds.csv"))):
        previous_phase = False
        if carried and r.get("book_source") == "TICK_BID_ASK" and (
            r["symbol"], int(r["con_id"]), int(r["stream_id"]), r["requested_utc"], r["bid_received_utc"]
        ) in carried:
            totals["prior_archive_pair_rows"] += 1
            previous_phase = (r["symbol"], int(r["con_id"]), int(r["stream_id"]),
                              r["requested_utc"], r["bid_received_utc"]) in audit_only
        # Count observed ranked samples only. Do not infer liquidity from missing rows.
        if r.get("rank") in ranks:
            totals["ranked_rows"] += 1
            if not previous_phase:
                attention.add(r)
            totals["ranked_live"] += int(r["state"] == "LIVE")
            totals["ranked_faults"] += int(
                bool(r["broker_error"])
                or r["feed_conflict"] not in ("", "False")
                or r["market_data_type"] != "1"
            )
        if r["rank"] not in ("1", "2", "3", "4", "5"):
            if r.get("book_source") == "TICK_BID_ASK" and not paired_valid(
                r, index, instant(r["time_utc"]), meta["connection_epoch"]
            ):
                totals["unverified_pairs"] += 1
            continue
        at = instant(r["time_utc"])
        live = r["state"] == "LIVE"
        both = not book_rejection(r["bid_received_utc"], r["ask_received_utc"], at)
        pair = r.get("book_source") == "TICK_BID_ASK"
        c.update(
            dict(
                rows=1,
                live_trade=int(live),
                both_recent=int(both),
                joint=int(live and both),
                paired=int(pair),
            )
        )
        if pair and not paired_valid(r, index, at, meta["connection_epoch"]):
            totals["unverified_pairs"] += 1
            continue
        if previous_phase:
            totals["prior_phase_audit_only"] += 1
            continue
        if (
            not both
            or r["broker_error"]
            or r["feed_conflict"] not in ("", "False")
            or r["market_data_type"] != "1"
        ):
            continue
        bid, ask = float(r["bid"] or 0), float(r["ask"] or 0)
        if not 0 < bid <= ask < 10**10:
            continue
        # paired_valid already established that a replaced primary had stale or missing sides.
        totals["primary_fresh_books"] += int(not pair)
        totals["primary_joint"] += int(live and not pair)
        totals["fresh_books"] += 1
        totals["spread_bps_sum"] += 20000 * (ask - bid) / (ask + bid)
        if live:
            totals["fresh_books_with_trade"] += 1
            totals["paired_with_trade"] += int(pair)
    status = "LEGACY_BASELINE"
    if version == "7.3-focus" or (version in ("7.4-pulse", "7.5-pulse", "7.6-pulse") and meta.get("phase") in ("PRE", "RTH", "AH")):
        status = (
            "COUNTER_MISMATCH"
            if dict(c) != meta.get("focus_clock_counts")
            else "INCOMPLETE_JOURNAL"
            if meta.get("quote_events_dropped") != 0 or totals["unverified_pairs"]
            else "NO_PAIRED_SAMPLES"
            if not c["paired"]
            else "PAIRED_RECEIPTS_MATCHED"
        )
    return dict(clock=dict(c), metrics=dict(totals), validation=status, attention=attention.report())
