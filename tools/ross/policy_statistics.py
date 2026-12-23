"""Counterfactual SIM only. A separate population from natural entries."""

from collections import Counter, defaultdict
from statistics import mean
from src.strategies.ross_momentum.focus_bidask import instant


def policy_statistics(segments):
    grouped = defaultdict(list)
    excluded = Counter()
    seen = set()
    for s in segments:
        lane = s.get("exits", {})
        if lane.get("lane") != "E3_DIRECT_SIM":
            continue
        excluded["ENTRY_MISMATCH"] += lane.get("states", {}).get("ENTRY_MISMATCH", 0)
        for entry in lane["comparisons"]:
            key = (entry["con_id"], instant(entry["entry_utc"]))
            if key in seen:
                raise ValueError("duplicate SIM anchor")
            seen.add(key)
            if entry["state"] != "MATCHED":
                excluded[entry["state"]] += 1
                continue
            for mode, r in entry["policies"].items():
                if (
                    r["state"] != "FLAT"
                    or r["initial_risk_cents"] <= 0
                    or instant(r["exit_utc"]) < key[1]
                ):
                    raise ValueError("invalid matched SIM")
                grouped[s["build"], s["phase"], mode].append((s["day"], r))
    results = []
    for (build, phase, mode), values in sorted(grouped.items()):
        rows = [r for _, r in values]
        ratios = [r["gross_r"] / r["observed_mfe_r"] for r in rows if r["observed_mfe_r"] > 0]
        # Aggregate simultaneous exits before measuring the realised equity decline.
        timeline = Counter()
        for r in rows:
            timeline[instant(r["exit_utc"])] += r["gross_cents"]
        equity = peak = drawdown = 0
        for t in sorted(timeline):
            equity += timeline[t]
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        results.append(
            dict(
                build=build,
                phase=phase,
                mode=mode,
                days=len({d for d, _ in values}),
                matched=len(rows),
                gross_cents=equity,
                realised_drawdown_cents=drawdown,
                mean_gross_r=mean(r["gross_r"] for r in rows),
                mean_r_after_one_cent_each_side=mean(
                    (r["gross_cents"] - 2) / r["initial_risk_cents"] for r in rows
                ),
                mean_mfe_r=mean(r["observed_mfe_r"] for r in rows),
                mean_mae_r=mean(r["observed_mae_r"] for r in rows),
                capture_samples=len(ratios),
                mean_capture=mean(ratios) if ratios else None,
            )
        )
    return dict(execution_allowed=False, lane="E3_DIRECT_SIM", excluded=dict(excluded), results=results)
