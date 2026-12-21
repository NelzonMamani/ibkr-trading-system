"""Offline V5 replay for one contract across consecutive quarter-hours.

Run as a module with a symbol, conId, prior trading date YYYYMMDD and ZIPs
in chronological order. Writes reports to a new directory, never to the inputs.
"""
import csv
import io
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from src.strategies.ross_momentum.observation_replay import experiments, stamp
from src.strategies.ross_momentum.observation_reports import trigger_files


def replay_windows(paths, symbol, con_id, previous_day):
    if not symbol or type(con_id) is not int or con_id <= 0:
        raise ValueError("invalid contract")
    quotes, context, evidence, sources = [], [], [], []
    scope = boundary = None
    ny = ZoneInfo("America/New_York")
    history_ids = set()
    offset = 0
    for path in paths:
        with ZipFile(path) as archive:
            if len(set(archive.namelist())) != len(archive.namelist()):
                raise ValueError("ambiguous archive")
            meta = json.loads(archive.read("observation.json"))
            start, end = stamp(meta["window_start"]), stamp(meta["window_end"])
            capture = stamp(meta["capture_start_utc"])
            identity = tuple(meta[k] for k in ("run", "connection_epoch", "ny_date", "source_sha256"))
            if (not all(identity) or meta["version"] != "5.0" or meta["execution_allowed"] is not False
                    or meta["phase"] not in ("PRE", "RTH", "AH")
                    or start.astimezone(ny).date().isoformat() != meta["ny_date"]
                    or end-start != timedelta(minutes=15) or int(start.timestamp()) % 900
                    or start.microsecond or not start <= capture < end
                    or (scope is not None and (identity != scope or start != boundary))):
                raise ValueError("discontinuous or incompatible V5 windows")
            scope, boundary = identity, end
            sources.append(dict(window_start=start.isoformat(), capture_start=capture.isoformat(),
                                request_offset=offset, run=meta["run"], epoch=meta["connection_epoch"]))
            window_history = set()
            for item in json.loads(archive.read("context.json")):
                if (item["symbol"], item["con_id"]) != (symbol, con_id):
                    continue
                rid = item["request_id"]
                if type(rid) is not int or rid in history_ids:
                    raise ValueError("ambiguous history ID")
                history_ids.add(rid)
                if item["state"] == "COMPLETE" and not (
                        start <= stamp(item["requested_utc"]) <= stamp(item["ended_utc"]) < end):
                    continue
                window_history.add(rid)
                context.append(item)
            facts = {}
            for line in archive.read("p01_evidence.jsonl").splitlines():
                fact = json.loads(line)
                if (fact["symbol"], fact["con_id"]) != (symbol, con_id):
                    continue
                rid = fact["request_id"]
                if (type(rid) is not int or rid in facts or fact["connection_epoch"] != scope[1]
                        or fact.get("execution_allowed") is not False):
                    raise ValueError("ambiguous pillar evidence")
                facts[rid] = fact
            count = 0
            last_second = None
            with archive.open("seconds.csv") as raw:
                for count, row in enumerate(csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8")), 1):
                    if (row["symbol"], row["con_id"]) != (symbol, str(con_id)):
                        continue
                    frozen = stamp(row["time_utc"])
                    if not start <= frozen < end or (last_second is not None and int(frozen.timestamp()) <= last_second):
                        raise ValueError("out-of-order or misplaced sample")
                    last_second = int(frozen.timestamp())
                    if (row["state"] != "LIVE" or row["market_data_type"] != "1"
                            or row["broker_error"] or row["feed_conflict"] not in ("", "False")
                            or not all(row[k] for k in ("bid", "ask", "last_trade_epoch"))):
                        continue
                    tick = dict(row, request_id=offset+count, market_data_type=1, con_id=con_id,
                                rank=int(row["rank"]) if row["rank"] else None,
                                frozen_utc=row["time_utc"], last=float(row["last"]),
                                bid=float(row["bid"]), ask=float(row["ask"]))
                    sample = dict(symbol=symbol, con_id=con_id, request_id=offset+count,
                                  rank=tick["rank"], direct_quote=tick)
                    fact = facts.get(count)
                    if fact and fact["frozen_utc"] == row["time_utc"]:
                        if fact.get("review_ready") and (
                                not fact.get("selected_dates") or fact["selected_dates"][0] != previous_day
                                or Decimal(row["raw_volume"]) != fact.get("volume")
                                or fact.get("receipt_ids", {}).get("daily") not in window_history):
                            raise ValueError("unbound volume or prior session")
                        # Continue existing positions through AH without
                        # granting new regular-session entries on early closes.
                        if meta["phase"] == "AH":
                            fact["review_ready"] = False
                        sample["first_complete"] = tick
                        evidence.append(dict(fact, request_id=offset+count))
                    quotes.append(sample)
            offset += count
            sources[-1]["rows"] = count
    if not sources:
        raise ValueError("no windows")
    results = list(experiments(quotes, context, evidence, previous_day, pins=(symbol,),
                               capture_start=sources[0]["capture_start"]))
    raw = "".join(json.dumps(r, allow_nan=False)+"\n" for r in results)
    return dict(trigger_files(raw), **{"ross_tests.jsonl": raw,
                "windows.json": json.dumps(sources, indent=2)})


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("con_id", type=int)
    parser.add_argument("previous_day")
    parser.add_argument("archives", nargs="+")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    reports = replay_windows(args.archives, args.symbol, args.con_id, args.previous_day)
    args.output.mkdir()
    for name, content in reports.items():
        (args.output/name).write_text(content, encoding="utf-8", newline="")
