"""Explain callback timing without changing the original admission decision."""

from collections import defaultdict
from csv import DictReader
from datetime import timedelta
from decimal import Decimal
from io import TextIOWrapper

from tools.ross.replay_mdc_evidence import audit, stamp


def explain(event, book, volume_times, capture_end):
    clocks = book.get("receipt_clocks", {})
    result = dict(
        execution_allowed=False,
        paired_samples=clocks.get("paired", 0),
        synchronized_samples=clocks.get("synchronized", 0),
    )
    price = book.get("first_price_ready")
    if not price:
        reason = (
            "NO_VALID_SAMPLES"
            if not clocks.get("samples")
            else "NO_RECENT_PAIR"
            if not result["paired_samples"]
            else "NO_PRICE_READY_BOOK"
        )
        return dict(result, stage=reason)
    start = stamp(price["frozen_utc"])
    deadline = stamp(event["bar_close_utc"]) + timedelta(seconds=10)
    if not stamp(event["decision_utc"]) <= start < deadline or start > capture_end:
        raise ValueError("unbound price receipt")
    result.update(
        stage=price.get("sample_issue") or "PRICE_READY",
        price_ready_utc=start.isoformat(),
        remaining_s=(deadline - start).total_seconds(),
    )
    if result["stage"] != "UNALIGNED_RAW_VOLUME":
        return result
    key = event["symbol"], event["con_id"], price["quote_id"]
    later = min((t for t in volume_times.get(key, ()) if start < t <= capture_end), default=None)
    result["next_volume_lag_s"] = (later - start).total_seconds() if later else None
    result["volume_followup"] = (
        "BEFORE_DEADLINE"
        if later and later < deadline
        else "TRUNCATED_WINDOW"
        if capture_end < deadline
        else "AT_OR_AFTER_DEADLINE"
        if later
        else "NO_LATER_RECEIPT_IN_SEGMENT"
    )
    return result


def diagnose(z, meta, events, previous_day):
    if not events:
        return
    if not previous_day:
        for event in events:
            event["diagnostic"] = dict(stage="NO_PRIOR_SESSION", execution_allowed=False)
        return
    books = audit(z.fp, previous_day)["callback_books"]
    times = defaultdict(list)
    bids = defaultdict(list)
    with TextIOWrapper(z.open("quote_events.csv")) as tape:
        for row in DictReader(tape):
            if (
                row["field"] not in ("raw_volume", "bid")
                or row["market_data_type"] != "1"
                or row["feed_conflict"] not in ("", "False")
                or row["broker_error"]
                or int(row["connection_epoch"]) != meta["connection_epoch"]
                or not row["value"]
            ):
                continue
            raw = Decimal(row["value"])
            if row["field"] == "bid":
                if raw.is_finite() and 0 < raw < 10**10:
                    bids[row["symbol"], int(row["con_id"]), int(row["stream_id"])].append(
                        (stamp(row["received_utc"]), raw * 100)
                    )
                continue
            if raw.is_finite() and 0 < raw < 10**18:
                times[row["symbol"], int(row["con_id"]), int(row["stream_id"])].append(
                    stamp(row["received_utc"])
                )
    for event in events:
        book = books.get(event["event_id"])
        if book is None or book["symbol"] != event["symbol"]:
            event["diagnostic"] = dict(stage="NO_MATCHING_REPLAY", execution_allowed=False)
            continue
        if "first_price_ready" in book:
            identity = event["symbol"], event["con_id"], book["first_price_ready"]["quote_id"]
            event["activity_at_price"] = book["recent_activity"]
            event["bid_path"] = excursion(book, bids[identity], stamp(meta["capture_end_utc"]))
            at = stamp(book["first_price_ready"]["frozen_utc"])
            event["bid_coverage"] = quote_coverage(
                bids[identity], at, min(at + timedelta(seconds=120), stamp(meta["capture_end_utc"]))
            )
        event["diagnostic"] = explain(event, book, times, stamp(meta["capture_end_utc"]))


def excursion(book, bids, end):
    """Observed bid moves from the ask until first stop or 120s. No hypothetical fills."""
    price = book["first_price_ready"]
    at = stamp(price["frozen_utc"])
    stop = Decimal(str(book["observed_path"]["stop_cents"]))
    ask = Decimal(str(price["ask_cents"]))
    risk = ask - stop
    if not 0 < stop < ask:
        raise ValueError("risk")
    samples = {}
    limit = min(end, at + timedelta(seconds=120))
    for when, bid in bids:
        if at < when <= limit:
            samples.setdefault(when, set()).add(bid)
    previous = at
    maximum = minimum = None
    delay = {}
    gap = 0
    state = "NO_BIDS"
    for when, values in sorted(samples.items()):
        if len(values) != 1:
            state = "CONFLICT"
            break
        bid = next(iter(values))
        gap = max(gap, (when - previous).total_seconds())
        previous = when
        move = float((bid - ask) / risk)
        maximum = move if maximum is None else max(maximum, move)
        minimum = move if minimum is None else min(minimum, move)
        for level in (1, 2, 3):
            if move >= level:
                delay.setdefault(str(level), (when - at).total_seconds())
        if bid <= stop:
            state = "STOP_SEEN"
            break
        state = "TRUNCATED" if end < at + timedelta(seconds=120) else "WINDOW_ENDED"
    if state not in ("STOP_SEEN", "CONFLICT"):
        gap = max(gap, (limit - previous).total_seconds())
    return dict(
        state=state,
        maximum_bid_r=maximum,
        minimum_bid_r=minimum,
        first_seen_s=delay,
        max_silence_s=gap,
        execution_allowed=False,
    )


def quote_coverage(samples, start, end, seconds=2):
    """Measure bid callback silence. No claim of continuous market coverage or fills."""
    if end < start or seconds <= 0:
        raise ValueError("invalid horizon")
    receipts = sorted({t for t, _ in samples if start < t <= end})
    edges = [start, *receipts, end]
    gaps = [(b - a).total_seconds() for a, b in zip(edges, edges[1:])]
    return dict(
        callbacks=len(receipts),
        max_gap_s=max(gaps),
        gaps_over_threshold=sum(g > seconds for g in gaps),
        silence_beyond_threshold_s=sum(max(0, g - seconds) for g in gaps),
        threshold_s=seconds,
        window_s=(end - start).total_seconds(),
        execution_allowed=False,
    )
