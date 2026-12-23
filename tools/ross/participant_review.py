"""Optional offline P01 study of print concentration and displayed liquidity replenishment."""
import csv
import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from io import TextIOWrapper
from statistics import median
from zipfile import ZipFile

from src.strategies.ross_momentum.level1_pressure import Pressure, instant
from src.strategies.ross_momentum.observation_pulse import validated_print


def concentration(sizes):
    if not sizes:
        return None
    ordered = sorted(sizes, reverse=True)
    n = len(ordered)
    top = (n + 49) // 50
    total = sum(ordered)
    return dict(prints=n, mean=float(total/n), median=float(median(ordered)),
                largest=float(ordered[0]), top_count=top, top_share=float(sum(ordered[:top])/total))


def inspect_stream(trial):
    pressure = Pressure(trial)
    sizes, episodes = [], []
    prior = set()
    # Advance through each timestamp once, including all callbacks tied at that time.
    while pressure.next is not None:
        t = instant(pressure.next["received_utc"]) + timedelta(microseconds=1)
        pressure.at(t, 0)
        book = pressure.snapshot(t)
        active = set()
        if book:
            features = pressure.at(t, book[0]*100)
            for side, price in zip(("bid", "ask"), book):
                if features.get(side + "_absorption"):
                    active.add((side, price))
                    if (side, price) not in prior:
                        episodes.append(dict(observed_utc=t.isoformat(), side=side, price=str(price),
                                             reloads=features[side+"_reloads"]))
        prior = active
    for tick in trial["tape"]:
        if (tick["field"] == "rt_volume" and tick["market_data_type"] == "1"
                and not tick["broker_error"] and tick["feed_conflict"] in ("", "False")):
            data = validated_print(tick["value"], instant(tick["received_utc"]))
            if data["fresh"] and data["single"] and Decimal(data["size_raw"]) > 0:
                sizes.append(Decimal(data["size_raw"]))
    return dict(symbol=trial["symbol"], con_id=trial["con_id"], stream=trial["stream"],
                concentration=concentration(sizes), possible_absorption=episodes)


def review(z):
    meta = json.loads(z.read("metadata.json"))
    if meta.get("execution_allowed") is not False or meta.get("quote_events_dropped") != 0:
        raise ValueError("requires a complete read-only journal")
    groups = defaultdict(list)
    with TextIOWrapper(z.open("quote_events.csv")) as source:
        for seq, r in enumerate(csv.DictReader(source), 1):
            if int(r["connection_epoch"]) != meta["connection_epoch"] or int(r["sequence"]) != seq:
                raise ValueError("journal mismatch")
            groups[r["symbol"], int(r["con_id"]), int(r["stream_id"]), r["requested_utc"]].append(r)
    if sum(map(len, groups.values())) != meta["quote_events"]:
        raise ValueError("incomplete journal")
    return dict(execution_allowed=False, iceberg_confirmed=False, streams=[
        inspect_stream(dict(symbol=s, con_id=c, stream=i, requested=q,
                            epoch=meta["connection_epoch"], tape=tape))
        for (s,c,i,q), tape in groups.items()])


def grouped_episodes(stream, cooldown=10):
    """Merge overlapping same-side/price evidence without crossing subscription boundaries."""
    groups = []
    last = {}
    for e in sorted(stream["possible_absorption"], key=lambda x: instant(x["observed_utc"])):
        key = e["side"], Decimal(e["price"])
        now = instant(e["observed_utc"])
        if key not in last or (now - instant(last[key]["last_utc"])).total_seconds() > cooldown:
            last[key] = dict(e, detections=0)
            groups.append(last[key])
        last[key]["last_utc"] = e["observed_utc"]
        last[key]["detections"] += 1
    return groups


def response(episode, ticks, horizon=5):
    """First post-flag bid versus first bid at/after horizon. Descriptive, never executable."""
    start = instant(episode["observed_utc"])
    prior = start
    first = None
    for tick in ticks:
        at = instant(tick["received_utc"])
        age = (at - start).total_seconds()
        if age < 0:
            continue
        if age > horizon+1 or tick["broker_error"] or tick["market_data_type"] != "1" or tick["feed_conflict"] not in ("", "False"):
            return None
        if tick["field"] != "bid":
            continue
        if not prior <= at <= prior + timedelta(seconds=2):
            return None
        price = Decimal(tick["value"])
        if not price.is_finite() or price <= 0:
            return None
        if first is None:
            if age > 1:
                return None
            first = price
        prior = at
        if age >= horizon:
            return float((price-first)*100)
    return None


def followup(z, result):
    """Scope follow-up to the exact stream and contract. Do not merge across archive boundaries."""
    if result.get("execution_allowed") is not False or result.get("iceberg_confirmed") is not False:
        raise ValueError("research only")
    groups = {}
    for stream in result["streams"]:
        if stream["possible_absorption"]:
            key = stream["symbol"], stream["con_id"], stream["stream"]
            if key in groups:
                raise ValueError("ambiguous subscription")
            groups[key] = grouped_episodes(stream)
    if not groups:
        return []
    tape = defaultdict(list)
    epoch = json.loads(z.read("metadata.json"))["connection_epoch"]
    with TextIOWrapper(z.open("quote_events.csv")) as source:
        for r in csv.DictReader(source):
            key = r["symbol"], int(r["con_id"]), int(r["stream_id"])
            if key in groups:
                if int(r["connection_epoch"]) != epoch:
                    raise ValueError("wrong session")
                tape[key].append(r)
    rows = []
    for key, episodes in groups.items():
        if len({r["requested_utc"] for r in tape[key]}) != 1:
            raise ValueError("ambiguous request")
        for e in episodes:
            rows.append(dict(e, symbol=key[0], con_id=key[1], stream=key[2],
                             bid_change_5s_cents=response(e, tape[key]), execution_allowed=False))
    return rows


if __name__ == "__main__":
    import sys
    with ZipFile(sys.argv[1]) as archive:
        result = review(archive)
        result["episodes"] = followup(archive, result)
        print(json.dumps(result))
