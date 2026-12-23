"""Private offline research. Input is an impulse_study.capture dictionary."""

import json
from collections import Counter
from src.strategies.ross_momentum.outcome_distribution import landmarks, walk_forward
from statistics import mean
from src.strategies.ross_momentum.exit_metrics import metrics, summary as stats
from src.strategies.ross_momentum.wave_plan import (
    HORIZONS,
    proposal,
    score,
    retry,
    observe,
    trade_label,
    followup,
)
from src.strategies.ross_momentum.impulse_exits import RULES, path, simulate


def evaluate(data, diagnostics=None):
    groups = []
    if data.get("execution_allowed") is not False:
        raise ValueError("SIM only")
    rows = []
    seen = set()
    for x in data["trials"]:
        key = x["symbol"], x["con_id"], x["entry"]
        if key in seen:
            raise ValueError("duplicate marker")
        seen.add(key)
        h = path(x)
        outcomes = {rule: simulate(x, h, rule) for rule in RULES}
        original = len(x["bids"])
        x = followup(x)
        plans = {}
        for horizon in HORIZONS:
            p = proposal(x, horizon)
            mark = observe(x, p, detail=True)
            attempt = retry(dict(x, stop=p["stop"]), mark) if isinstance(mark, dict) else None
            plans[horizon] = dict(
                retry=attempt,
                plan=p,
                trade_label=trade_label(x, p),
                label=score(x, p),
                state=observe(x, p),
            )
        rows.append(
            dict(
                extra_bids=len(x["bids"]) - original,
                symbol=x["symbol"],
                entry=x["entry"],
                day=x["day"],
                phase=x["phase"],
                plans=plans,
                retry=retry(x, outcomes["fixed_2R"]),
                metrics={k: metrics(x, v) for k, v in outcomes.items()},
            )
        )
        groups.append((rows[-1], landmarks(x)))
    scores = walk_forward(groups)
    if diagnostics is not None:
        diagnostics.update(scores)
    return rows


def report(rows):
    summary = {}
    for name, group in [
        ("stocks", [r for r in rows if r["symbol"] not in ("SPY", "QQQ")]),
        ("benchmarks", [r for r in rows if r["symbol"] in ("SPY", "QQQ")]),
    ] + [(s, [r for r in rows if r["symbol"] == s]) for s in ("VBIO", "DFSC")]:
        out = dict(count=len(group), retry=Counter(x["retry"]["state"] for x in group), windows={})
        for h in HORIZONS:
            items = [x["plans"][h] for x in group]
            trades = [i["trade_label"]["absolute_errors"] for i in items if i["trade_label"]]
            scores = [i["label"]["absolute_errors"] for i in items if i["label"]]
            measures = {}
            for k in sorted({k for s in scores for k in s}):
                paired = [s for s in scores if k in s]
                measures[k] = dict(
                    n=len(paired),
                    mae_cents=mean(s[k] for s in paired),
                    flat_mae=mean(s["flat"] for s in paired),
                )
            out["windows"][h] = dict(
                states=Counter(i["state"] for i in items),
                scored=len(scores),
                errors=measures,
                trade_close_n=len(trades),
                trade_close_mae={k: mean(s[k] for s in trades) for k in ("flat", "impulse", "blend")}
                if trades
                else {},
            )
        out["policies"] = {k: stats([x["metrics"][k] for x in group]) for k in RULES}
        summary[name] = out
    return summary


if __name__ == "__main__":
    import sys

    with open(sys.argv[1]) as stream:
        data = json.load(stream)
    diagnostics = {}
    rows = evaluate(data, diagnostics)
    print(
        json.dumps(
            dict(
                execution_allowed=False,
                distribution_validation=diagnostics,
                summary=report(rows),
                by_day={
                    day: report([x for x in rows if x["day"] == day])
                    for day in sorted({x["day"] for x in rows})
                },
                rows=rows,
            ),
            allow_nan=False,
        )
    )
