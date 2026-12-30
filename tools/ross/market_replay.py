"""Offline Ross replay. Invoke as a dedicated process with python -m tools.ross.market_replay."""
import argparse
import csv
import hashlib
import io
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile


def isolate():
    def guard(event, args):
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.system")):
            raise PermissionError("offline replay only")
    sys.addaudithook(guard)
    os.environ.update(RUN_MODE="SIM", EXECUTION_ENABLED="false", IBKR_READONLY_ENABLED="true")


def decisions(z, epoch, previous, counts):
    from src.strategies.ross_momentum.observation_selection import select
    from src.strategies.ross_momentum.observation_replay import stamp
    history = [dict(r, connection_epoch=r.get("connection_epoch", epoch))
               if r["kind"] != "previous_close" else r for r in json.loads(z.read("context.json"))]
    start = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000)
    facts = {}
    for e in map(json.loads, z.open("p01_evidence.jsonl")):
        if e["request_id"] in facts:
            raise ValueError("duplicate evidence")
        facts[e["request_id"]] = e
    with io.TextIOWrapper(z.open("seconds.csv")) as f:
        for rid, r in enumerate(csv.DictReader(f), 1):
            if not r["con_id"] or r["symbol"] in ("SPY", "QQQ"):
                continue
            at = stamp(r["time_utc"])
            symbol, cid = r["symbol"], int(r["con_id"])
            state = "OUTSIDE_FOCUS"
            if r["rank"] in ("1", "2", "3", "4", "5"):
                e = facts.get(rid)
                state = "MISSING_INPUT"
                if e and (e["execution_allowed"] is not False or e["connection_epoch"] != epoch
                          or (e["symbol"], e["con_id"], e["frozen_utc"]) != (symbol, cid, r["time_utc"])):
                    raise ValueError("unbound evidence")
                if e and all(r[k] for k in ("last", "bid", "ask", "market_data_type")):
                    q = dict(symbol=symbol, con_id=cid, rank=int(r["rank"]), request_id=rid,
                             frozen_utc=r["time_utc"], requested_utc=r["requested_utc"],
                             connection_start_utc=start.isoformat(), connection_epoch=epoch,
                             broker_error=r["broker_error"], feed_conflict=r["feed_conflict"])
                    for k in ("last", "bid", "ask", "raw_volume", "last_trade_epoch", "market_data_type"):
                        q[k] = (float(r[k]) if k in ("last", "bid", "ask")
                                else int(r[k]) if k == "market_data_type" else r[k])
                        q[k+"_received_utc"] = r[k+"_received_utc"]
                    state = select(q, e, history, previous, at)["state"]
                counts["selection_"+state] += 1
            yield at, 0, (symbol, cid), state


def replay(paths, previous):
    from tools.ross.setup_exits import (ordered_archives, stamp, study, read_books, _bound,
                                        CandidateIdentity, sequential, summary)
    from tools.ross.setup_scorecard import scorecard
    from src.strategies.ross_momentum.observation_stream import ClosedTradeStream
    archives = ordered_archives(paths)
    if not archives:
        raise ValueError("empty replay")
    counts, jobs, windows = Counter(), {}, []
    pattern_counts = defaultdict(Counter)
    bars = defaultdict(dict)
    segment = 0
    day = None
    for start, digest, raw in archives:
        with ZipFile(io.BytesIO(raw)) as z:
            m = json.loads(z.read("metadata.json"))
            epoch, end = m["connection_epoch"], stamp(m["capture_end_utc"])
            day = day or m["ny_date"]
            if (len(set(z.namelist())) != len(z.namelist()) or m["execution_allowed"] is not False
                    or epoch <= 0 or end <= start or day != m["ny_date"]
                    or previous >= day.replace("-", "")):
                raise ValueError("invalid recording or session")
            if windows and (start - last_end).total_seconds() < -1:
                raise ValueError("overlapping windows")
            if not windows or epoch != last_epoch or abs((start-last_end).total_seconds()) > 1:
                segment += 1
                streams, latest = {}, {}
            last_epoch, last_end = epoch, end
            windows.append((segment, start, end, digest))
            events = list(decisions(z, epoch, previous, counts))
            for r in map(json.loads, z.open("focus_bars.jsonl")):
                if r["kind"] != "TRADES_5S" or r["symbol"] in ("SPY", "QQQ"):
                    continue
                if r["connection_epoch"] != epoch or r["execution_allowed"] is not False:
                    raise ValueError("unbound candle")
                at = stamp(r["received_utc"])
                lead = int(r["start"]) + 5 - at.timestamp()
                if 0 < lead <= .150:
                    at = datetime.fromtimestamp(int(r["start"])+5.002, timezone.utc)
                    counts["deferred"] += 1
                events.append((at, 1, (r["symbol"], r["con_id"]), r))
            for at, kind, stock, item in sorted(events, key=lambda x: x[:2]):
                if not kind:
                    latest[stock] = at, item
                    continue
                rid, t = item["request_id"], int(item["start"])
                key = segment, epoch, *stock, rid
                if key not in streams:
                    streams[key] = ClosedTradeStream(*stock, rid, epoch)
                stream = streams[key]
                try:
                    closed = stream.push(rid, epoch, t, *map(float, item["ohlc"]),
                                         Decimal(item["volume"]), at.isoformat())
                except ValueError as exc:
                    counts[str(exc)] += 1
                    continue
                bars[key].setdefault(t, dict(item, received_utc=at.isoformat()))
                if not closed:
                    continue
                seen, state = latest.get(stock, (at, "OUTSIDE_FOCUS"))
                if state == "OUTSIDE_FOCUS" or not 0 <= (at-seen).total_seconds() <= 2:
                    counts["no_current_focus"] += 1
                    continue
                try:
                    review = stream.review(at.isoformat())
                except ValueError as exc:
                    counts[str(exc)] += 1
                    continue
                counts["reviews"] += 1
                for pattern in review.get("patterns", ()):
                    # A repeated chart check is not a unique setup.
                    counter = pattern_counts[pattern["id"]]
                    counter["checks"] += 1
                    if pattern.get("trigger_error") or "exception" in str(pattern.get("reason")).lower():
                        counter["errors"] += 1
                    elif pattern.get("detected"):
                        counter["detected"] += 1
                    elif str(pattern.get("reason")).startswith("pr4_input_block:"):
                        counter["input_blocked"] += 1
                if review["risk_off"]:
                    counts["risk_off"] += 1
                    continue
                for signal in review["triggers"]:
                    jobs.setdefault(signal["event_id"], (key, dict(
                        signal, symbol=stock[0], con_id=stock[1], epoch=epoch, chart_request=rid,
                        decision=at.isoformat(), selection=state, selection_time=seen.isoformat())))
    quotes, ticks = defaultdict(list), defaultdict(list)
    for i, ((seg, start, end, _), (_, _, raw)) in enumerate(zip(windows, archives)):
        wanted = {s["symbol"] for key, s in jobs.values() if key[0] == seg
                  and start-timedelta(seconds=160) <= stamp(s["decision"]) <= end}
        if not wanted:
            continue
        with ZipFile(io.BytesIO(raw)) as z:
            epoch = json.loads(z.read("metadata.json"))["connection_epoch"]
            for key, book in read_books(z, epoch, wanted, i*10000000):
                quotes[(seg, *key)].append(book)
            if "quote_events.csv" in z.namelist():
                with io.TextIOWrapper(z.open("quote_events.csv")) as f:
                    for tick in csv.DictReader(f):
                        if tick["symbol"] in wanted and tick["connection_epoch"] == str(epoch):
                            ticks[seg, epoch, tick["symbol"], int(tick["con_id"])].append(tick)
    rows = []
    for key, signal in jobs.values():
        stock = CandidateIdentity(signal["symbol"], con_id=signal["con_id"], currency="USD")
        path = sorted(quotes[key[:-1]], key=lambda b: b[0])
        ready = stamp(signal["decision"])
        deadline = stamp(signal["bar_close_utc"]) + timedelta(seconds=10)
        for b in path:
            at, bid, ask, q = b
            if ready <= at < deadline and _bound(stock, b):
                signal["book"] = dict(frozen_utc=at.isoformat(), quote_id=q["stream_id"],
                                      bid_cents=bid, ask_cents=ask)
                break
        row = study(signal, path, "STREAM", ticks[key[:-1]], bars[key])
        from tools.ross.entry_continuity import shadow
        row["clock_trials"] = shadow(signal, stock, path, ticks[key[:-1]], bars[key])
        from tools.ross.level_replay import at_signal
        row["level_context"] = at_signal(bars[key], ready)
        from tools.ross.paired_audit import signal_audit
        row["research_audit"] = signal_audit(
            row, bars[key], (b for b in path if ready <= b[0] < deadline and _bound(stock, b))
        )
        if row.get("opening"):
            from tools.ross.context_decision import entry_clock
            row["entry_clock"] = entry_clock(at, q, row["opening"]["first_bid_s"])
        rows.append(dict(row, segment=key[0], selection_time=signal["selection_time"]))
    from tools.ross.context_decision import compare, evaluate, coverage, matched_controls, sensitivity
    from tools.ross.entry_continuity import summarize
    for row in rows:
        row["context_trial"] = evaluate(row)
    return dict(execution_allowed=False, source="REDETECTED_FOCUS_RESEARCH", previous_session=previous,
                detector_checks=dict(pattern_counts), entry_continuity=summarize(rows),
                sensitivity=sensitivity(rows), matched_controls=matched_controls(rows),
                contextual=compare(rows), quote_timing=coverage(rows),
                recordings=[w[-1] for w in windows], segments=segment, diagnostics=dict(counts),
                rows=rows, opening_summary=opening_summary(rows), counts=dict(Counter(r["state"] for r in rows)),
                setup_scorecard=scorecard([dict(rows=rows, execution_allowed=False)]),
                sequential=sequential(rows), comparisons=summary(rows))


SCHEMA = "CREATE TABLE ross_replay_v1 (id TEXT PRIMARY KEY, created TEXT, label TEXT, report TEXT)"


def database(path, create=False):
    if create and not path.exists():
        with path.open("xb"):
            pass
        with sqlite3.connect(path) as conn:
            conn.execute(SCHEMA)
        conn.close()
    uri = path.resolve().as_uri()
    conn = sqlite3.connect(uri + "?mode=ro", uri=True)
    try:
        if conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall() != [(SCHEMA,)]:
            raise ValueError("expected a dedicated Ross replay database")
    finally:
        conn.close()
    return sqlite3.connect(uri + ("?mode=rw" if create else "?mode=ro"), uri=True)


def save(path, label, report):
    from contextlib import closing
    if report.get("execution_allowed") is not False:
        raise ValueError("research only")
    payload = json.dumps(report, allow_nan=False, sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256((label+"\0"+payload).encode()).hexdigest()
    with closing(database(path, True)) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO ross_replay_v1 VALUES (?,?,?,?)",
                     (key, datetime.now(timezone.utc).isoformat(), label, payload))
    return key


def scan(folder):
    return tuple(sorted((p, s.st_size, s.st_mtime_ns)
                        for p in folder.glob("*.zip") if p.is_file()
                        for s in (p.stat(),)))


def monitor(folder, interval, run, sleep):
    """Replay a stable folder snapshot once, retaining history across changes."""
    from zipfile import BadZipFile
    previous = finished = ()
    while True:
        try:
            current = scan(folder)
            if current and current == previous and current != finished:
                run([p for p, _, _ in current])
                finished = current
            previous = current
        except (BadZipFile, OSError, ValueError, KeyError) as exc:
            print(f"Recording pending or invalid: {exc}", file=sys.stderr, flush=True)
            previous = ()
        sleep(interval)


def opening_summary(rows):
    probes = [r["opening"] for r in rows if r.get("opening")]
    return dict(evaluated=len(probes), no_probe=len(rows)-len(probes),
                first_second=sum(o["first_bid_within_1s"] for o in probes),
                no_bid_in_10s=sum(o["first_bid_s"] is None for o in probes),
                replacements=sum(o["replacements_150s"] for o in probes),
                states=dict(Counter(o["state"] for o in probes)))


def main():
    from contextlib import closing, redirect_stdout
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--previous-session", help="prior US trading date YYYYMMDD")
    parser.add_argument("--label", default="baseline")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--list", action="store_true")
    action.add_argument("--export", metavar="RUN_ID")
    action.add_argument("--watch", type=Path, help="one session folder of completed ZIPs")
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--output", type=Path)
    parser.add_argument("archives", nargs="*", type=Path)
    args = parser.parse_args()
    isolate()
    if args.list or args.export:
        with closing(database(args.database)) as conn:
            if args.list:
                for row in conn.execute("SELECT id,created,label FROM ross_replay_v1 ORDER BY created"):
                    print(*row)
            else:
                row = conn.execute("SELECT report FROM ross_replay_v1 WHERE id=?", (args.export,)).fetchone()
                if not row or not args.output:
                    parser.error("provide an existing run ID and --output")
                with args.output.open("x", encoding="utf-8") as f:
                    json.dump(json.loads(row[0]), f, indent=2)
        return
    if not (args.archives or args.watch) or not args.previous_session or len(args.previous_session) != 8:
        parser.error("provide ZIPs and --previous-session YYYYMMDD")
    datetime.strptime(args.previous_session, "%Y%m%d")
    def run(paths):
        with open(os.devnull, "w") as sink, redirect_stdout(sink):
            report = replay(paths, args.previous_session)
        key = save(args.database, args.label, report)
        print(json.dumps(dict(run=key, recordings=len(report["recordings"]), signals=len(report["rows"]),
                              segments=report["segments"], counts=report["counts"],
                              opening=report["opening_summary"], diagnostics=report["diagnostics"],
                              execution_allowed=False)), flush=True)

    if args.watch:
        import time
        if args.archives or not args.watch.is_dir() or args.interval < 1:
            parser.error("use one existing watch directory and a positive interval without ZIP arguments")
        try:
            monitor(args.watch, args.interval, run, time.sleep)
        except KeyboardInterrupt:
            return
    else:
        run(args.archives)


if __name__ == "__main__":
    main()
