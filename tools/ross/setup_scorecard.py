"""Pool saved setup_exits reports with --output NEW.json REPORT.json [REPORT.json ...].
Gross cents per share, no fees or fill inference. Only stream signals are eligible.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import isfinite
from statistics import median
from zoneinfo import ZoneInfo
import json

NY = ZoneInfo("America/New_York")
HORIZONS = ("30", "60", "120")
BASE = "FIXED_2R"


def instant(value):
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("unbound entry time")
    return at


def measures(rows, h):
    if not rows:
        return dict(entries=0, leaders=[], models={})
    outcomes = [r["callback_horizons"][h] for r in rows]
    models = {}
    for name in sorted(outcomes[0]):
        values = [m[name]["gross_cents"] for m in outcomes]
        delta = [x-m[BASE]["gross_cents"] for x,m in zip(values,outcomes)]
        models[name] = dict(gross_cents=sum(values), median_cents=median(values),
                            wins=sum(x>0 for x in values), losses=sum(x<0 for x in values),
                            sum_r=sum(x/(r["ask"]-r["stop"]) for x,r in zip(values,rows)),
                            delta_vs_2r=sum(delta), better=sum(x>0 for x in delta),
                            worse=sum(x<0 for x in delta), tied=delta.count(0),
                            delta_without_best=sum(delta)-max(delta) if len(delta)>1 else None)
    best = max(x["gross_cents"] for x in models.values())
    return dict(entries=len(rows), sessions=len({instant(r["entry"]).astimezone(NY).date() for r in rows}),
                symbols=len({r["symbol"] for r in rows}), models=models,
                leaders=[k for k,v in models.items() if v["gross_cents"]==best],
                best_gross_cents=best)


def forward(rows, h):
    """Freeze a unique profitable leader on prior dates only, compare to 2R on the next date."""
    days = defaultdict(list)
    for r in rows:
        days[instant(r["entry"]).astimezone(NY).date()].append(r)
    prior, checks = [], []
    for day in sorted(days):
        if prior:
            fit = measures(prior,h)
            if len(fit["leaders"])==1 and fit["best_gross_cents"]>0:
                name = fit["leaders"][0]
                test = measures(days[day],h)["models"][name]
                checks.append(dict(session=day.isoformat(), model=name, training_entries=len(prior),
                                   test_entries=len(days[day]), delta_vs_2r=test["delta_vs_2r"]))
        prior.extend(days[day])
    return checks


def scorecard(reports):
    seen, groups = {}, defaultdict(list)
    for report in reports:
        if report.get("execution_allowed") is not False:
            raise ValueError("expected research report")
        for r in report["rows"]:
            if r["lane"] != "STREAM" or r["symbol"] in ("SPY","QQQ"):
                continue
            key = r["event_id"]
            if not key or r.get("execution_allowed") is not False:
                raise ValueError("unbound event")
            if key in seen:
                if seen[key] != r:
                    raise ValueError("conflicting replay for event "+key)
                continue
            seen[key] = r
            groups[r["family"],r["timeframe"]].append(r)
    entries = sorted((r for r in seen.values() if r.get("callback_horizons")),
                     key=lambda r:(instant(r["entry"]),r["event_id"]))
    cards = []
    for h in HORIZONS:
        # Allocate the single slot globally, before grouping or checking coverage.
        free, kept, roster = None, set(), None
        blocked = False
        for r in entries:
            m = r["callback_horizons"][h]
            if roster is None:
                roster = set(m)
            if BASE not in m or set(m)!=roster or not r["ask"]>r["stop"]>0:
                raise ValueError("incompatible comparisons")
            for x in m.values():
                if x["state"]=="INCOMPLETE" and x["gross_cents"] is None:
                    continue
                if (x["state"] not in ("GAPPED","OBSERVED") or not isfinite(x["gross_cents"])
                        or not 0<x["seconds"]<=int(h)+30):
                    raise ValueError("invalid exit")
            start = instant(r["entry"])
            if blocked or (free and start<=free):
                continue
            kept.add(r["event_id"])
            if any(x["state"]=="INCOMPLETE" for x in m.values()):
                blocked = True
            else:
                free = start+timedelta(seconds=max(x["seconds"] for x in m.values()))
        for (family,tf), rows in sorted(groups.items()):
            for mode in ("parallel","single_slot"):
                cohort = [r for r in rows if r.get("callback_horizons")
                          and (mode=="parallel" or r["event_id"] in kept)]
                complete = [r for r in cohort if all(x["state"]!="INCOMPLETE"
                            for x in r["callback_horizons"][h].values())]
                clean = [r for r in complete if all(x["state"]=="OBSERVED" and x["max_gap_s"]<=2
                         for x in r["callback_horizons"][h].values())]
                cards.append(dict(family=family,timeframe=tf,horizon_s=int(h),mode=mode,
                                  signals=len(rows),started=len(cohort),
                                  selection_counts=dict(Counter(str(r.get("selection")) for r in cohort)),
                                  event_ids=[r["event_id"] for r in cohort],
                                  indicative=measures(complete,h),covered=measures(clean,h),
                                  forward_checks=forward(clean,h)))
    return dict(execution_allowed=False, automatic_pairing=False, unique_signals=len(seen),
                units="gross cents per share before costs", cards=cards)


if __name__=="__main__":
    import argparse
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports",nargs="+",type=Path)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    result=scorecard(json.loads(p.read_text(encoding="utf8")) for p in args.reports)
    with args.output.open("x",encoding="utf8") as f:
        json.dump(result,f,indent=2,allow_nan=False)
