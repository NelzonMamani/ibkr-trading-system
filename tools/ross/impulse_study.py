"""P01 direct SIM only. Replay original observer archives and export matched bid paths."""

import json
from collections import Counter
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
from tools.ross.review_sessions import segment, sources


def capture(paths):
    seen = set()
    seconds = set()
    trials = []
    counts = Counter()
    for data in sources(paths):
        digest = sha256(data).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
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

            result = segment(z, m, None, observe=observe)
            if seconds.intersection(result["sample_seconds"]):
                raise ValueError("overlapping segments")
            seconds.update(result["sample_seconds"])
            if "exits" not in result:
                continue
            if m.get("quote_events_dropped", 0):
                counts["dropped_archives"] += 1
                continue
            for entry in result["exits"]["comparisons"]:
                key = entry["symbol"], entry["con_id"]
                state = entry.get("protection_review")
                if state not in ("NO_OBSERVED_BREACH", "EXIT_REQUESTED"):
                    counts[state or "blocked"] += 1
                    rows.pop(key, None)
                elif key not in rows:
                    counts["outside_window"] += 1
            if rows:
                from csv import DictReader
                from io import TextIOWrapper
                from src.strategies.ross_momentum.focus_bidask import instant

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
            for row in map(json.loads, z.open("focus_bars.jsonl")):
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
        archives=len(seen),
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
    print(json.dumps(study(capture(p.parse_args().archives)), allow_nan=False))
