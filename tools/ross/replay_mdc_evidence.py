"""Run python -m tools.ross.replay_mdc_evidence YYYYMMDD archive.zip [...]
Supply the previous completed session date. No network, order or selection authority.
"""
from collections import defaultdict
import csv
from datetime import datetime, time, timedelta
from decimal import Decimal, localcontext
from io import TextIOWrapper
import json
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from src.strategies.ross_momentum.observation_callbacks import _FIELDS, _measure
from src.strategies.ross_momentum.observation_feed import FocusBars
from src.strategies.ross_momentum.observation_replay import stamp
from src.strategies.ross_momentum.observation_reports import exit_review
from src.strategies.ross_momentum.observation_selection import _daily_volumes
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream

NY = ZoneInfo("America/New_York")


def volume_point(daily, minute, prior):
    """Compare closed RTH minute totals with the independent daily bar request.
    Both are IBKR TRADES. Neither certifies tick 8 or a matched-clock ratio.
    """
    for row, kind, size, fmt, rth in ((daily, "daily", "1 day", 1, 1), (minute, "minute", "1 min", 2, 0)):
        if type(row.get("use_rth")) is not int or type(row.get("format_date")) is not int:
            return None
        if (row["kind"], row["bar_size"], row["format_date"], row["use_rth"],
                row["what"], row["state"]) != (kind, size, fmt, rth, "TRADES", "COMPLETE"):
            return None
        if stamp(row["requested_utc"]) > stamp(row["ended_utc"]):
            return None
        if any(not stamp(row["requested_utc"]) <= stamp(i["received_utc"]) <= stamp(row["ended_utc"])
               for i in row["items"]):
            return None
    if (daily["symbol"], daily["con_id"]) != (minute["symbol"], minute["con_id"]):
        return None
    day = stamp(minute["requested_utc"]).astimezone(NY).date()
    if (day.weekday() >= 5
            or any(stamp(row["ended_utc"]).astimezone(NY).date() != day for row in (daily, minute))
            or any(i["date"] > day.strftime("%Y%m%d") for i in daily["items"])
            or stamp(daily["requested_utc"]).astimezone(NY).date() != day
            or not prior < day.strftime("%Y%m%d")):
        return None
    opened = int(datetime.combine(day, time(9, 30), NY).timestamp())
    cutoff = int(min(stamp(r["requested_utc"]).timestamp() for r in (daily, minute))) // 60 * 60
    if not opened < cutoff <= opened + 390*60:
        return None
    history = _daily_volumes(daily, prior, 20, research=True)
    if (not history or history[0][0] != prior
            or any(prior < i["date"] < day.strftime("%Y%m%d") for i in daily["items"])):
        return None
    current = [i for i in daily["items"] if i["date"] == day.strftime("%Y%m%d")]
    if len(current) != 1:
        return None
    values = {}
    for bar in minute["items"]:
        start = int(bar["date"])
        if opened <= start < cutoff:
            v = Decimal(str(bar["volume"]))
            if start in values or start % 60 or not v.is_finite() or not 0 <= v < 10**18:
                return None
            values[start] = v
    if len(values) != (cutoff-opened)//60:
        return None
    with localcontext() as ctx:
        ctx.prec = 45
        total = sum(values.values())
        baseline = sum(v for _, v in history)
        partial = Decimal(str(current[0]["volume"]))
        if not partial.is_finite() or not 0 <= partial < 10**18:
            return None
        return dict(symbol=daily["symbol"], con_id=daily["con_id"], closed_minutes=len(values),
                    available_utc=max(stamp(r["ended_utc"]) for r in (daily, minute)).astimezone(ZoneInfo("UTC")).isoformat(),
                    closed_through_utc=datetime.fromtimestamp(cutoff, ZoneInfo("UTC")).isoformat(),
                    daily_request_lag_s=stamp(daily["requested_utc"]).timestamp()-cutoff,
                    minute_request_lag_s=stamp(minute["requested_utc"]).timestamp()-cutoff,
                    session=day.isoformat(), basis="RTH_CLOSED_MINUTES_OVER_FULL_DAY_ADV20",
                    prior_dates=[d for d, _ in history], adv20=str(baseline/20),
                    rth_volume=str(total), rvol=str(total*20/baseline), at_least_5x=total*20 >= 5*baseline,
                    daily_below_closed=partial < total, partial_daily_minus_closed=str(partial-total), tick8_verified=False,
                    execution_allowed=False)


def archive_snapshot(row, epoch):
    """Decode strict CSV flags once before either sampling strategy sees the book."""
    return dict(row, connection_epoch=epoch, con_id=int(row["con_id"]), stream_id=int(row["stream_id"]),
                feed_conflict=row["feed_conflict"] not in ("", "False"),
                market_data_type=int(row["market_data_type"] or 0))


def receipt_clocks(report, feed, rows, at):
    """Measure simultaneous freshness, without joining different snapshots or changing the gate."""
    for key, (stream, trigger, finished) in feed.waiting.items():
        if (stream.request_id not in feed.active or at < stamp(finished)
                or at >= stamp(trigger["bar_close_utc"]) + timedelta(seconds=10)):
            continue
        for row in rows:
            if ((row.get("symbol"), row.get("con_id")) != (stream.symbol, stream.con_id)
                    or row.get("connection_epoch") != stream.epoch
                    or row.get("market_data_type") != 1 or row.get("broker_error")
                    or row.get("feed_conflict")):
                continue
            try:
                if stamp(row["time_utc"]) != at:
                    continue
                requested = stamp(row["requested_utc"])
            except (TypeError, KeyError, ValueError):
                continue
            stats = report[key].setdefault("receipt_clocks", dict(samples=0, paired=0, synchronized=0))
            stats["samples"] += 1
            fresh = set()
            for field in ("bid", "ask", "last_trade_epoch", "raw_volume"):
                counts = stats.setdefault(field, dict(fresh=0, stale=0, invalid=0))
                try:
                    received = stamp(row[field + "_received_utc"])
                    if not requested <= received <= at or row.get(field) in ("", None):
                        raise ValueError
                    age = (at - received).total_seconds()
                except (TypeError, KeyError, ValueError):
                    counts["invalid"] += 1
                    continue
                counts["min_age_s"] = min(age, counts.get("min_age_s", age))
                if age <= 2:
                    fresh.add(field)
                    counts["fresh"] += 1
                else:
                    counts["stale"] += 1
            if {"bid", "ask"} <= fresh:
                stats["paired"] += 1
                if len(fresh) == 4:
                    stats["synchronized"] += 1


def replay_books(journal, snapshots, epoch, *, timing=False):
    """Reuse the real gate. Count missing evidence independently from price eligibility."""
    feed = FocusBars(None, None)
    pending = []
    retired = {}
    bindings = {}
    for review in journal:
        if review["kind"] in ("CANCEL", "IB_ERROR", "CHART_REVIEW"):
            if review["connection_epoch"] != epoch or review["execution_allowed"] is not False:
                raise ValueError("invalid lifecycle scope")
            rid = review["request_id"]
            identity = review["symbol"], review["con_id"]
            if bindings.setdefault(rid, identity) != identity:
                raise ValueError("changed focus identity")
            if review["kind"] != "CHART_REVIEW":
                when = stamp(review["received_utc"])
                retired[rid] = min(when, retired.get(rid, when))
                continue
        if review["kind"] != "CHART_REVIEW" or review["risk_off"]:
            continue
        for t in review["triggers"]:
            if t["bar_close_utc"] == review["bar_close_utc"]:
                pending.append((stamp(review["finished_utc"]), t, review))
    pending.sort(key=lambda x: x[0], reverse=True)
    report = {}
    try:
        # Retire at the callback timestamp, even with no subsequent quote.
        # At equal times retirement wins. A late review cannot revive its request.
        from heapq import merge
        boundaries = ((at, ()) for at in sorted(set(retired.values())))
        for at, rows in merge(boundaries, snapshots, key=lambda pair: pair[0]):
            while pending and pending[-1][0] <= at:
                finished, t, r = pending.pop()
                rid, key = r["request_id"], t["event_id"]
                if key in report:
                    raise ValueError("duplicate trigger")
                stream = ClosedTradeStream(r["symbol"], r["con_id"], rid, epoch)
                feed.active[rid] = stream
                feed.waiting[key] = (stream, t, finished.isoformat())
                report[key] = dict(symbol=r["symbol"], state="CENSORED", execution_allowed=False)
            for rid in tuple(feed.active):
                if rid in retired and retired[rid] <= at:
                    del feed.active[rid]
            receipt_clocks(report, feed, rows, at)
            if timing:
                feed.quotes(rows, at, timing_source=volume_timing)
            else:
                feed.quotes(rows, at, complete_sample=complete_sample)
            for event in feed.drain():
                result = report[event["event_id"]]
                result["checks"] = event["book_checks"]
                if "admission_block" in event:
                    result["block"] = event["admission_block"]
                    result["terminal_reason"] = event["terminal_reason"]
                if event["kind"] in ("BOOK_WAIT_SAMPLE", "FRESH_BOOK_STUDY"):
                    result.setdefault("first_price_ready", {k: event[k] for k in
                                      ("frozen_utc", "lag_seconds", "bid_cents", "ask_cents", "quote_id", "sample_issue", "sample_clocks")})
                if timing and event["kind"] == "FRESH_BOOK_STUDY":
                    result["handoff"] = {k: event[k] for k in (
                        "frozen_utc", "lag_seconds", "bid_cents", "ask_cents", "quote_id", "volume_source")}
                if event["kind"] not in ("BOOK_WAIT_SAMPLE", "ASK_NOT_ABOVE_TRIGGER"):
                    result["state"] = event["kind"]
        for _, trigger, review in pending:
            report[trigger["event_id"]] = dict(symbol=review["symbol"], state="NO_LATER_SAMPLE",
                                                execution_allowed=False)
        return report
    finally:
        feed.active.clear()
        feed.close()


def complete_sample(row):
    """Replay the collector's LAST and volume timing requirement only."""
    if row.get("state") != "LIVE":
        return False
    trade = int(row["last_trade_epoch"])
    frozen = stamp(row["time_utc"])
    for k in ("raw_volume", "last"):
        if not row.get(k) or not row.get(k+"_received_utc"):
            return False
        value = Decimal(str(row[k]))
        if not value.is_finite() or value <= 0:
            return False
        if not trade <= stamp(row[k+"_received_utc"]).timestamp() <= frozen.timestamp():
            return False
    return True


def bid_warning(trade, events):
    """An adverse bid is a warning, never a fill. Use only a stop already armed."""
    entry = stamp(trade["entry_utc"])
    end = stamp(trade["exit_utc"]) if trade.get("exit_utc") else None
    stop = trade["stop_cents"]
    raises = [e for e in trade["stop_events"] if e["kind"] in ("TRAIL_RAISED", "BREAKEVEN_RAISED")]
    for at, price in events:
        if at <= entry or (end and at > end):
            continue
        while raises and stamp(raises[0]["utc"]) < at:
            stop = max(stop, raises.pop(0)["stop_cents"])
        if price <= stop:
            return dict(at=at.isoformat(), stop_cents=stop, bid_cents=str(price),
                        seconds_before_sampled_exit=(end-at).total_seconds() if end else None,
                        execution_allowed=False)
    return None


def bar_units(journal, history, epoch):
    """Match complete 12 x 5s blocks to later 1m TRADES. Never transfer scale to tick 8."""
    blocks, reference = defaultdict(dict), {}
    for b in journal:
        if b["kind"] != "TRADES_5S" or b["connection_epoch"] != epoch:
            continue
        t = int(b["start"])
        if t % 5 or stamp(b["received_utc"]).timestamp() < t + 5:
            continue
        key = b["symbol"], b["con_id"], t - t % 60
        part = blocks[key]
        value = (b["request_id"], Decimal(str(b["volume"])))
        part[t] = value if part.get(t, value) == value else None
    for row in history:
        if (row["kind"], row["state"], row.get("what"), row.get("bar_size"),
                row.get("format_date"), row.get("use_rth")) != ("minute", "COMPLETE", "TRADES", "1 min", 2, 0):
            continue
        requested, ended = stamp(row["requested_utc"]), stamp(row["ended_utc"])
        if requested > ended or row.get("connection_epoch", epoch) != epoch:
            continue
        for i in row["items"]:
            t = int(i["date"])
            key = row["symbol"], row["con_id"], t
            if (key not in blocks or t + 60 > requested.timestamp()
                    or not requested <= stamp(i["received_utc"]) <= ended):
                continue
            value = Decimal(str(i["volume"]))
            reference[key] = value if reference.get(key, value) == value else None
    stats = defaultdict(lambda: dict(equal=0, times100=0, divide100=0, other=0, unusable=0))
    for (symbol, cid, start), ref in reference.items():
        samples = blocks[symbol, cid, start]
        result = stats[f"{symbol}/{cid}"]
        if (len(samples) != 12 or not ref or not ref.is_finite() or ref <= 0
                or not all(samples.values()) or len({r for r, _ in samples.values()}) != 1
                or any(not v.is_finite() or v < 0 for _, v in samples.values())):
            result["unusable"] += 1
            continue
        total = sum(v for _, v in samples.values())
        key = ("equal" if total == ref else "times100" if total*100 == ref
               else "divide100" if total == ref*100 else "other")
        result[key] += 1
    return dict(stats)


def event_samples(snapshots, updates):
    """Replay intra-second changes using the last known subscription and feed receipt.
    Discard tied callback groups with conflicting values. Only research the timing benefit.
    """
    from itertools import groupby
    latest = {}
    source = iter(snapshots)
    head = next(source, None)
    for at, batch in groupby(updates, key=lambda u: u[0]):
        while head and head[0] < at:
            for row in head[1]:
                primary = dict(row)
                # Incremental primary ticks cannot extend an atomic secondary quote.
                if primary.get("book_source") == "TICK_BID_ASK":
                    for key in ("bid", "ask", "bid_received_utc", "ask_received_utc"):
                        primary[key] = row.get("primary_" + key)
                    for key in ("book_source", "book_market_utc", "book_request_id", "bid_size", "ask_size"):
                        primary.pop(key, None)
                latest[row["stream_id"]] = primary
            head = next(source, None)
        changed, seen, conflict = set(), {}, set()
        for _, stream, symbol, cid, request, field, value, good in batch:
            row = latest.get(stream)
            if (not row or (row["symbol"], row["con_id"]) != (symbol, cid)
                    or stamp(row["requested_utc"]) != stamp(request)):
                continue
            if not good:
                latest.pop(stream, None)
                continue
            if field not in ("bid", "ask", "last", "last_trade_epoch", "raw_volume"):
                continue
            if seen.setdefault((stream, field), value) != value:
                conflict.add(stream)
            row[field] = value
            row[field+"_received_utc"] = at.isoformat()
            row["time_utc"] = at.isoformat()
            changed.add(stream)
        for stream in conflict:
            latest.pop(stream, None)
        if changed:
            yield at, [latest[k].copy() for k in sorted(changed) if k in latest]


def timed_samples(snapshots, updates):
    """Bind the latest observed print to its own subscription without renewing the book."""
    from itertools import groupby
    from src.strategies.ross_momentum.observation_pulse import validated_print

    latest = {}
    groups = iter(groupby(updates, key=lambda item: item[0]))
    head = next(groups, None)
    for at, rows in snapshots:
        while head and head[0] <= at:
            received, batch = head
            seen, invalid = set(), set()
            for _, stream, symbol, cid, request, field, value, good in batch:
                key = stream, symbol, cid, stamp(request)
                if not good or field == "rt_rejected":
                    invalid.add(key)
                elif field == "rt_volume":
                    if key in seen:
                        invalid.add(key)
                    seen.add(key)
                    try:
                        data = validated_print(value, received)
                        old = latest.get(key)
                        if (not data["fresh"] or Decimal(data["size_raw"]) <= 0
                                or Decimal(data["volume_raw"]) < Decimal(data["size_raw"])
                                or received < key[-1]
                                or (old and (data["market_ms"] < old[1]["market_ms"]
                                    or Decimal(data["volume_raw"]) <= Decimal(old[1]["volume_raw"])))):
                            invalid.add(key)
                        else:
                            latest[key] = received, data
                    except (ValueError, KeyError, TypeError, ArithmeticError):
                        invalid.add(key)
            for key in invalid:
                latest.pop(key, None)
            head = next(groups, None)
        yield at, [dict(row, volume_print=latest.get((
            row["stream_id"], row["symbol"], row["con_id"], stamp(row["requested_utc"])
        ))) for row in rows]


def volume_timing(row, decision):
    """SIM timing only. Never convert tick 48 into tick 8 or a verified RVOL numerator."""
    from src.strategies.ross_momentum.observation_selection import fresh_last

    try:
        if complete_sample(row) and stamp(row["raw_volume_received_utc"]) >= decision:
            return "TICK8", None
        if not row.get("volume_print"):
            return None, "NO_VALID_PRINT"
        at = stamp(row["time_utc"])
        received, data = row["volume_print"]
        if not max(decision, stamp(row["market_data_type_received_utc"])) <= received <= at:
            return None, "PRINT_OUTSIDE_DECISION"
        if data["market_ms"] // 1000 != int(row["last_trade_epoch"]):
            return None, "PRINT_SECOND_MISMATCH"
        if Decimal(data["price"]) != Decimal(str(row["last"])):
            return None, "PRINT_PRICE_MISMATCH"
        sample = dict(row, last=float(row["last"]), frozen_utc=row["time_utc"])
        if row["state"] != "LIVE" or not fresh_last(sample, at):
            return None, "LAST_NOT_FRESH"
        return "RTVOLUME", None
    except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
        return None, "INVALID_TIMING_FIELDS"


def tick_intervals(ticks, history):
    """Compare changes within one stream, using only receipts on/before minute edges.

    Receipt time is not trade time. These comparisons cannot establish TWS units.
    """
    latest = {}
    for (symbol, cid, stream), updates in ticks.items():
        # Preserve callback order. A reset between the two edges invalidates
        # the delta even when volume subsequently recovers above its old high.
        edges = {}
        previous = None
        segment = 0
        for at, raw in updates:
            if at.utcoffset() is None or not Decimal(raw).is_finite() or raw <= 0:
                break
            when = at.timestamp()
            if previous:
                last, before = previous
                if when < last or (when == last and raw != before):
                    break
                if raw < before:
                    segment += 1
            previous = when, raw
            edge = (int(when)//60 + int(when % 60 != 0))*60
            if 0 <= edge-when <= 2:
                edges[symbol, cid, stream, edge] = (when, raw, segment)
        else:
            latest.update(edges)
    historical = {}
    for row in history:
        if (row["kind"], row["state"], row.get("what"), row.get("bar_size"),
                row.get("format_date"), row.get("use_rth")) != ("minute", "COMPLETE", "TRADES", "1 min", 2, 0):
            continue
        requested = stamp(row["requested_utc"])
        if requested > stamp(row["ended_utc"]):
            continue
        for bar in row["items"]:
            start = int(bar["date"])
            if (start+60 > requested.timestamp() or not bar.get("received_utc")
                    or not requested <= stamp(bar["received_utc"]) <= stamp(row["ended_utc"])):
                continue
            k = row["symbol"], row["con_id"], start
            v = Decimal(str(bar["volume"]))
            historical[k] = v if historical.get(k, v) == v else None
    output = []
    for (symbol, cid, stream, start), (t, v, segment) in latest.items():
        end = latest.get((symbol, cid, stream, start+60))
        ref = historical.get((symbol, cid, start))
        if not end or end[2] != segment or not ref or not ref.is_finite() or ref <= 0 or end[1] < v:
            continue
        local = datetime.fromtimestamp(start, NY)
        # Avoid pairing an opening reset with a receipt from the prior session.
        if local.minute == 0 and local.hour in (0, 4, 13, 16, 20) or (local.hour, local.minute) == (9, 30):
            continue
        output.append(dict(symbol=symbol, con_id=cid, stream=stream, start=start,
                           start_age_s=start-t, end_age_s=start+60-end[0],
                           raw_delta=str(end[1]-v), historical=str(ref), flat_counter=end[1] == v,
                           raw_per_historical=str((end[1]-v)/ref), tick8_verified=False))
    return output


def tick_cohorts(intervals):
    """Separate benchmark streams from other symbols. Never emit a correction factor."""
    from statistics import median
    groups = defaultdict(list)
    for item in intervals:
        label = "SPY_QQQ" if item["symbol"] in ("SPY", "QQQ") else "OTHER"
        local = datetime.fromtimestamp(item["start"], NY)
        # Wall-clock bins only. Do not assume an exchange calendar or normal close.
        clock = "BEFORE_0930" if local.time() < time(9, 30) else (
            "0930_TO_1600" if local.time() < time(16) else "AFTER_1600")
        groups[local.date().isoformat(), clock, label].append(item)
    output = []
    for (day, clock, label), rows in sorted(groups.items()):
        ratios = [Decimal(row["raw_per_historical"]) for row in rows]
        output.append(dict(day=day, new_york_clock=clock, group=label, observations=len(rows),
                           contracts=len({row["con_id"] for row in rows}),
                           median_raw_per_historical=str(median(ratios)),
                           exact=sum(Decimal(r["raw_delta"]) == Decimal(r["historical"]) for r in rows),
                           tick8_verified=False, execution_allowed=False))
    return output


def quote_path(book, trigger, events):
    """Observe a price path without opening a position or assuming a fill."""
    start = stamp(book["frozen_utc"])
    ask, bid = book["ask_cents"], book["bid_cents"]
    stop = trigger["stop_cents"]
    if not 0 < stop < bid <= ask or ask <= trigger["trigger_cents"]:
        raise ValueError("invalid price-ready observation")
    risk = ask - stop
    target = ask + 2*risk
    result = dict(status="NO_LATER_BID", spread_cents=ask-bid, risk_cents=risk,
                  spread_r=(ask-bid)/risk, extension_cents=ask-trigger["trigger_cents"],
                  target_cents=target, stop_cents=stop, bid_count=0, execution_allowed=False)
    previous = start
    for at, price in events:
        if at <= start:
            continue
        age = (at-start).total_seconds()
        if age > 120:
            break
        if at < previous or not 0 < price < 10**12:
            raise ValueError("invalid bid path")
        result["bid_count"] += 1
        result["max_bid_interval_s"] = max(result.get("max_bid_interval_s", 0), (at-previous).total_seconds())
        result["last_bid_after_s"] = age
        previous = at
        if price <= stop or price >= target:
            result.update(status="STOP_OBSERVED" if price <= stop else "TWO_R_OBSERVED",
                          observed_bid_cents=str(price))
            break
        result["status"] = "NO_BOUNDARY_OBSERVED"
    return result


def open_bid_coverage(trade, stream, events, capture_end):
    """Compare direct SIM evidence with the current 120-second policy horizon.
    A callback is not an executable book. Never infer a sale from this comparison.
    """
    if trade.get("exit_utc"):
        return None
    if not stream:
        return "UNKNOWN_ENTRY_STREAM"
    start, end = stamp(trade["entry_utc"]), stamp(capture_end)
    deadline = start + timedelta(seconds=120)
    if end < deadline:
        return "WINDOW_BEFORE_DEADLINE"
    if any(deadline <= at <= end for at, _ in events):
        return "BID_AT_OR_AFTER_DEADLINE"
    if any(start < at < deadline for at, _ in events):
        return "ONLY_EARLY_BIDS"
    return "NO_POSITION_BID"


def exit_evidence(trade, entry_stream, exit_row, events):
    """Require a matching bid callback before calling a sampled exit corroborated."""
    if not trade.get("exit_utc"):
        return "OPEN_SAMPLE"
    if not entry_stream or not exit_row or not exit_row.get("bid_received_utc"):
        return "NO_EXIT_SNAPSHOT"
    if int(exit_row["stream_id"]) != entry_stream:
        return "SUBSCRIPTION_CHANGED"
    at = stamp(exit_row["bid_received_utc"])
    if not stamp(trade["entry_utc"]) < at <= stamp(trade["exit_utc"]):
        return "OUTSIDE_POSITION"
    if (exit_row.get("broker_error") or exit_row.get("feed_conflict") not in ("", "False")
            or exit_row.get("market_data_type") != "1"
            or Decimal(exit_row["bid"])*100 != trade["bid_cents"]):
        return "INVALID_SNAPSHOT"
    same_ms = {price for when, price in events if when.isoformat(timespec="milliseconds")
               == at.isoformat(timespec="milliseconds") and when <= stamp(trade["exit_utc"])}
    if not same_ms:
        return "NO_MATCHING_CALLBACK"
    return "MATCHED_BID" if same_ms == {trade["bid_cents"]} else "AMBIGUOUS_BID"


def continuity(journal, history):
    starts, counts = {}, defaultdict(int)
    minutes = defaultdict(list)
    for item in history:
        if (item["kind"], item["state"], item.get("bar_size"), item.get("what"),
                item.get("use_rth"), item.get("format_date")) != ("minute", "COMPLETE", "1 min", "TRADES", 0, 2):
            continue
        requested, ended = stamp(item["requested_utc"]), stamp(item["ended_utc"])
        for bar in item["items"]:
            start = int(bar["date"])
            if (start+60 <= requested.timestamp() and requested <= stamp(bar["received_utc"]) <= ended
                    and Decimal(str(bar["volume"])) > 0):
                minutes[item["symbol"], item["con_id"], start].append(ended)
    for row in journal:
        key = row["connection_epoch"], row["request_id"], row["con_id"]
        if row["kind"] == "TRADES_5S":
            starts.setdefault(key, int(row["start"]))
        elif row["kind"] == "REVIEW_BLOCKED" and row.get("detail") == "missing current 1m":
            close = stamp(row["bar_close_utc"]).timestamp()
            previous = int(close//60)*60-60
            available = minutes.get((row["symbol"], row["con_id"], previous), ())
            finished = stamp(row["finished_utc"])
            if available and min(available).timestamp() <= close:
                counts["minute_received_before_close"] += 1
            elif available and min(available) <= finished:
                counts["minute_received_during_review"] += 1
            else:
                counts["no_minute_by_review"] += 1
            elapsed = close-starts[key] if key in starts else None
            if elapsed is None or elapsed < 0:
                counts["unknown"] += 1
            else:
                counts["first_120s_observed" if elapsed < 120 else "later"] += 1
    return dict(counts)


def recent_activity(journal, review, book):
    """Latest fully received five-second interval at price readiness. Never a daily total."""
    at = stamp(book["frozen_utc"])
    scope = ("connection_epoch", "request_id", "symbol", "con_id")
    samples = {}
    for row in journal:
        if row["kind"] != "TRADES_5S" or any(row.get(k) != review[k] for k in scope):
            continue
        receipt = stamp(row["received_utc"])
        if receipt > at or row.get("execution_allowed") is not False:
            continue
        start = int(row["start"])
        age = at.timestamp() - (start + 5)
        if start % 5 or not 0 <= age < 10 or receipt.timestamp() < start + 5:
            continue
        raw = Decimal(str(row["volume"]))
        if not raw.is_finite() or not 0 <= raw < 10**15 or raw != int(raw):
            continue
        value = (int(raw), tuple(row["ohlc"]))
        if samples.setdefault(start, value) != value:
            return dict(status="CONFLICT", execution_allowed=False)
    if not samples:
        return dict(status="NO_RECENT_BAR", execution_allowed=False)
    latest = max(samples)
    return dict(status="OBSERVED", start=latest, interval_volume=samples[latest][0],
                close_age_ms=round((at.timestamp()-latest-5)*1000, 3),
                execution_allowed=False)


def research_path(book, review, trigger, combined, epoch):
    """Isolated counterfactual only. Original gate verdict stays in callback_books."""
    from src.market_data.candidate_identity import CandidateIdentity
    from src.strategies.ross_momentum.observation_replay import usable
    from src.strategies.ross_momentum.observation_management import (
        Plan,
        Selection,
        _bound,
        compare_exits,
    )

    info = dict(
        lane="INDEPENDENT_FOCUS_SIM",
        execution_allowed=False,
        selection_verified=False,
        one_share_fixture=True,
        broker_fill=False,
        state="NO_BOUND_ENTRY",
    )
    start = stamp(book["frozen_utc"])
    closed = stamp(trigger["bar_close_utc"])
    finished = stamp(review["finished_utc"])
    if not closed <= finished <= start < closed + timedelta(seconds=10) or review["risk_off"]:
        return info
    stock = CandidateIdentity(review["symbol"], con_id=review["con_id"], currency="USD")
    connection = datetime.fromtimestamp(epoch // 10**9, ZoneInfo("UTC")).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000
    )
    path = []
    requested = None
    interruption = None
    for at in sorted(combined):
        if at < start:
            continue
        if at > start + timedelta(seconds=150):
            break
        candidates = []
        for row in combined[at]:
            if (
                row.get("symbol"),
                row.get("con_id"),
                row.get("stream_id"),
                row.get("connection_epoch"),
            ) != (stock.symbol, stock.con_id, book["quote_id"], epoch):
                continue
            if row.get("broker_error") or row.get("feed_conflict") or row.get("market_data_type") != 1:
                interruption = "INTERRUPTED_BOOK"
                break
            if requested is not None and row["requested_utc"] != requested:
                interruption = "SUBSCRIPTION_CHANGED"
                break
            q = dict(
                row,
                request_id=len(path) + 1,
                frozen_utc=row["time_utc"],
                connection_start_utc=connection.isoformat(),
            )
            try:
                quote = usable(dict(q, direct_quote=q), direct=True)
                if quote and quote[0] == at and _bound(stock, quote):
                    candidates.append(quote)
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
        if interruption:
            break
        if not candidates:
            if at == start:
                return info
            continue
        if len({(x[1], x[2], x[3]["requested_utc"]) for x in candidates}) != 1:
            interruption = "AMBIGUOUS_BOOK"
            break
        tick = candidates[0]
        if at == start:
            if (
                tick[1:3] != (book["bid_cents"], book["ask_cents"])
                or min(stamp(tick[3][k + "_received_utc"]) for k in ("bid", "ask", "last_trade_epoch"))
                < finished
            ):
                return info
            requested = tick[3]["requested_utc"]
        if requested is None:
            return info
        path.append(tick)
    # A later interruption censors open policies. Preserve earlier observed exits.
    if interruption:
        info["path_end_reason"] = interruption
    if not path:
        return dict(info, state=interruption or info["state"])
    selection = Selection()
    selection.refresh([stock])
    plan = Plan(
        stock,
        trigger["event_id"],
        selection.sources(stock),
        int(closed.timestamp()),
        int(closed.timestamp()) + 10,
        trigger["trigger_cents"],
        trigger["stop_cents"],
        book["ask_cents"],
        1,
        family=trigger["family"],
    )
    study = compare_exits(stock, path, plan, include_3r=True)
    return dict(info, state=study["state"], comparison=study)


def check_capture(m):
    """Only replay ordinary, order-disabled windows with complete callback tapes."""
    version = m.get("collector_version")
    if (
        m.get("execution_allowed") is not False
        or version not in ("6.0", "7.0")
        or type(m.get("quote_events_dropped")) is not int
        or m["quote_events_dropped"] != 0
    ):
        raise ValueError("incomplete or incompatible recording")
    if version == "7.0" and (
        m.get("research_mode") != "ROSS_READ_ONLY" or m.get("phase") not in ("PRE", "RTH", "AH")
    ):
        raise ValueError("raw or unsupported V7 window cannot supply Ross decisions")


def audit(path, prior):
    with ZipFile(path) as z:
        if len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("ambiguous ZIP")
        m = json.loads(z.read("metadata.json"))
        check_capture(m)
        epoch = m["connection_epoch"]
        history = [row for row in json.loads(z.read("history.json"))
                   if row.get("connection_epoch", epoch) == epoch]
        points = {}
        for d in history:
            if d["kind"] != "daily":
                continue
            for minute in history:
                if minute["kind"] == "minute" and minute["con_id"] == d["con_id"]:
                    point = volume_point(d, minute, prior)
                    if point:
                        key = point["symbol"], point["con_id"], point["session"], point["closed_minutes"]
                        if key not in points or point["available_utc"] < points[key]["available_utc"]:
                            points[key] = point
        journal = list(map(json.loads, z.open("focus_bars.jsonl")))
        scales = bar_units(journal, history, epoch)
        reviews = [x for x in journal
                   if x["kind"] == "CHART_REVIEW" and x["triggers"]]
        trades = [x for x in map(json.loads, z.open("ross_tests.jsonl"))
                  if x["lane"] == "E3_DIRECT_SIM" and x.get("entry_utc")]
        contracts = {(r["symbol"], r["con_id"]) for r in reviews + trades}
        groups = defaultdict(list)
        entries = {}
        exit_rows = {}
        ends = {(t["symbol"], t["con_id"], stamp(t["exit_utc"])) for t in trades if t.get("exit_utc")}
        for r in csv.DictReader(TextIOWrapper(z.open("seconds.csv"))):
            identity = r["symbol"], int(r["con_id"])
            if identity not in contracts or not r["stream_id"]:
                continue
            at = stamp(r["time_utc"])
            stream = int(r["stream_id"])
            if identity + (at,) in entries:
                raise ValueError("ambiguous snapshot")
            entries[identity + (at,)] = stream
            if identity + (at,) in ends:
                exit_rows[identity + (at,)] = r
            groups[at].append(archive_snapshot(r, epoch))
        books = replay_books(journal, sorted(groups.items()), epoch)
        bids = defaultdict(list)
        ticks = defaultdict(list)
        windows = defaultdict(list)
        for r in reviews:
            windows[r["symbol"], r["con_id"]].append((stamp(r["finished_utc"]),
                                                      stamp(r["bar_close_utc"])+timedelta(seconds=10)))
        updates = []

        def callbacks():
            for row in csv.reader(TextIOWrapper(z.open("quote_events.csv")), strict=True):
                yield row
                if tuple(row) == _FIELDS:
                    continue
                _, received, _, stream, symbol, cid, request, field, value, feed, conflict, error = row
                if field == "raw_volume" and feed == "1" and conflict in ("", "False") and not error and value:
                    raw = Decimal(value)
                    if raw.is_finite() and 0 < raw < 10**18:
                        ticks[symbol, int(cid), int(stream)].append((stamp(received), raw))
                if (symbol, int(cid)) in windows:
                    at = stamp(received)
                    if any(lo-timedelta(seconds=3) <= at < hi for lo, hi in windows[symbol, int(cid)]):
                        updates.append((at, int(stream), symbol, int(cid), request, field, value,
                                        feed == "1" and conflict in ("", "False") and not error))
                if (field == "bid" and feed == "1" and conflict in ("", "False") and not error
                        and (symbol, int(cid)) in contracts and value):
                    price = Decimal(value)
                    if price.is_finite() and 0 < price < 10**10:
                        bids[symbol, int(cid), int(stream)].append((stamp(received), price*100))

        _measure(callbacks(), m, "ALL", 1)
        # Evaluate the same trigger stream with both scheduled samples and intermediate callbacks.
        combined = defaultdict(list, {at: list(rows) for at, rows in groups.items()})
        for at, rows in event_samples(sorted(groups.items()), updates):
            combined[at].extend(rows)
        callback_books = replay_books(journal, sorted(combined.items()), epoch)
        timed = {}
        if m.get("collector_build") in ("7.5-pulse", "7.6-pulse"):
            samples = timed_samples(sorted(combined.items()), updates)
            timed = replay_books(journal, samples, epoch, timing=True)
        for r in reviews:
            for trigger in r["triggers"]:
                result = callback_books.get(trigger["event_id"])
                study = timed.get(trigger["event_id"], {})
                if result and study:
                    result["timing_checks"] = study.get("checks", {})
                candidate = study.get("handoff")
                if (candidate and result and m.get("collector_build") in ("7.5-pulse", "7.6-pulse")
                        and trigger["bar_close_utc"] == r["bar_close_utc"]):
                    result["timed_handoff"] = dict(candidate, execution_allowed=False, selection_verified=False)
                    try:
                        result["timed_handoff"]["sim"] = research_path(candidate, r, trigger, combined, epoch)
                    except (ValueError, TypeError, KeyError, ArithmeticError, RuntimeError) as exc:
                        result["timed_handoff"]["sim"] = dict(
                            state="UNAVAILABLE", issue=type(exc).__name__, execution_allowed=False
                        )
                if not result or "first_price_ready" not in result:
                    continue
                book = result["first_price_ready"]
                events = bids[r["symbol"], r["con_id"], book["quote_id"]]
                result["observed_path"] = quote_path(book, trigger, events)
                result["recent_activity"] = recent_activity(journal, r, book)
                if (
                    m["collector_version"] == "7.0"
                    and trigger["bar_close_utc"] == r["bar_close_utc"]
                    and "research_sim" not in result
                ):
                    try:
                        result["research_sim"] = research_path(book, r, trigger, combined, epoch)
                    except (ValueError, TypeError, KeyError, ArithmeticError, RuntimeError) as exc:
                        result["research_sim"] = dict(
                            state="UNAVAILABLE", issue=type(exc).__name__, execution_allowed=False
                        )
        exits = []
        for t in trades:
            identity = t["symbol"], t["con_id"]
            stream = entries.get(identity + (stamp(t["entry_utc"]),))
            events = bids[identity + (stream,)]
            warning = bid_warning(t, events) if stream else None
            end = exit_rows.get(identity + (stamp(t["exit_utc"]),)) if t.get("exit_utc") else None
            evidence = exit_evidence(t, stream, end, events)
            # The sampled exit can be visible outside the callback recording scope.
            # Do not substitute a nearby price or infer that a missing callback filled.
            position_bids = None
            if stream and t.get("exit_utc"):
                start_at, end_at = stamp(t["entry_utc"]), stamp(t["exit_utc"])
                position_bids = sum(start_at < when <= end_at for when, _ in events)
            exits.append(dict(open_bid_coverage=open_bid_coverage(t, stream, events, m["capture_end_utc"]),
                              position_bid_callbacks=position_bids, symbol=t["symbol"],
                              entry=t["entry_utc"], stream=stream,
                              review=exit_review(t), first_adverse_bid=warning, exit_evidence=evidence))
        intervals = tick_intervals(ticks, history)
        return dict(window=m["window_start"], volume=list(points.values()), bar_units=scales,
                    tick_intervals=intervals, tick_cohorts=tick_cohorts(intervals), books=books,
                    callback_books=callback_books, exits=exits, continuity=continuity(journal, history), execution_allowed=False)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_session")
    parser.add_argument("archives", nargs="+")
    args = parser.parse_args()
    for name in args.archives:
        print(json.dumps(audit(name, args.previous_session), allow_nan=False))
