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


def breakout_review(book, bids, journal, end):
    """Causal entry snapshot plus separate forward observations, never execution authority."""
    price = book["first_price_ready"]
    at = stamp(price["frozen_utc"])
    path = book["observed_path"]
    ask, bid = Decimal(str(price["ask_cents"])), Decimal(str(price["bid_cents"]))
    stop = Decimal(str(path["stop_cents"]))
    level = ask - Decimal(str(path["extension_cents"]))
    spread, risk = ask - bid, ask - stop
    out = dict(execution_allowed=False, state="UNVERIFIED", reentry="NOT_ARMED")
    if not 0 < stop < level < ask or not stop < bid < ask or end <= at:
        return out
    prior = [(t, req, field) for t, req, field in journal if t <= at]
    if not prior:
        return out
    request = prior[-1][1]
    eligible = [t for t, req, field in prior if field == "bid" and req == request
                and 0 <= (at - t).total_seconds() <= 2]
    recent = [(t, b) for t, b in bids if t in eligible]
    invalid = any((r != request or f == "FAULT") and 0 <= (at-t).total_seconds() <= 2
                  for t, r, f in prior)
    sufficient = not invalid and len(recent) >= 2 and all(
        a[0] < b[0] for a, b in zip(recent, recent[1:]))
    shock = max([Decimal(0)] + [a[1]-b[1] for a, b in zip(recent, recent[1:])])
    # A stress scenario, not an estimated fill or a trained probability.
    out["entry"] = dict(spread_r=float(spread/risk), extension_r=float((ask-level)/risk),
                        recent_bids=len(recent), trigger_cents=float(level),
                        stress_loss_r=float((risk + max(shock, spread))/risk) if sufficient else None,
                        liquidity="UNKNOWN" if not sufficient else
                        "STRESSED" if max(shock, spread) * 4 >= risk else "OBSERVED")
    if bid <= level:
        out["state"] = "BELOW_AT_ENTRY"
        return out
    last, confirmed, low = at, None, None
    out["state"] = "NO_FIRST_SECOND_BID"
    for when, value in bids:
        if when <= at:
            continue
        elapsed = (when-at).total_seconds()
        if when >= end or elapsed > 10:
            break
        if elapsed > 1 and low is None:
            break
        if not last < when <= last + timedelta(seconds=2) or not value.is_finite() or value <= 0:
            out["reentry"] = "UNVERIFIED"
            break
        last = when
        if elapsed <= 1 and low is None:
            out["state"] = "ABOVE_ON_OBSERVED_BIDS"
            if value <= level:
                low = value
                out.update(state="LOST_LEVEL", loss_after_s=elapsed, loss_bid_cents=float(value),
                           reentry="WAIT_FOR_RECLAIM")
        if value <= stop:
            out["reentry"] = "STOP_INVALIDATED"
            break
        if low is None:
            continue
        low = min(low, value)
        if value <= level:
            confirmed = None
        elif confirmed is None:
            confirmed = (when, value)
        elif (when-confirmed[0]).total_seconds() >= .25 and value > confirmed[1]:
            # Only a structural observation. No executable ask or flat receipt assumed.
            out.update(reentry=("RECLAIM_REQUIRES_FLAT_AND_RISK_REVIEW"
                                if out["entry"]["liquidity"] == "OBSERVED" else "RECLAIM_RISK_BLOCKED"),
                       reclaim_after_s=elapsed, pullback_low_cents=float(low))
            break
    return out


def diagnose(z, meta, events, previous_day):
    if not events:
        return
    if not previous_day:
        for event in events:
            event["diagnostic"] = dict(stage="NO_PRIOR_SESSION", execution_allowed=False)
        return
    books = audit(z.fp, previous_day)["callback_books"]
    active = {(r["symbol"], r["con_id"]) for r in events}
    journal = defaultdict(list)
    with TextIOWrapper(z.open("heartbeat.csv")) as stream:
        beats = [stamp(row["time_utc"]) for row in DictReader(stream)]
    times = defaultdict(list)
    bids = defaultdict(list)
    with TextIOWrapper(z.open("quote_events.csv")) as tape:
        for row in DictReader(tape):
            if (
                int(row["connection_epoch"]) != meta["connection_epoch"]
                or (row["symbol"], int(row["con_id"])) not in active
            ):
                continue
            key = row["symbol"], int(row["con_id"]), int(row["stream_id"])
            received = stamp(row["received_utc"])
            requested = stamp(row["requested_utc"])
            if (
                row["market_data_type"] != "1"
                or row["feed_conflict"] not in ("", "False")
                or row["broker_error"]
                or requested > received
            ):
                journal[key].append((received, requested, "FAULT"))
                continue
            if (
                row["field"] not in ("raw_volume", "bid", "ask", "last", "last_trade_epoch")
                or not row["value"]
            ):
                continue
            raw = Decimal(row["value"])
            if not raw.is_finite() or not 0 < raw < (
                10**10 if row["field"] in ("bid", "ask", "last") else 10**18
            ):
                journal[key].append((received, requested, "FAULT"))
                continue
            journal[key].append((received, requested, row["field"]))
            if row["field"] == "bid":
                bids[key].append((received, raw * 100))
            elif row["field"] == "raw_volume":
                times[key].append(received)
    for event in events:
        book = books.get(event["event_id"])
        if book is None or book["symbol"] != event["symbol"]:
            event["diagnostic"] = dict(stage="NO_MATCHING_REPLAY", execution_allowed=False)
            continue
        if "timing_checks" in book:
            event["timing_checks"] = book["timing_checks"]
        if "timed_handoff" in book:
            event["timed_handoff"] = book["timed_handoff"]
        event["pair_diagnosis"] = pair_diagnosis(book.get("receipt_clocks", {}))
        if "first_price_ready" in book:
            identity = event["symbol"], event["con_id"], book["first_price_ready"]["quote_id"]
            event["activity_at_price"] = book["recent_activity"]
            at = stamp(book["first_price_ready"]["frozen_utc"])
            end = stamp(meta["capture_end_utc"])
            limit = min(at + timedelta(seconds=120), end)
            event["bid_gaps"] = silence_context(bids[identity], journal[identity], beats, at, limit)
            event["bid_coverage"] = quote_coverage(bids[identity], at, limit)
            boundary = stream_boundary(journal[identity], at, limit)
            if "extension_cents" in book.get("observed_path", {}):
                event["breakout_review"] = breakout_review(
                    book, bids[identity], journal[identity], min(end, boundary) if boundary else end)
            event["bid_path"] = excursion(
                book,
                [p for p in bids[identity] if boundary is None or p[0] < boundary],
                min(end, boundary) if boundary else end,
            )
            if boundary is not None:
                event["observation_cutoff"] = boundary.isoformat()
                event["diagnostic"] = explain(
                    event, book, {identity: [t for t in times[identity] if t < boundary]}, boundary
                )
                continue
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


def pair_diagnosis(clocks):
    """Preserve per-side evidence without joining different snapshots."""
    if not clocks.get("samples"):
        return "NO_SAMPLE"
    if clocks.get("paired"):
        return "BOTH_RECENT"
    bid = clocks.get("bid", {}).get("fresh", 0)
    ask = clocks.get("ask", {}).get("fresh", 0)
    if bid and ask:
        return "SEPARATE_FRESHNESS_WINDOWS"
    if bid:
        return "ASK_NOT_RECENT"
    if ask:
        return "BID_NOT_RECENT"
    return "NEITHER_RECENT"


def silence_context(bids, journal, beats, start, end, seconds=2):
    """Explain excess bid silence from other evidence. Never refresh the bid."""
    if end < start or seconds <= 0:
        raise ValueError("invalid horizon")
    edges = [start, *sorted({t for t, _ in bids if start < t < end}), end]
    rows = []
    for a, b in zip(edges, edges[1:]):
        duration = (b - a).total_seconds()
        if duration <= seconds:
            continue
        ticks = [(t, requested, field) for t, requested, field in journal if a <= t <= b]
        before = [(t, requested) for t, requested, _ in journal if t <= a]
        requests = {req for _, req, _ in ticks}
        if before:
            last = max(t for t, _ in before)
            requests.update(req for t, req in before if t == last)
        inside = [field for t, _, field in ticks if a < t < b]
        clocks = [a, *sorted(t for t in beats if a < t < b), b]
        missed = any((y - x).total_seconds() > seconds for x, y in zip(clocks, clocks[1:]))
        if len(requests) > 1:
            reason = "SUBSCRIPTION_CHANGE"
        elif any(field == "FAULT" for _, _, field in ticks):
            reason = "FEED_WARNING"
        elif missed:
            reason = "HEARTBEAT_GAP"
        elif "ask" in inside:
            reason = "ASK_RECEIVED"
        elif any(k in inside for k in ("last", "last_trade_epoch", "raw_volume")):
            reason = "TRADE_OR_VOLUME_RECEIVED"
        else:
            reason = "NO_CORROBORATING_CALLBACK"
        rows.append(
            dict(
                start=a.isoformat(),
                end=b.isoformat(),
                seconds=duration,
                reason=reason,
                heartbeat_gap=missed,
                ask_callbacks=inside.count("ask"),
                trade_or_volume_callbacks=sum(
                    k in ("last", "last_trade_epoch", "raw_volume") for k in inside
                ),
            )
        )
    return rows


def stream_boundary(journal, at, limit):
    # Never combine post-warning or re-request callbacks with the earlier price path.
    before = [(t, r, kind) for t, r, kind in journal if t <= at]
    if not before:
        return at
    latest = max(t for t, _, _ in before)
    requests = {r for t, r, _ in before if t == latest}
    if len(requests) != 1 or any(t == latest and kind == "FAULT" for t, _, kind in before):
        return at
    return min(
        (t for t, r, kind in journal if at < t <= limit and (kind == "FAULT" or r not in requests)),
        default=None,
    )
