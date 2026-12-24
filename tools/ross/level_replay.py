"""Offline, descriptive ten-second approaches to frozen levels. No trade authority."""
import io
import json
import math
from statistics import mean
from collections import Counter, defaultdict
from zipfile import ZipFile


def levels(bars):
    """Input oldest first. Use only pre-approach bars to establish resistance."""
    prices = [v[0] for v in bars[-20:]]
    if len(prices) < 20 or any(v[1] <= 0 for v in bars[-20:]):
        return {}
    ema = sum(prices[:9])/9
    for p in prices[9:]:
        ema += .2*(p-ema)
    return dict(ema9=ema, sma20=sum(prices)/20,
                rolling20_volume_weighted_close=sum(p*v for p, v in bars[-20:])/sum(v for _, v in bars[-20:]),
                whole_dollar=100*(math.floor(prices[-1]/100)+1),
                prior_close_high=max(prices[-12:]))


def approach(history):
    if len(history) < 21 or history[-1][1] <= 0:
        return []
    a, b, c = (r[0] for r in history[-3:])
    if not b < c:
        return []
    return [dict(level=name, cents=line, slowing=0 < c-b < b-a,
                 volume_rising=history[-1][1] > history[-2][1])
            for name, line in levels(history[:-1]).items()
            if b < line and 0 <= line-c <= max(1, .005*line)]


def outcome(line, future):
    if len(future) != 3 or any(v <= 0 for _, v in future):
        return "CENSORED"
    if all(p > line for p, _ in future[-2:]):
        return "HELD"
    if any(p > line for p, _ in future) and future[-1][0] <= line:
        return "REJECTED"
    return "LATE_CROSS" if future[-1][0] > line else "NO_CROSS"


def describe(rows):
    counts = Counter(x["result"] for x in rows)
    n = len(rows)-counts["CENSORED"]
    valid = [x for x in rows if x["result"] != "CENSORED"]
    symbols = {x["symbol"] for x in valid}
    symbol_rates = [mean(x["result"] == "HELD" for x in valid if x["symbol"] == sym)
                    for sym in sorted(symbols)]
    without = [mean(x["result"] == "HELD" for x in valid if x["symbol"] != sym)
               for sym in sorted(symbols) if len(symbols) > 1]
    return dict(counts=dict(counts), evaluable=n, symbols=len(symbols),
                equal_symbol_rate=mean(symbol_rates) if symbol_rates else None,
                omit_one_symbol_range=[min(without),max(without)] if without else None,
                held_frequency=counts["HELD"]/n if n else None)


def run(paths):
    from tools.ross.review_sessions import ordered_archives
    from src.strategies.ross_momentum.setup_progress import _sample
    archives = ordered_archives(paths)
    series = defaultdict(dict)
    for _, _, raw in archives:
        with ZipFile(io.BytesIO(raw)) as z:
            meta = json.loads(z.read("metadata.json"))
            if meta["execution_allowed"] is not False:
                raise ValueError("expected research capture")
            for r in map(json.loads, z.open("focus_bars.jsonl")):
                if r["kind"] != "TRADES_5S" or r["symbol"] in ("SPY", "QQQ"):
                    continue
                if r["connection_epoch"] != meta["connection_epoch"] or r["execution_allowed"] is not False:
                    raise ValueError("unbound candle")
                t = int(r["start"])
                sample = _sample(r, t)
                if not sample or sample[2].timestamp() > t+6:
                    continue
                key = meta["ny_date"], r["symbol"], r["con_id"], r["connection_epoch"], r["request_id"]
                tape = series[key]
                point = float(sample[0][-1]), int(sample[1])
                if tape.setdefault(t, point) != point:
                    tape[t] = None
    rows = []
    for key, tape in series.items():
        bars = {}
        for t in sorted(tape):
            if t%10 or not tape[t] or not tape.get(t+5):
                continue
            a, b = tape[t], tape[t+5]
            bars[t] = (b[0] if b[1] else a[0], a[1]+b[1])
        next_time = {}
        for t in bars:
            history = [bars.get(i, (0, 0)) for i in range(t-200, t+1, 10)]
            for event in approach(history):
                name = event["level"]
                if t < next_time.get(name, 0):
                    continue
                next_time[name] = t+30
                future = [bars.get(i, (0, 0)) for i in range(t+10, t+31, 10)]
                rows.append(dict(event, day=key[0], symbol=key[1], contract=key[2], epoch=key[3],
                                 request=key[4], close_epoch=t+10, price=bars[t][0],
                                 crossed_at_10s=(future[0][0] > event["cents"] if future[0][1] else None),
                                 result=outcome(event["cents"], future)))
    groups = defaultdict(list)
    for r in rows:
        for day in ("all", r["day"]):
            if r["crossed_at_10s"] is not None:
                groups[day+"/"+r["level"]+("/crossed10" if r["crossed_at_10s"] else "/waiting10")].append(r)
            for tag in ("all", "slowing" if r["slowing"] else "other",
                        "rising_volume" if r["volume_rising"] else "other_volume"):
                groups[day+"/"+r["level"]+"/"+tag].append(r)
    return dict(execution_allowed=False, recordings=[a[1] for a in archives], rows=rows,
                summaries={k: describe(v) for k, v in groups.items()})


def at_signal(tape, decision):
    """Rebuild only bars available on the trigger subscription by decision time."""
    from src.strategies.ross_momentum.setup_progress import _sample
    end = int(decision.timestamp())//10*10
    history = []
    for t in range(end-210, end, 10):
        pair = [_sample(tape.get(i, {}), i) for i in (t, t+5)]
        if any(not s or s[2] > decision for s in pair):
            return dict(state="MISSING_BARS")
        a, b = pair
        history.append((float((b if b[1] else a)[0][-1]), int(a[1]+b[1])))
    if any(v <= 0 for _, v in history):
        return dict(state="IDLE_BAR")
    return dict(state="READY", levels=levels(history[:-1]), approaches=approach(history))


if __name__ == "__main__":
    from tools.ross.market_replay import isolate
    import sys
    isolate()
    report = run(sys.argv[2:])
    with open(sys.argv[1], "x", encoding="utf-8") as f:
        json.dump(report, f, allow_nan=False, sort_keys=True)
