"""Descriptive shadow comparisons. No position or order authority."""
from statistics import mean, median


def paired_metrics(rows):
    clean = [r["policies"] for r in rows if r["state"] == "MATCHED"]
    if not clean:
        return {}
    modes = set.intersection(*(set(p) for p in clean))
    out = {}
    for mode in sorted(modes):
        trades = [p[mode] for p in clean]
        deltas = [p[mode]["gross_r"] - p["FIXED_2R"]["gross_r"] for p in clean]
        out[mode] = dict(
            paired=len(clean), wins=sum(x > 0 for x in deltas), ties=deltas.count(0),
            losses=sum(x < 0 for x in deltas), mean_delta_r=mean(deltas),
            median_delta_r=median(deltas), mean_gross_r=mean(t["gross_r"] for t in trades),
            mean_giveback_r=mean((t["highest_bid_cents"] - t["bid_cents"]) / t["initial_risk_cents"]
                                 for t in trades),
            stop_shortfalls=sum((t.get("stop_shortfall_cents") or 0) > 0 for t in trades))
    return out
