"""P01 direct SIM only. Replay original observer archives and export matched bid paths."""

import json
from collections import Counter
from io import BytesIO
from zipfile import ZipFile
from tools.ross.review_sessions import segment, ordered_archives, receipt_context
from src.strategies.ross_momentum.focus_bidask import instant


def chart_tail(meta, journal, previous, trials):
    """Carry only closed chart bars, never prices for execution, across one clean rotation."""
    scope = tuple(meta.get(k) for k in ("run", "connection_epoch", "ny_date", "phase",
                                        "collector_build", "source_sha256"))
    start = instant(meta["capture_start_utc"])
    end = instant(meta["capture_end_utc"])
    clean = (all(scope) and meta.get("execution_allowed") is False
             and meta.get("quote_events_dropped") == 0)
    if clean and previous.get("scope") == scope and abs((start - previous["end"]).total_seconds()) <= .1:
        for key, trial in trials.items():
            entry = instant(trial["entry"])
            bars = previous["bars"].get(key, [])
            if not bars:
                continue
            rid = bars[-1]["request_id"]
            # A chart cancelled or replaced before entry cannot seed a new plan.
            invalid = False
            for row in journal:
                if (row.get("symbol"), row.get("con_id")) != key:
                    continue
                if row.get("kind") not in ("CANCEL", "REQUEST", "IB_ERROR", "STREAM_STALLED", "TRADES_5S"):
                    continue
                if row.get("received_utc") and instant(row["received_utc"]) >= entry:
                    continue
                if row["kind"] != "TRADES_5S" or row.get("request_id") != rid:
                    invalid = True
                    break
            if not invalid:
                prefix = [b for b in bars if instant(b["received_utc"]) < entry]
                trial["bars"][:0] = prefix
                trial["prior_chart_bars"] = len(prefix)
    previous.clear()
    if not clean or meta.get("end_reason") != "ROTATE":
        return
    tails = {}
    retired = set()
    for row in journal:
        key = row.get("symbol"), row.get("con_id")
        rid = row.get("request_id")
        if row.get("kind") in ("CANCEL", "IB_ERROR", "STREAM_STALLED"):
            retired.add(rid)
            tails.pop(key, None)
        if (row.get("kind") != "TRADES_5S" or row.get("execution_allowed") is not False
                or row.get("connection_epoch") != scope[1] or type(rid) is not int or rid in retired):
            continue
        received = instant(row["received_utc"])
        if start <= received <= end and (end - received).total_seconds() <= 305:
            bucket = tails.setdefault(key, [])
            if bucket and bucket[-1]["request_id"] != rid:
                bucket.clear()
            bucket.append(row)
    previous.update(scope=scope, end=end, bars=tails)


def capture(paths, *, receipt_zip=None):
    previous_chart = {}
    archives = ordered_archives(paths)
    previous_pairs = receipt_context(receipt_zip, archives)
    context_hash = previous_pairs.get("context_sha256")
    seconds = set()
    trials = []
    counts = Counter()
    for _, _, data in archives:
        with ZipFile(BytesIO(data)) as z:
            m = json.loads(z.read("metadata.json"))
            rows = {}

            def observe(key, entry, stop, observation, rows=rows, m=m):
                at, initial_bid, ask, source = entry
                when, bid, offer = observation
                age = (when - at).total_seconds()
                if age <= 122:
                    rows.setdefault(
                        key,
                        dict(
                            symbol=key[0],
                            con_id=key[1],
                            entry=at.isoformat(),
                            phase=m["phase"],
                            day=m["ny_date"],
                            ask=ask,
                            stop=stop,
                            spread=ask - initial_bid,
                            bids=[],
                            bars=[],
                            epoch=m["connection_epoch"],
                            stream=int(source["stream_id"]),
                            requested=source["requested_utc"],
                            tape=[],
                        ),
                    )["bids"].append(
                        (when.isoformat(), float(bid), float(offer) if offer is not None else None)
                    )

            result = segment(z, m, None, observe=observe, previous_pairs=previous_pairs)
            if seconds.intersection(result["sample_seconds"]):
                raise ValueError("overlapping segments")
            seconds.update(result["sample_seconds"])
            if "exits" not in result:
                previous_chart.clear()
                continue
            if m.get("quote_events_dropped", 0):
                previous_chart.clear()
                counts["dropped_archives"] += 1
                continue
            for entry in result["exits"]["comparisons"]:
                key = entry["symbol"], entry["con_id"]
                state = entry.get("protection_review")
                if entry.get("sim_rebindings"):
                    counts["REPLACEMENT_GAP"] += 1
                    rows.pop(key, None)
                elif state not in ("NO_OBSERVED_BREACH", "EXIT_REQUESTED"):
                    counts[state or "blocked"] += 1
                    rows.pop(key, None)
                elif key not in rows:
                    counts["outside_window"] += 1
            if rows:
                from csv import DictReader
                from io import TextIOWrapper

                with TextIOWrapper(z.open("quote_events.csv")) as stream:
                    for tick in DictReader(stream):
                        key = tick["symbol"], int(tick["con_id"])
                        if key not in rows:
                            continue
                        trial = rows[key]
                        elapsed = (
                            instant(tick["received_utc"]) - instant(trial["entry"])
                        ).total_seconds()
                        if -15 <= elapsed <= 122 and int(tick["stream_id"]) == trial["stream"]:
                            trial["tape"].append(tick)
            journal = list(map(json.loads, z.open("focus_bars.jsonl")))
            chart_tail(m, journal, previous_chart, rows)
            for row in journal:
                key = row.get("symbol"), row.get("con_id")
                if (
                    key in rows
                    and row.get("kind") == "TRADES_5S"
                    and row.get("connection_epoch") == m["connection_epoch"]
                    and row.get("execution_allowed") is False
                ):
                    rows[key]["bars"].append(row)
            trials.extend(rows.values())
    return dict(
        execution_allowed=False,
        receipt_context_sha256=context_hash,
        archives=len(archives),
        excluded=dict(counts),
        trials=sorted(trials, key=lambda r: r["entry"]),
    )


def study(data):
    from src.strategies.ross_momentum.impulse_exits import RULES, path, simulate, forecast
    from statistics import mean, median

    results = []
    for trial in data["trials"]:
        history = path(trial)
        policies = {rule: simulate(trial, history, rule) for rule in RULES}
        results.append(
            dict(
                symbol=trial["symbol"],
                entry=trial["entry"],
                phase=trial["phase"],
                risk=trial["ask"] - trial["stop"],
                forecast=forecast(trial, history),
                policies=policies,
                pressure={
                    k: sum(
                        bool(p["signals"].get(k)) if k != "imbalance" else k in p["signals"]
                        for p in history
                    )
                    for k in (
                        "imbalance",
                        "bid_pressure",
                        "ask_pressure",
                        "bid_absorption",
                        "ask_absorption",
                    )
                },
                measures=sorted({k for p in history for k in p["signals"]}),
            )
        )
    comparisons = []
    for group in ("stock", "benchmark"):
        sample = [r for r in results if (r["symbol"] in ("SPY", "QQQ")) == (group == "benchmark")]
        for rule in RULES:
            for quality in ("all_observed", "gap_at_most_2s"):
                pairs = []
                for t in sample:
                    a, b = t["policies"][rule], t["policies"]["fixed_2R"]
                    if any(
                        x["state"] != "OBSERVED" or (quality != "all_observed" and not x["continuous"])
                        for x in [a, b]
                    ):
                        continue
                    pairs.append((a, b))
                line = dict(
                    group=group, quality=quality, rule=rule, total=len(sample), paired=len(pairs)
                )
                if pairs:
                    aa, bb = zip(*pairs)
                    diff = [a["gross_r"] - b["gross_r"] for a, b in pairs]
                    line.update(
                        mean_r=mean(x["gross_r"] for x in aa),
                        median_r=median(x["gross_r"] for x in aa),
                        mean_stress_r=mean(x["stress_r"] for x in aa),
                        worst_r=min(x["gross_r"] for x in aa),
                        mean_hold_s=mean(x["age"] for x in aa),
                        baseline_mean_r=mean(x["gross_r"] for x in bb),
                        mean_delta_r=mean(diff),
                        tied=diff.count(0),
                        saved_loss_r=sum(
                            min(0, a["gross_r"]) - b["gross_r"]
                            for a, b in pairs
                            if b["gross_r"] < 0 and a["gross_r"] > b["gross_r"]
                        ),
                        surrendered_profit_r=sum(
                            b["gross_r"] - max(0, a["gross_r"])
                            for a, b in pairs
                            if b["gross_r"] > 0 and a["gross_r"] < b["gross_r"]
                        ),
                        improved=sum(x > 0 for x in diff),
                        worse=sum(x < 0 for x in diff),
                        changed_time=sum(a["age"] != b["age"] for a, b in pairs),
                        mean_giveback_r=mean(x["giveback_r"] for x in aa),
                    )
                comparisons.append(line)
    return dict(
        execution_allowed=False,
        receipt_context_sha256=data.get("receipt_context_sha256"),
        archives=data["archives"],
        excluded=data["excluded"],
        comparisons=comparisons,
        results=results,
    )


if __name__ == "__main__":
    from argparse import ArgumentParser
    from pathlib import Path

    p = ArgumentParser()
    p.add_argument("archives", type=Path, nargs="+")
    p.add_argument("--receipt-zip", type=Path)
    args = p.parse_args()
    print(json.dumps(study(capture(args.archives, receipt_zip=args.receipt_zip)), allow_nan=False))
