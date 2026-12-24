"""Offline, equal-entry shadow exits. Never feed rankings back to the broker."""
from argparse import ArgumentParser
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
from statistics import mean
from zipfile import ZipFile

from src.strategies.ross_momentum.observation_management import review_liquidity_exits
from tools.ross.review_sessions import ordered_archives
from tools.ross.paired_metrics import paired_metrics
from tools.ross.exit_evidence import ExitEvidence


def summarize(rows):
    clean = [r for r in rows if r["state"] == "MATCHED"]
    policies = {}
    for mode in sorted({k for r in rows for k in r["policies"]}):
        delta = [r["policies"][mode]["gross_r"] - r["policies"]["FIXED_2R"]["gross_r"]
                 for r in clean]
        policies[mode] = dict(all_exit_counts=dict(Counter(
            r["policies"][mode].get("exit_reason", "NO_EXIT") for r in rows)),
            mean_matched_delta_r_vs_2r=mean(delta) if delta else None)
    return dict(paired=paired_metrics(clean), n=len(rows), matched=len(clean), states=dict(Counter(r["state"] for r in rows)),
                policies=policies)


def score(paths):
    rows, seen, states = [], set(), Counter()
    windows = ordered_archives(paths)
    evidence = ExitEvidence()
    for _, digest, data in windows:
        with ZipFile(BytesIO(data)) as archive:
            evidence.read(archive)
            report = review_liquidity_exits(archive)
        states.update(report["states"])
        for row in report["comparisons"]:
            key = row["con_id"], row["entry_utc"]
            if key in seen:
                raise ValueError("Overlapping SIM entries in distinct recordings")
            seen.add(key)
            rows.append(dict(row, recording=digest))
    return dict(collector_evidence=evidence.report(), lane="E3_DIRECT_SIM", execution_allowed=False, windows=len(windows),
                all_states=dict(states), rows=rows, **{
                    label: summarize([r for r in rows if (r["symbol"] in {"SPY", "QQQ"}) == benchmark])
                    for label, benchmark in (("stocks", False), ("benchmarks", True))})


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = score(args.archives)
    with args.output.open("x", encoding="utf8") as f:
        json.dump(report, f, indent=2, allow_nan=False)
    print(report["stocks"])
