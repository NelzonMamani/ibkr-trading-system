"""Export sealed PAPER journal cohorts. Never connect to a broker or send an order."""
import argparse
import csv
from collections import defaultdict
from math import isfinite
from pathlib import Path

from src.core.ross_research_routes import source


def tables(reports):
    runs = set()
    seen = set()
    entries = set()
    focus, signals, trials, fills, patterns = [], [], [], [], []
    groups = defaultdict(list)
    for report in reports:
        run = report["run"]
        if not run or report.get("execution_allowed") is not False or report.get("lane")!="PAPER_SIGNAL_SHADOW":
            raise ValueError("expected a sealed PAPER research report")
        if run in runs:
            raise ValueError("duplicate run")
        runs.add(run)
        by_cycle = {}
        blocked = defaultdict(list)
        for event in report.get("admission_blocks",[]):
            blocked[event["cycle"],event["symbol"]].append(str(event["code"]))
        for sel in report["route_cycles"]:
            cycle = sel["cycle"]
            by_cycle[cycle] = sel
            top = sel.get("top5",{})
            names = set(sel.get("automatic",[])+sel.get("manual",[])+sel["evaluated"])
            names.update(top.get("ranks",{}))
            for symbol in sorted(names):
                for pattern in sel.get("patterns",{}).get(symbol,[]):
                    patterns.append(dict(run=run,cycle=cycle,scan_time=sel.get("scan_time"),symbol=symbol,
                                         route=source(sel,symbol),pattern=pattern,
                                         review_label="UNREVIEWED",review_notes=""))
                focus.append(dict(run=run, cycle=cycle, scan_time=sel.get("scan_time"),symbol=symbol, route=source(sel,symbol),
                                  scanner_rank=top.get("ranks",{}).get(symbol),
                                  admission_blocks="|".join(blocked[cycle,symbol]),
                                  exclusion=top.get("excluded",{}).get(symbol),
                                  evaluated=symbol in sel["evaluated"],
                                  engine2_input=symbol in sel["engine2_inputs"] if "engine2_inputs" in sel else None,
                                  setup_recorded=symbol in sel.get("setups",[]),
                                  stream_bound=symbol in sel.get("streams",{})))
        receipt = report["receipt_review"]
        fills.append(dict(run=run,route=source(by_cycle.get(receipt.get("cycle")),receipt.get("symbol")),
                          **{k:receipt.get(k) for k in ("cycle","symbol","state","terminal_inventory",
                              "stop_ack_observed","buy","sell","gross_usd","net_usd","net_r")}))
        for i, row in enumerate(report["decisions"]):
            sig = row["signal"]
            symbol, family = sig["symbol"], sig.get("setup_family_id")
            route = source(row.get("selection"), symbol)
            when = row["signal_utc"]
            occurrence = sig.get("occurrence_id") or sig.get("bar_close_utc")
            token = (run,symbol,family,sig.get("timeframe"),str(occurrence or when))
            key = (run, row.get("con_id"),row.get("entry_utc"))
            eligible = (bool(family) and route!="OTHER" and symbol not in {"SPY","QQQ"}
                        and row["state"]=="MATCHED" and not row.get("shared_entry")
                        and row.get("entry_utc") and row.get("con_id") and key not in entries and token not in seen)
            if eligible:
                seen.add(token)
                entries.add(key)
            base = dict(run=run, case=i+1, cycle=sig["cycle"],symbol=symbol, route=route,
                        family=family,timeframe=sig.get("timeframe"),signal_utc=when)
            signals.append(dict(base, state=row["state"], trigger_ready=sig.get("trigger_ready"),
                                occurrence=occurrence, entry_utc=row.get("entry_utc"),
                                review_label="UNREVIEWED",review_notes=""))
            for horizon, grid in ((row.get("first_touch") or {}).get("parallel") or {}).items():
                if not grid:
                    continue
                complete = bool(eligible and len(grid)==18 and all(v["state"]=="OBSERVED"
                                and type(v.get("gross_cents")) in (int,float) and isfinite(v["gross_cents"])
                                for v in grid.values()))
                for name, result in sorted(grid.items()):
                    value = result.get("gross_cents")
                    trials.append(dict(base,horizon_s=horizon,policy=name,state=result["state"],
                                       gross_cents=value, matched_complete=complete))
                    if complete:
                        groups[route,family,str(sig.get("timeframe") or ""),horizon,name].append(value)
    scores = []
    for (route,family,tf,horizon,name), values in sorted(groups.items()):
        wins = sum(x>0 for x in values)
        scores.append(dict(route=route,family=family,timeframe=tf,horizon_s=horizon,policy=name,
                           n=len(values),wins=wins,losses=sum(x<0 for x in values),flat=values.count(0),
                           win_rate=wins/len(values),mean_gross_cents=sum(values)/len(values),
                           total_gross_cents=sum(values)))
    return dict(focus=focus,pattern_reviews=patterns,signals=signals,shadow_trials=trials,shadow_scores=scores,paper_receipts=fills)


def export(reports, folder):
    data = tables(reports)
    empty_headers = {
        "focus":"run cycle scan_time symbol route scanner_rank admission_blocks exclusion evaluated engine2_input setup_recorded stream_bound",
        "pattern_reviews":"run cycle scan_time symbol route pattern review_label review_notes",
        "signals":"run case cycle symbol route family timeframe signal_utc state trigger_ready occurrence entry_utc review_label review_notes",
        "shadow_trials":"run case cycle symbol route family timeframe signal_utc horizon_s policy state gross_cents matched_complete",
        "shadow_scores":"route family timeframe horizon_s policy n wins losses flat win_rate mean_gross_cents total_gross_cents",
        "paper_receipts":"run route cycle symbol state terminal_inventory stop_ack_observed buy sell gross_usd net_usd net_r",
    }
    folder.mkdir(mode=0o700,parents=True,exist_ok=False)
    for name, rows in data.items():
        with (folder/(name+".csv")).open("x",newline="",encoding="utf-8-sig") as f:
            if not rows:
                csv.writer(f).writerow(empty_headers[name].split())
            else:
                writer = csv.DictWriter(f,fieldnames=list(rows[0]))
                writer.writeheader()
                for row in rows:
                    writer.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@"))
                                              else v) for k,v in row.items()})
    return {name:len(rows) for name, rows in data.items()}


if __name__=="__main__":
    from tools.ross.paper_experiments import review
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("journals",nargs="+",type=Path)
    args=parser.parse_args()
    print(export((review(p) for p in args.journals), args.output))
