"""Offline one-share setup studies. Do not promote historical detections or gapped marks."""
from collections import Counter, defaultdict
from math import isfinite
import csv
from datetime import timedelta
from io import BytesIO, TextIOWrapper
import json
from zipfile import ZipFile

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum import natural_review
from src.strategies.ross_momentum.observation_management import compare_exits, _bound
from src.strategies.ross_momentum.observation_replay import usable, stamp
from tools.ross.review_sessions import ordered_archives
from tools.ross.protection_study import experiments, frame_warning, downside_check


def triggers(z, epoch):
    natural = {x["event_id"]:x for x in natural_review.review(z)["events"]}
    books = {}
    found = {}
    for r in map(json.loads,z.open("focus_bars.jsonl")):
        if r["kind"] == "FRESH_BOOK_STUDY":
            books[r["event_id"]] = r
        if r["kind"] != "CHART_REVIEW" or r["risk_off"] or r["symbol"] in ("SPY","QQQ"):
            continue
        for t in r["triggers"]:
            key = t["event_id"]
            if key in natural and t["bar_close_utc"] == r["bar_close_utc"]:
                found[key] = dict(t, symbol=r["symbol"], con_id=r["con_id"], epoch=epoch,
                                  chart_request=r["request_id"], decision=r["finished_utc"], selection=natural[key]["prior_selection"])
    for key, item in found.items():
        book = books.get(key)
        if book and (stamp(item["decision"]) <= stamp(book["frozen_utc"])
                     < stamp(item["bar_close_utc"])+timedelta(seconds=10)):
            item["book"] = book
        yield item


def read_books(z, epoch, wanted, offset):
    with TextIOWrapper(z.open("seconds.csv")) as f:
        for i, r in enumerate(csv.DictReader(f),1):
            if r["symbol"] not in wanted or r["state"]!="LIVE" or r["broker_error"] or r["feed_conflict"] not in ("","False"):
                continue
            try:
                cid = int(r["con_id"])
                q = dict(r, con_id=cid, request_id=offset+i, stream_id=int(r["stream_id"]),
                         frozen_utc=r["time_utc"], market_data_type=int(r["market_data_type"]),feed_conflict=False)
                b = usable(dict(q,direct_quote=q),direct=True)
                if b:
                    yield (epoch,r["symbol"],cid), b
            except (ValueError,KeyError,TypeError,ArithmeticError,OSError):
                continue


def study(t, quotes, lane, ticks, bars=None):
    stock = CandidateIdentity(t["symbol"],con_id=t["con_id"],currency="USD")
    close = stamp(t["bar_close_utc"])
    if lane not in ("STREAM", "HISTORICAL_DECISION", "HINDSIGHT") or stamp(t["decision"]) < close:
        raise ValueError("invalid setup clock")
    row = dict(event_id=t["event_id"], symbol=t["symbol"], family=t["family"], timeframe=t["timeframe"],
               lane=lane, bar_close_utc=t["bar_close_utc"], decision=t["decision"],
               trigger=t["trigger_cents"], stop=t["stop_cents"], selection=t.get("selection"),
               execution_allowed=False)
    if lane == "STREAM":
        book = t.get("book")
        if not book:
            return dict(row,state="NO_BOOK")
        starts = [i for i,(at,bid,ask,q) in enumerate(quotes)
                  if at==stamp(book["frozen_utc"]) and q["stream_id"]==book["quote_id"]
                  and (bid,ask)==(book["bid_cents"],book["ask_cents"])]
        if len(starts)!=1:
            return dict(row,state="UNBOUND_BOOK")
        i = starts[0]
    else:
        ready = close if lane=="HINDSIGHT" else stamp(t["decision"])
        i = next((j for j,b in enumerate(quotes) if ready<=b[0]<close+timedelta(seconds=10)
                  and _bound(stock,b)),None)
        if i is None:
            return dict(row,state="LATE_OR_MISSING")
    at,bid,ask,q = quotes[i]
    if not _bound(stock,quotes[i]) or not 0<t["stop_cents"]<t["trigger_cents"]:
        return dict(row,state="INVALID")
    path=[]
    for b in quotes[i:]:
        if b[0]>at+timedelta(seconds=150) or b[3]["stream_id"]!=q["stream_id"] or b[3]["requested_utc"]!=q["requested_utc"]:
            break
        if _bound(stock,b):
            path.append(b)
    report = compare_exits(stock,path,direct_stop_cents=t["stop_cents"],include_3r=True,include_liquidity=True)
    warning = frame_warning(bars or {}, at) if lane=="STREAM" else None
    opening = {}
    trials = callback_study(t,path[0],ticks,warning,opening) if report["state"]!="ENTRY_BLOCKED" else {}
    return dict(row, reversal=warning, state=report["state"], entry=at.isoformat(), ask=ask, bid=bid,
                above_trigger=ask>=t["trigger_cents"], policies=report["outcomes"],
                callback_horizons=trials, opening=opening)


def replay(paths):
    archives = ordered_archives(paths)
    jobs, historical, quotes = {}, {}, defaultdict(list)
    bars=defaultdict(dict)
    for _,_,raw in archives:
        with ZipFile(BytesIO(raw)) as z:
            epoch = json.loads(z.read("metadata.json"))["connection_epoch"]
            for record in map(json.loads,z.open("focus_bars.jsonl")):
                if record["kind"]=="TRADES_5S" and record["connection_epoch"]==epoch:
                    key=epoch,record["symbol"],record["con_id"],record["request_id"]
                    start=int(record["start"])
                    bars[key][start]=None if start in bars[key] else record
            for t in triggers(z,epoch):
                if t["event_id"] in jobs:
                    raise ValueError("duplicate trigger")
                jobs[t["event_id"]]=t
            with TextIOWrapper(z.open("engine2_triggers.csv")) as f:
                for r in csv.DictReader(f):
                    if r["symbol"] in ("SPY","QQQ") or r["source"]!="E2_HISTORICAL_ONLY":
                        continue
                    t = dict(r,epoch=epoch,con_id=int(r["con_id"]),trigger_cents=int(r["trigger_cents"]),
                             stop_cents=int(r["stop_cents"]),decision=r.get("decision_utc") or r["decision_uk"])
                    t["bar_close_utc"]=r.get("bar_close_utc") or r["bar_close_uk"]
                    historical.setdefault(t["event_id"],t)
    wanted = defaultdict(set)
    for t in [*jobs.values(),*historical.values()]:
        start=stamp(t["bar_close_utc"])
        for i,(when,_,_) in enumerate(archives):
            if when<=start+timedelta(seconds=160) and when+timedelta(seconds=901)>=start:
                wanted[i].add(t["symbol"])
    ticks=defaultdict(list)
    for i,(_,_,raw) in enumerate(archives):
        if wanted[i]:
            with ZipFile(BytesIO(raw)) as z:
                epoch = json.loads(z.read("metadata.json"))["connection_epoch"]
                if "quote_events.csv" in z.namelist():
                    with TextIOWrapper(z.open("quote_events.csv")) as f:
                        for tick in csv.DictReader(f):
                            if tick["symbol"] in wanted[i] and tick["connection_epoch"]==str(epoch):
                                ticks[epoch,tick["symbol"],int(tick["con_id"])].append(tick)
                for key,b in read_books(z,epoch,wanted[i],i*10000000):
                    quotes[key].append(b)
    rows=[]
    for lane,group in (("STREAM",jobs),("HISTORICAL_DECISION",historical),("HINDSIGHT",historical)):
        for t in sorted(group.values(),key=lambda r:stamp(r["bar_close_utc"])):
            path=quotes[t["epoch"],t["symbol"],t["con_id"]]
            rows.append(study(t,path,lane,ticks[t["epoch"],t["symbol"],t["con_id"]],
                              bars.get((t["epoch"],t["symbol"],t["con_id"],t.get("chart_request")))))
    from tools.ross.setup_scorecard import scorecard
    cards = scorecard([dict(rows=rows, execution_allowed=False)])
    return dict(setup_scorecard=cards, sequential=sequential(rows), comparisons=summary(rows),execution_allowed=False,windows=len(archives),unique_events=len(jobs.keys()|historical.keys()),
                rows=rows,counts={k:dict(Counter(r["state"] for r in rows if r["lane"]==k))
                                  for k in sorted({r["lane"] for r in rows})})


def bid_grid(entry, ask, stop, bids, horizon=120):
    """Same bid path for every hypothesis. Half-risk distances round up to a cent."""
    risk = ask-stop
    if horizon not in (30,60,120) or risk<=0:
        raise ValueError("invalid risk")
    from tools.ross.adaptive_trail import AdaptiveTrail
    bids = tuple(bids)
    adaptive = AdaptiveTrail(entry, ask, stop, horizon)
    for when, bid in bids:
        adaptive.bid(when, bid)
    results = {"ADAPTIVE_TRAIL": adaptive.snapshot()}
    modes = [("FIXED_2R",0,0),("FIXED_3R",0,0),("BREAKEVEN_2R",2,0)]
    modes += [(f"TRAIL_{a/2:g}R_BY_{w/2:g}R",a,w) for a in (1,2,3,4) for w in (1,2,3) if w<=a]
    for name, activation, width in modes:
        active, last, gap, raises = stop, entry, 0, 0
        result = dict(state="INCOMPLETE", gross_cents=None)
        for when,bid in bids:
            if when<last or when<=entry or not isfinite(bid) or bid<=0:
                raise ValueError("noncausal bid")
            age=(when-entry).total_seconds()
            if age>horizon+30:
                break
            gap=max(gap,(when-last).total_seconds())
            last=when
            if bid<=active:
                exit_kind="RAISED_STOP" if raises else "INITIAL_STOP"
            elif age>=horizon:
                exit_kind="TIMEOUT"
            elif not width and bid>=ask+(3 if name=="FIXED_3R" else 2)*risk:
                exit_kind="TARGET"
            else:
                if activation and (bid-ask)*2>=activation*risk:
                    candidate=int(bid)-(width*risk+1)//2 if width else ask
                    if candidate>active:
                        active=candidate
                        raises+=1
                continue
            result=dict(state="GAPPED" if gap>2 else "OBSERVED", reason=exit_kind,
                        gross_cents=float(bid-ask),seconds=age,exit_bid=float(bid))
            break
        results[name]=dict(result,raises=raises,active_stop=active,max_gap_s=gap)
    return results


def callback_study(t, first, ticks, warning=None, opening=None):
    from src.strategies.ross_momentum.observation_management import _open_sim
    from src.strategies.ross_momentum.protective_bid import ProtectiveBid
    from src.strategies.ross_momentum.three_engine_replay import Plan

    stock=CandidateIdentity(t["symbol"],con_id=t["con_id"],currency="USD")
    entered,_,ask,q=first
    created=int(entered.timestamp())
    plan=Plan(stock,"setup-replay",frozenset(),created,created+10,ask,t["stop_cents"],ask,1,family="MANUAL")
    account,key=_open_sim(stock,plan,created,ask,True)
    if not key:
        return {}
    watch=ProtectiveBid(account,key,entered=entered,epoch=t["epoch"],stream=q["stream_id"],
                        requested=stamp(q["requested_utc"]),live_since=stamp(q["market_data_type_received_utc"]))
    bids=[]
    replacements = 0
    opening_fields = Counter()
    market_seconds = Counter()
    for tick in ticks:
        now=stamp(tick["received_utc"])
        if now<=entered or now>entered+timedelta(seconds=150):
            continue
        if (now-entered).total_seconds() <= 2:
            if str(tick["stream_id"]) == str(watch.stream) and str(tick["connection_epoch"]) == str(watch.epoch):
                opening_fields[tick["field"]] += 1
                if tick["field"] == "paired_book":
                    import json
                    try:
                        second = json.loads(tick["value"])["second"]
                        if type(second) is not int:
                            raise ValueError
                        offset = second - int(entered.timestamp())
                        market_seconds["prior" if offset < 0 else "ambiguous" if not offset else "later"] += 1
                    except (TypeError, ValueError, KeyError):
                        market_seconds["invalid"] += 1
            else:
                opening_fields["OTHER_STREAM"] += 1
        before=watch.observed_bids
        signal=watch.on_callback(tick,now=now)
        if watch.observed_bids>before:
            bids.append(watch.last_bid[:2])
        if watch.retired and not signal and opening is not None:
            resumed = watch.resume_sim_stream(tick, now=now)
            if resumed is not None:
                replacements += 1
                watch = resumed
                continue
        if signal or watch.retired:
            break
    if opening is not None:
        from tools.ross.protection_study import opening_probe
        opening.update(opening_probe(entered,first[1],ask,t["stop_cents"],t["trigger_cents"],bids),
                       paired_seconds_first_2s=dict(market_seconds),
                       validated_path=[[(at-entered).total_seconds(),str(price)] for at,price in bids],
                       fields_first_2s=dict(opening_fields), replacements_150s=replacements, terminal_reason=watch.retirement_reason)
    if warning is not None:
        warning["outcome_30s"] = downside_check(entered,ask,t["stop_cents"],bids)
    return {str(h):dict(bid_grid(entered,ask,t["stop_cents"],bids,h),
                        **experiments(entered,ask,t["stop_cents"],t["trigger_cents"],bids,h))
            for h in (30,60,120)}


def summary(rows):
    """Use the same completed events for all models. Keep the three clocks separate."""
    out = {}
    for lane in sorted({r["lane"] for r in rows}):
        out[lane] = {}
        for h in ("30", "60", "120"):
            pairs = [(r, r["callback_horizons"][h]) for r in rows
                     if r["lane"] == lane and r.get("callback_horizons")]
            models = set().union(*(m for _,m in pairs))
            complete = [(r,m) for r,m in pairs if set(m)==models and all(
                v["gross_cents"] is not None for v in m.values())]
            covered = [(r,m) for r,m in complete if all(v["state"]=="OBSERVED" for v in m.values())]
            stats = {}
            for name in sorted(models):
                values = [m[name]["gross_cents"] for _,m in complete]
                stats[name] = dict(
                    observed_only_cents=sum(m[name]["gross_cents"] for _,m in covered) if covered else None,
                    indicative_cents=sum(values) if values else None,
                    sum_r=sum(m[name]["gross_cents"]/(r["ask"]-r["stop"]) for r,m in complete) if complete else None,
                    wins=sum(x>0 for x in values), losses=sum(x<0 for x in values),
                    raised=sum(m[name]["raises"]>0 for _,m in complete))
            out[lane][h] = dict(started=len(pairs), complete=len(complete), covered=len(covered), models=stats)
    return out


def sequential(rows):
    """Single slot across policies. Reserve until all variants finish, never reuse a missing exit."""
    results = {}
    for horizon in ("30", "60", "120"):
        free = None
        excluded, kept = [], []
        stream = [r for r in rows if r["lane"]=="STREAM" and r.get("callback_horizons")]
        for r in sorted(stream, key=lambda x:(stamp(x["entry"]),x["event_id"])):
            start = stamp(r["entry"])
            if free is not None and start <= free:
                excluded.append(r["event_id"])
                continue
            kept.append(r)
            outcomes = r["callback_horizons"][horizon].values()
            if any(value["state"]=="INCOMPLETE" for value in outcomes):
                break
            free = start + timedelta(seconds=max(value["seconds"] for value in outcomes))
        results[horizon] = dict(excluded_overlaps=excluded, event_ids=[r["event_id"] for r in kept],
                                comparison=summary(kept)["STREAM"][horizon] if kept else None)
    return results


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives",nargs="+")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = replay(args.archives)
    with open(args.output,"x",encoding="utf8") as output:
        json.dump(result,output,allow_nan=False,indent=2)
    print(result["counts"])
