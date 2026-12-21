"""Summarize finished Ross V5 archives offline. No IBKR dependency."""
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import csv
import io
import json
import sys
import zipfile


def summarize(path):
    with zipfile.ZipFile(path) as z:
        meta = json.loads(z.read("observation.json"))
        if meta.get("version") != "5.0" or meta.get("execution_allowed") is not False:
            raise ValueError("not a V5 read-only interval")
        stats = Counter()
        contracts = set()
        counters = defaultdict(Counter)
        with z.open("seconds.csv") as raw:
            for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig")):
                if not row.get("rank"):
                    continue
                contracts.add(row["con_id"])
                stats[row["state"]] += 1
                if row.get("quote_updates") and int(row["quote_updates"]) > 0:
                    counters["ranked callback rows"]["any"] += 1
                if row.get("last_updates") and int(row["last_updates"]) > 0:
                    counters["ranked callback rows"]["last"] += 1
        for record in json.loads(z.read("context.json")):
            if record["kind"] in ("daily", "minute", "ten_second", "news"):
                counters["history"][record["kind"]+"/"+record["state"]] += 1
        if "ross_tests.jsonl" in z.namelist():
            with z.open("ross_tests.jsonl") as raw:
                for line in raw:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    lane, state = row["lane"], row["state"]
                    counters["replay"][lane+"/"+state] += 1
                    if lane == "E1_SELECTION":
                        counters["selection reasons"].update(row.get("reasons", []))
                    if lane == "E2_COVERAGE":
                        counters["chart checks"]["evaluated closes"] += row.get("evaluated_closes", 0)
                        counters["chart checks"]["failed attempts"] += row.get("failed_attempts", 0)
                    if lane in ("E2_SYMBOL", "E2_HISTORICAL_ONLY"):
                        for pattern in row.get("patterns", []):
                            if pattern.get("detected"):
                                counters["detections including repeats"][pattern["id"]] += 1
        summary = meta.get("trigger_summary", {})
        triggers = summary.get("trigger_count")
        if meta.get("analysis") != "COMPLETED" or type(triggers) is not int:
            triggers = None
        counters["ranked states"].update(stats)
        counters["IB codes"].update(map(str, meta.get("ib_error_codes", [])))
        return (meta["window_start"], meta.get("recorded_seconds"), len(contracts),
                meta.get("analysis"), triggers, counters)


def report(paths):
    totals = defaultdict(Counter)
    lines = ["Ross V5 offline summary | times in UTC | only completed ZIP files",
             "Window start | seconds | unique ranked contracts | replay | triggers | ranked LIVE / all rows"]
    loaded = reported = triggers = 0
    for path in sorted(paths):
        try:
            start, seconds, names, state, count, stats = summarize(path)
        except (OSError, ValueError, RuntimeError, EOFError, KeyError, TypeError,
                AttributeError, csv.Error, zipfile.BadZipFile) as exc:
            lines.append(f"{path.name[:18]} | skipped {type(exc).__name__}")
            continue
        loaded += 1
        if count is not None:
            reported += 1
            triggers += count
        ranked = stats["ranked states"]
        lines.append(f"{start} | {seconds} | {names} | {state} | {count if count is not None else 'unknown'} | "
                     f"{ranked['LIVE']} / {sum(ranked.values())}")
        for key, values in stats.items():
            totals[key].update(values)
    lines.append(f"Archives read {loaded}. Trigger counts available for {reported}. Sum of reported triggers {triggers}.")
    lines.append("Counts are per archive. Overlapping runs may repeat observations. LIVE uses V5 trade age.")
    for group, values in sorted(totals.items()):
        if values:
            lines.extend(["", group.upper()])
            lines.extend(f"  {key} = {count}" for key, count in values.most_common(35))
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    root = Path.home() / "RossObservationEvidence" / "P01_Samples" / "V5"
    day = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y%m%d")
    if datetime.strptime(day, "%Y%m%d").strftime("%Y%m%d") != day:
        raise SystemExit("Expected YYYYMMDD.")
    files = list((root/day).glob("*.zip"))
    if not files:
        raise SystemExit("No finished ZIPs found for "+day)
    text = report(files)
    output = root / ("Ross_Summary_"+day+datetime.now().strftime("_%H%M%S_%f.txt"))
    with output.open("x", encoding="utf-8") as stream:
        stream.write(text)
    print(text)
    print("Summary saved to", output)
