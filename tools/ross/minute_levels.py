"""Historical minute chart study only. Later backfills cannot establish live availability."""
import io
import json
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from zipfile import ZipFile
from zoneinfo import ZoneInfo
from tools.ross.level_replay import approach, outcome, describe

NY = ZoneInfo("America/New_York")


def session_points(tape, opening, end):
    total = weighted = Decimal(0)
    history, next_time = [], {}
    for t in range(opening, end, 60):
        point = tape.get(t)
        if point is None:
            break
        close, volume, wap = point
        prior = float(weighted/total) if total else None
        weighted += volume*wap
        total += volume
        history.append((float(close), int(volume)))
        if len(history) < 3 or min(v for _, v in history[-3:]) <= 0:
            continue
        a, b, c = [x[0] for x in history[-3:]]
        events = approach(history)
        if prior and b < c <= prior and prior-c <= max(1, .005*prior):
            events.append(dict(level="rth_vwap", cents=prior, slowing=c-b < b-a,
                               volume_rising=volume > history[-2][1]))
        for event in events:
            name = event["level"]
            if t < next_time.get(name, 0):
                continue
            next_time[name] = t+180
            future = [tape.get(i) if i < end else None for i in range(t+60,t+181,60)]
            pairs = [(float(p[0]), int(p[1])) if p else (0,0) for p in future]
            result = outcome(event["cents"], pairs)
            yield dict(event, close_epoch=t+60, crossed_at_1m=pairs[0][0] > event["cents"] if pairs[0][1] else None,
                       later_cents=round(pairs[2][0]-pairs[0][0], 6) if result != "CENSORED" else None,
                       result=result)


def run(paths):
    from tools.ross.review_sessions import ordered_archives
    archives = ordered_archives(paths)
    series = defaultdict(dict)
    for _, _, raw in archives:
        with ZipFile(io.BytesIO(raw)) as z:
            meta = json.loads(z.read("metadata.json"))
            if meta["execution_allowed"] is not False:
                raise ValueError("research only")
            for block in json.loads(z.read("context.json")):
                if (block["kind"] != "minute" or block.get("state") != "COMPLETE"
                        or block.get("what") != "TRADES" or block.get("bar_size") != "1 min"
                        or block["symbol"] in ("SPY","QQQ")):
                    continue
                request = datetime.fromisoformat(block["requested_utc"])
                if request.utcoffset() is None:
                    raise ValueError("naive request")
                for item in block["items"]:
                    t = int(item["date"])
                    when = datetime.fromtimestamp(t, timezone.utc).astimezone(NY)
                    if (when.date().isoformat() != meta["ny_date"] or not 570 <= when.hour*60+when.minute < 960
                            or t%60 or t+60 > request.timestamp() or "wap" not in item):
                        continue
                    close, vol, wap = map(lambda v: Decimal(str(v)), (item["ohlc"][3],item["volume"],item["wap"]))
                    if not all(x.is_finite() for x in (close,vol,wap)) or vol < 0 or vol != int(vol):
                        continue
                    if vol and (close <= 0 or wap <= 0):
                        continue
                    tape = series[meta["ny_date"], block["symbol"], block["con_id"]]
                    point = close*100, vol, wap*100 if vol else Decimal(0)
                    if tape.setdefault(t, point) != point:
                        tape[t] = None
    rows = []
    for (day, symbol, cid), tape in series.items():
        opening = int(datetime.fromisoformat(day).replace(hour=9, minute=30, tzinfo=NY).timestamp())
        for item in session_points(tape, opening, opening+390*60):
            rows.append(dict(item, day=day, symbol=symbol, con_id=cid))
    groups = defaultdict(list)
    for r in rows:
        for day in ("all",r["day"]):
            if r["crossed_at_1m"] is not None:
                groups[day+"/"+r["level"]+("/cross" if r["crossed_at_1m"] else "/wait")].append(r)
            for tag in ("all","slow" if r["slowing"] else "other"):
                groups[day+"/"+r["level"]+"/"+tag].append(r)
    from statistics import median
    def summarize(rows):
        deltas = [r["later_cents"] for r in rows if r["later_cents"] is not None]
        return dict(describe(rows), later_up=sum(x>0 for x in deltas),
                    later_flat=sum(x==0 for x in deltas), median_change_cents=median(deltas) if deltas else None)
    return dict(execution_allowed=False, source="RETROSPECTIVE_MINUTE_BACKFILL", rows=rows,
                recordings=[a[1] for a in archives], summaries={k:summarize(v) for k,v in groups.items()})


if __name__ == "__main__":
    import sys
    from tools.ross.market_replay import isolate
    isolate()
    report = run(sys.argv[2:])
    with open(sys.argv[1],"x",encoding="utf-8") as f:
        json.dump(report,f,allow_nan=False,sort_keys=True)
