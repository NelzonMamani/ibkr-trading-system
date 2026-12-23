"""P01 callback-time diagnostics. Strictly offline, no order or fill inference."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from csv import DictReader
from datetime import timedelta
from itertools import groupby
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
from zipfile import ZipFile

from src.strategies.ross_momentum.focus_bidask import instant
from src.strategies.ross_momentum.level1_pressure import Pressure
from src.strategies.ross_momentum.exit_metrics import metrics
from tools.ross.micro_paths import study
from tools.ross.review_sessions import ordered_archives


def segments(rows, *, paired=False, signal=None):
    """Break on ambiguous receipts, invalid feeds, replacement or clock discontinuity."""
    book = pair_id = market = None
    bids, quotes = [], []
    for t, group in groupby(rows, key=lambda r: instant(r["received_utc"])):
        batch = list(group)
        row = batch[0]
        try:
            allowed = ("paired_book",) if paired else ("bid", "ask")
            if len(batch) != 1 or row["field"] not in allowed:
                raise ValueError("ambiguous quote")
            if book is None:
                book = Pressure(dict(symbol=row["symbol"], con_id=int(row["con_id"]),
                                     epoch=int(row["connection_epoch"]), stream=int(row["stream_id"]),
                                     requested=row["requested_utc"]))
            seq = int(row["sequence"])
            if seq <= book.sequence or (book.last and t <= book.last):
                raise ValueError("ambiguous quote order")
            book.sequence = seq
            book.apply(row, t)
            if paired:
                second = book.book["bid"][2]
                if pair_id and (book.pair_id != pair_id or second < market):
                    raise ValueError("pair replaced or time regressed")
                pair_id, market = book.pair_id, second
        except (ValueError, ArithmeticError, KeyError, TypeError, AttributeError):
            pair_id = market = None
            yield bids, quotes, t
            bids, quotes, book = [], [], None
            continue
        if paired and signal is not None and market <= signal.timestamp():
            continue
        if paired or row["field"] == "bid":
            bids.append((t, float(book.book["bid"][0] * 100)))
        if "bid" in book.book and "ask" in book.book:
            bid, bt, _ = book.book["bid"]
            ask, at, _ = book.book["ask"]
            if bid < ask and (t - min(bt, at)).total_seconds() <= .5:
                origin = t.fromtimestamp(market, t.tzinfo) if paired else min(bt, at)
                quotes.append((t, origin, float(bid * 100), float(ask * 100)))
    yield bids, quotes, None


def projections(bids):
    """Project a bounded impulse, then score separately against an unchanged bid."""
    for i in range(2, len(bids)):
        t, price = bids[i]
        start, prior = bids[i - 2]
        mid, middle = bids[i - 1]
        span = (t - start).total_seconds()
        if not .1 <= span <= .5 or not start < mid < t:
            continue
        if min(mid - start, t - mid) < timedelta(milliseconds=25):
            continue
        for ms in (250, 500):
            move = (price - prior) * min(1, ms / (span * 1000))
            if (middle - prior) * (price - middle) <= 0:
                move = 0
            yield i, ms, move


def damped(bids, i, move, quotes):
    """Test continued pressure only with a current offer and intact recent spread."""
    now, price = bids[i]
    current = quotes.get(now)
    prior = quotes.get(bids[i-1][0])
    if not current or not prior:
        return None
    spread = current[3] - price
    if spread > prior[3] - prior[2] + 1e-8 or move * (current[3] - prior[3]) <= 0:
        return None
    return max(-spread / 2, min(spread / 2, move / 4))


def score(bids, totals, quotes=(), guarded=None):
    books = {q[0]: q for q in quotes}
    times = [t for t, _ in bids]
    for i, ms, move in projections(bids):
        count = totals[ms]
        count["eligible"] += 1
        if move == 0:
            continue
        count["directional"] += 1
        alternatives = [(count, move)]
        if guarded is not None:
            candidate = damped(bids, i, move, books)
            guarded[ms]["eligible"] += 1
            if candidate is not None:
                guarded[ms]["directional"] += 1
                alternatives.append((guarded[ms], candidate))
        horizon = times[i] + timedelta(milliseconds=ms)
        j = bisect_left(times, horizon)
        if j == len(times) or times[j] - horizon > timedelta(milliseconds=100):
            continue
        actual = bids[j][1] - bids[i][1]
        for bucket, predicted in alternatives:
            bucket["scored"] += 1
            bucket["error_cents"] += abs(actual - predicted)
            bucket["flat_error_cents"] += abs(actual)
            bucket["correct_direction"] += int(predicted * actual > 0)


def excursion(signal, bids, quotes, floor, *, deadline=1):
    """First fresh post-confirmation ask. Stop at the first breach or censor gaps."""
    quote = next((q for q in quotes if q[1] > signal), None)
    if not quote or quote[0] - signal > timedelta(seconds=deadline):
        return dict(state="NO_FRESH_BOOK")
    at, _, bid, ask = quote
    if bid <= floor or any(v <= floor for t, v in bids if signal < t <= at):
        return dict(state="INVALIDATED")
    trial = dict(entry=at.isoformat(), symbol="RESEARCH", ask=ask, stop=floor,
                 spread=ask-bid, bids=[])
    prev = at
    for t, value in bids[bisect_right([x[0] for x in bids], at):]:
        if t - prev > timedelta(seconds=2):
            break
        age = (t - at).total_seconds()
        if age <= 10:
            trial["bids"].append((t.isoformat(), value, None))
        prev = t
        if value <= floor or age >= 10:
            # A later mark verifies coverage only. Exclude its price.
            stamp, value, _ = trial["bids"][-1]
            age = (instant(stamp) - at).total_seconds()
            result = metrics(trial, dict(state="OBSERVED", age=age, bid=value, stop=floor,
                                         gross_r=(value-ask)/(ask-floor)))
            return {k: result[k] for k in ("state", "mfe_cents", "mae_cents", "peak_s", "trough_s")}
    return dict(state="CENSORED")


def summarize(totals, results):
    paired = defaultdict(dict)
    for row in results:
        if row["state"] == "OBSERVED":
            key = row["symbol"], row["con_id"], row["epoch"], row["request"], row["confirmation_at"]
            paired[key]["early" if row["group"] == "HELD_5S" else "close"] = row
    for counter in totals.values():
        if counter["scored"]:
            counter["mean_absolute_error_cents"] = counter["error_cents"] / counter["scored"]
            counter["flat_mean_absolute_error_cents"] = counter["flat_error_cents"] / counter["scored"]
    return dict(observed_opportunities=len(paired), matched_opportunities=sum(
        len(pair) == 2 for pair in paired.values()), states=Counter(x["state"] for x in results))


def evaluate(paths):
    totals, guarded = defaultdict(Counter), defaultdict(Counter)
    pairs = defaultdict(list)
    probes, streams = [], defaultdict(list)
    for _, _, raw in ordered_archives(paths):
        with ZipFile(BytesIO(raw)) as z:
            m = json.loads(z.read("metadata.json"))
            if m.get("execution_allowed") is not False or m.get("quote_events_dropped") != 0:
                raise ValueError("unverified recording")
            for r in map(json.loads, z.open("focus_bars.jsonl")):
                if r["kind"] == "CLOSE_10S":
                    probes.append(r)
            for r in DictReader(TextIOWrapper(z.open("quote_events.csv"))):
                if r["symbol"] in ("SPY", "QQQ"):
                    continue
                key = r["symbol"], int(r["con_id"]), int(r["connection_epoch"])
                bad = r["broker_error"] or r["feed_conflict"] not in ("", "False") or r["market_data_type"] != "1"
                if r["field"] == "paired_book" or bad:
                    pairs[key].append(r)
                if r["field"] in ("bid", "ask") or bad:
                    streams[key].append(r)
    comparisons = defaultdict(list)
    for p in study(probes):
        # The early comparison conditions on a recorded 10s receipt, never its outcome.
        decisions = []
        if p["held_5s"] and p["early_at"]:
            decisions.append(("HELD_5S", instant(p["early_at"])))
        if p["comparison"] in ("RED_HIGH_ONLY", "FULL_BREAK"):
            decisions.append((p["comparison"], instant(p["at"])))
        key = p["symbol"], p["con_id"], p["epoch"]
        for group, signal in decisions:
            for feed, rows in (("primary", streams[key]), ("paired", pairs[key])):
                window = [r for r in rows if 0 < (instant(r["received_utc"])-signal).total_seconds() <= 14]
                bids, quotes, boundary = next(segments(window, paired=feed == "paired", signal=signal))
                for deadline in (1, 2):
                    result = excursion(signal, bids, quotes, p["base_cents"], deadline=deadline)
                    if not window:
                        result = dict(state="NO_BOOK")
                    elif boundary and (result["state"] == "CENSORED" or (
                        result["state"] == "NO_FRESH_BOOK" and boundary <= signal + timedelta(seconds=deadline)
                    )):
                        result = dict(state="INTERRUPTED")
                    comparisons[feed, deadline].append(dict(
                        symbol=p["symbol"], con_id=p["con_id"], epoch=p["epoch"], request=p["request"],
                        at=signal.isoformat(), confirmation_at=p["at"], group=group, **result))
    rejected = 0
    for rows in streams.values():
        for bids, quotes, boundary in segments(rows):
            score(bids, totals, quotes, guarded)
            rejected += int(boundary is not None)
    results, atomic = comparisons["primary", 1], comparisons["paired", 2]
    coverage = {f"{name}_{limit}s": summarize({}, items)
                for (name, limit), items in comparisons.items()}
    return dict(execution_allowed=False, coverage=coverage, forecasts=totals, segment_breaks=rejected,
                summary=summarize(totals, results), probes=results, guarded=guarded,
                paired_summary=summarize(guarded, atomic), paired_probes=atomic)


if __name__ == "__main__":
    import sys
    print(json.dumps(evaluate(list(map(Path, sys.argv[1:]))), allow_nan=False))
