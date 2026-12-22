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
    if (stamp(daily["requested_utc"]).astimezone(NY).date() != day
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
                    available_utc=max(stamp(r["ended_utc"]) for r in (daily, minute)).isoformat(),
                    session=day.isoformat(), basis="RTH_CLOSED_MINUTES_OVER_FULL_DAY_ADV20",
                    prior_dates=[d for d, _ in history], adv20=str(baseline/20),
                    rth_volume=str(total), rvol=str(total*20/baseline), at_least_5x=total*20 >= 5*baseline,
                    partial_daily_minus_closed=str(partial-total), tick8_verified=False,
                    execution_allowed=False)


def replay_books(journal, snapshots, epoch):
    """Reuse the real gate. Count missing evidence independently from price eligibility."""
    feed = FocusBars(None, None)
    pending = []
    for review in journal:
        if review["kind"] != "CHART_REVIEW" or review["risk_off"]:
            continue
        if review["connection_epoch"] != epoch or review["execution_allowed"] is not False:
            raise ValueError("invalid review")
        for t in review["triggers"]:
            if t["bar_close_utc"] == review["bar_close_utc"]:
                pending.append((stamp(review["finished_utc"]), t, review))
    pending.sort(key=lambda x: x[0], reverse=True)
    report = {}
    try:
        for at, rows in snapshots:
            while pending and pending[-1][0] <= at:
                finished, t, r = pending.pop()
                rid, key = r["request_id"], t["event_id"]
                if key in report:
                    raise ValueError("duplicate trigger")
                stream = ClosedTradeStream(r["symbol"], r["con_id"], rid, epoch)
                feed.active[rid] = stream
                feed.waiting[key] = (stream, t, finished.isoformat())
                report[key] = dict(symbol=r["symbol"], state="CENSORED", execution_allowed=False)
            feed.quotes(rows, at, complete_sample=complete_sample)
            for event in feed.drain():
                result = report[event["event_id"]]
                result["checks"] = event["book_checks"]
                if "admission_block" in event:
                    result["block"] = event["admission_block"]
                if event["kind"] in ("BOOK_WAIT_SAMPLE", "FRESH_BOOK_STUDY"):
                    result.setdefault("first_price_ready", {k: event[k] for k in
                                      ("frozen_utc", "lag_seconds", "bid_cents", "ask_cents", "sample_issue")})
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
        for i in row["items"]:
            t = int(i["date"])
            key = row["symbol"], row["con_id"], t
            if key not in blocks or t + 60 > stamp(row["requested_utc"]).timestamp():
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
                latest[row["stream_id"]] = dict(row)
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


def tick_intervals(ticks, history):
    """Compare changes within one stream, using only receipts on/before minute edges.

    Receipt time is not trade time. These comparisons cannot establish TWS units.
    """
    latest = {}
    for (symbol, cid, stream), updates in ticks.items():
        for at, raw in updates:
            when = at.timestamp()
            edge = (int(when)//60 + int(when % 60 != 0))*60
            if 0 <= edge-when <= 2:
                latest[symbol, cid, stream, edge] = (when, raw)
    historical = {}
    for row in history:
        if (row["kind"], row["state"], row.get("what"), row.get("bar_size"),
                row.get("format_date"), row.get("use_rth")) != ("minute", "COMPLETE", "TRADES", "1 min", 2, 0):
            continue
        for bar in row["items"]:
            start = int(bar["date"])
            if start+60 > stamp(row["requested_utc"]).timestamp():
                continue
            k = row["symbol"], row["con_id"], start
            v = Decimal(str(bar["volume"]))
            historical[k] = v if historical.get(k, v) == v else None
    output = []
    for (symbol, cid, stream, start), (t, v) in latest.items():
        end = latest.get((symbol, cid, stream, start+60))
        ref = historical.get((symbol, cid, start))
        if not end or not ref or not ref.is_finite() or ref <= 0 or end[1] <= v:
            continue
        local = datetime.fromtimestamp(start, NY)
        # Avoid pairing an opening reset with a receipt from the prior session.
        if local.minute == 0 and local.hour in (0, 4, 13, 16, 20) or (local.hour, local.minute) == (9, 30):
            continue
        output.append(dict(symbol=symbol, con_id=cid, stream=stream, start=start,
                           start_age_s=start-t, end_age_s=start+60-end[0],
                           raw_delta=str(end[1]-v), historical=str(ref),
                           raw_per_historical=str((end[1]-v)/ref), tick8_verified=False))
    return output


def audit(path, prior):
    with ZipFile(path) as z:
        if len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("ambiguous ZIP")
        m = json.loads(z.read("metadata.json"))
        if m["execution_allowed"] is not False or m["collector_version"] != "6.0" or m["quote_events_dropped"]:
            raise ValueError("incomplete or incompatible recording")
        epoch = m["connection_epoch"]
        history = json.loads(z.read("history.json"))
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
        for r in csv.DictReader(TextIOWrapper(z.open("seconds.csv"))):
            identity = r["symbol"], int(r["con_id"])
            if identity not in contracts or not r["stream_id"]:
                continue
            at = stamp(r["time_utc"])
            stream = int(r["stream_id"])
            if identity + (at,) in entries:
                raise ValueError("ambiguous snapshot")
            entries[identity + (at,)] = stream
            groups[at].append(dict(r, connection_epoch=epoch, con_id=identity[1], stream_id=stream,
                                   market_data_type=int(r["market_data_type"] or 0)))
        books = replay_books(reviews, sorted(groups.items()), epoch)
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
        callback_books = replay_books(reviews, sorted(combined.items()), epoch)
        exits = []
        for t in trades:
            identity = t["symbol"], t["con_id"]
            stream = entries.get(identity + (stamp(t["entry_utc"]),))
            warning = bid_warning(t, bids[identity + (stream,)]) if stream else None
            exits.append(dict(symbol=t["symbol"], entry=t["entry_utc"], stream=stream,
                              review=exit_review(t), first_adverse_bid=warning))
        return dict(window=m["window_start"], volume=list(points.values()), bar_units=scales,
                    tick_intervals=tick_intervals(ticks, history), books=books,
                    callback_books=callback_books, exits=exits, execution_allowed=False)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_session")
    parser.add_argument("archives", nargs="+")
    args = parser.parse_args()
    for name in args.archives:
        print(json.dumps(audit(name, args.previous_session), allow_nan=False))
