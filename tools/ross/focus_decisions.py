"""Offline P01 decision-time diagnostics. No trading or selection override."""
from collections import Counter
import csv
from datetime import datetime, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
from zipfile import ZipFile

from src.strategies.ross_momentum.focus_bidask import instant
from src.strategies.ross_momentum.observation_selection import select
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream
from tools.ross.worker_review import workers, at_decision


class VolumeTimeline:
    """Compare both live cumulative fields as known at the sampled clock."""
    def __init__(self):
        self.rows = {}
        self.state = {}

    def observe(self, key, at, field, qty):
        current = self.state.setdefault(key, {})
        if field is None:
            current.clear()
        else:
            current[field] = (at, qty)
        self.rows.setdefault(key, []).append((at, current.copy()))

    def compare(self, row, at):
        from bisect import bisect_right
        key = row["stream_id"], row["symbol"], row["con_id"], row["requested_utc"]
        rows = self.rows.get(key, [])
        i = bisect_right(rows, at, key=lambda p: p[0])
        if not i:
            return "NO_STATE"
        state = rows[i-1][1]
        if not all(k in state for k in ("rt_volume", "raw_volume")):
            return "UNPAIRED"
        tick, raw = state["raw_volume"]
        printed, rt = state["rt_volume"]
        if (at-min(tick, printed)).total_seconds() > 2:
            return "STALE"
        if raw != Decimal(row["raw_volume"]) or raw <= 0:
            return "SAMPLE_MISMATCH"
        return "MATCH_REVIEW_ONLY" if raw == rt else "DIFFERENT"


def decisions(z, meta, previous):
    from tools.ross.review_sessions import float_context, news_context
    if meta.get("execution_allowed") is not False or len(set(z.namelist())) != len(z.namelist()):
        raise ValueError("unsafe archive")
    epoch = meta["connection_epoch"]
    start = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000)
    report = workers(meta)
    from tools.ross.print_review import volume_links
    timeline = VolumeTimeline()
    if meta.get("quote_events_dropped") == 0:
        volume_links(z, meta, observe=timeline.observe)
    history = [dict(r, connection_epoch=r.get("connection_epoch", epoch))
               if r["kind"] != "previous_close" else r for r in json.loads(z.read("context.json"))]
    wanted = {}
    with io.TextIOWrapper(z.open("engine1_selection.csv")) as f:
        for r in csv.DictReader(f):
            if r["rank"] in {"1", "2", "3", "4", "5"}:
                rid = int(r["request_id"])
                if rid in wanted:
                    raise ValueError("duplicate selection")
                wanted[rid] = r
    facts = {}
    with z.open("p01_evidence.jsonl") as f:
        for e in map(json.loads, f):
            rid = e["request_id"]
            if rid in wanted:
                if rid in facts:
                    raise ValueError("duplicate evidence")
                facts[rid] = e
    with io.TextIOWrapper(z.open("seconds.csv")) as f:
        for rid, r in enumerate(csv.DictReader(f), 1):
            if rid not in wanted:
                continue
            original, e = wanted.pop(rid), facts[rid]
            at = instant(r["time_utc"])
            symbol, cid = r["symbol"], int(r["con_id"])
            if ((symbol, cid, r["rank"]) != (original["symbol"], int(original["con_id"]), original["rank"])
                    or at.replace(microsecond=0) != instant(original["decision_uk"])
                    or e["execution_allowed"] is not False or e["connection_epoch"] != epoch
                    or (e["symbol"], e["con_id"], e["frozen_utc"]) != (symbol, cid, r["time_utc"])
                    or not instant(instant(meta["capture_start_utc"]).isoformat(timespec="milliseconds")) <= at <= instant(meta["capture_end_utc"])):
                raise ValueError("ambiguous decision", rid, at)
            q = dict(symbol=symbol, con_id=cid, rank=int(r["rank"]), request_id=rid,
                     frozen_utc=r["time_utc"], requested_utc=r["requested_utc"],
                     connection_start_utc=start.isoformat(), connection_epoch=epoch,
                     broker_error=r["broker_error"], feed_conflict=r["feed_conflict"])
            for k in ("last", "bid", "ask", "raw_volume", "last_trade_epoch", "market_data_type"):
                q[k] = float(r[k]) if k in ("last", "bid", "ask") else int(r[k]) if k == "market_data_type" else r[k]
                q[k+"_received_utc"] = r[k+"_received_utc"]
            decision = select(q, e, history, previous, at)
            review = decision["ross_preferences"]
            external = at_decision(report, e, at)
            news = news_context(history, at, epoch, (symbol, cid))
            # Cached timestamps describe provider acquisition, not local availability.
            # Only include cache when the frozen evidence explicitly contains it.
            cached = e.get("cached_float_by_source", {})
            receipts = [x for x in meta.get("float_receipts", [])
                        if not x.get("cached") or (x.get("shares") and
                            cached.get(x.get("provider")) == x["shares"]
                            and 0 <= (at-instant(x["received_utc"])).total_seconds() < 86400)]
            pair = float_context(receipts, e, at)
            study = review["raw_rvol_study"] or {}
            yield dict(utc=r["time_utc"], symbol=symbol, con_id=cid, request_id=rid,
                       **review["evidence_states"], float_pair=pair["state"],
                       volume_comparison=timeline.compare(r, at),
                       raw_volume=r["raw_volume"], raw_ratio=study.get("ratio"),
                       broker_articles=sum(x["records"] for x in news),
                       fresh_broker_ids=sum(x["fresh_ids"] for x in news),
                       issuer_matches=sum(x["issuer_matches"] for x in news),
                       issuer_routes="|".join(sorted({v for x in news for v in x["issuer_routes"]})),
                       rss=external.get("news", {}).get("review", "NO_RESULT"),
                       execution_allowed=False)
    if wanted:
        raise ValueError("missing samples")


def minute_audit(z, streams, previous_bars):
    """Replay recorded callbacks at a hypothetical release time, never as actual fills."""
    counts = Counter()
    history = json.loads(z.read("history.json"))
    for r in map(json.loads, z.open("focus_bars.jsonl")):
        if r.get("execution_allowed") is not False:
            raise ValueError("unsafe chart")
        key = r["symbol"], r["con_id"], r["request_id"], r["connection_epoch"]
        if r["kind"] == "TRADES_5S":
            stream = streams.setdefault(key, ClosedTradeStream(*key))
            t = int(r["start"])
            at = instant(r["received_utc"])
            lead = t + 5 - at.timestamp()
            if 0 < lead <= .150:
                at = datetime.fromtimestamp(t+5.002, timezone.utc)
                counts["held_callbacks"] += 1
            try:
                stream.push(key[2], key[3], t, *map(float, r["ohlc"]), Decimal(r["volume"]), at.isoformat())
                previous_bars[key, t] = Decimal(r["volume"])
            except ValueError:
                counts["invalid_callbacks"] += 1
        elif r["kind"] == "REVIEW_BLOCKED" and r["detail"] == "missing current 1m":
            counts["blocked"] += 1
            edge = int(instant(r["bar_close_utc"]).timestamp())
            end = edge // 60 * 60
            volumes = [previous_bars.get((key, t)) for t in range(end-60, end, 5)]
            if None in volumes:
                snap = streams[key].snapshot() if key in streams else None
                when = r["finished_utc"]
                if snap and snap.prepare_minute(history, when) and int(
                        snap.frames_at(when)["10s"][-1].timestamp.timestamp()) == edge-10:
                    counts["history_context_only"] += 1
                else:
                    counts["incomplete"] += 1
            elif not sum(volumes):
                counts["idle"] += 1
            else:
                try:
                    frames = streams[key].frames_at(r["finished_utc"])
                    if int(frames["10s"][-1].timestamp.timestamp()) != edge-10:
                        raise ValueError("wrong close")
                    counts["frames_recovered"] += 1
                except ValueError:
                    counts["unresolved"] += 1
    return counts


def run(folder, previous, output):
    from tools.ross.review_sessions import ordered_archives
    archives = ordered_archives(sorted(Path(folder).glob("*.zip")))
    if not archives:
        raise ValueError("no recordings")
    counts, bars, streams, seen = Counter(), {}, {}, set()
    with open(output, "x", newline="", encoding="utf8") as f:
        writer = None
        for _, _, data in archives:
            with ZipFile(io.BytesIO(data)) as z:
                meta = json.loads(z.read("metadata.json"))
                key = meta["connection_epoch"], meta["capture_start_utc"]
                if key in seen or meta["execution_allowed"] is not False:
                    raise ValueError("duplicate or unsafe window")
                seen.add(key)
                counts.update(minute_audit(z, streams, bars))
                for row in decisions(z, meta, previous):
                    if writer is None:
                        writer = csv.DictWriter(f, fieldnames=list(row))
                        writer.writeheader()
                    writer.writerow(row)
                    for field in ("volume_comparison", "float_status", "float_pair", "volume_status", "rvol_status", "news_status", "rss"):
                        counts[field+"."+str(row[field])] += 1
                    for field in ("raw_ratio", "news_receipt", "broker_articles", "fresh_broker_ids", "issuer_matches"):
                        counts[field] += bool(row[field])
    return dict(windows=len(seen), counts=counts, execution_allowed=False)


if __name__ == "__main__":
    import sys
    print(json.dumps(run(*sys.argv[1:]), indent=2))
