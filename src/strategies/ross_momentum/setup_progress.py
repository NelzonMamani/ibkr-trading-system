"""Post-event P01 chart diagnostics only. No entry, exit or reset authority."""

from collections import Counter, defaultdict
from decimal import Decimal
import json

from .natural_review import _clock


def _sample(row, start):
    try:
        received = _clock(row["received_utc"])
        values = tuple(Decimal(str(v)) * 100 for v in row["ohlc"])
        volume = Decimal(str(row["volume"]))
        if not all(x.is_finite() for x in (*values, volume)):
            return None
        op, hi, lo, close = values
        if not (
            0 < lo <= min(op, close) <= max(op, close) <= hi < 10**12
            and 0 <= volume < 10**15
            and volume == int(volume)
            and received.timestamp() >= start + 5
        ):
            return None
        return values, volume, received
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def _trace(samples, edge, trigger, end):
    level, stop = trigger["trigger_cents"], trigger["stop_cents"]
    if type(level) is not int or type(stop) is not int or not 0 < stop < level:
        return dict(state="INVALID_LEVELS")
    result = dict(
        state="COMPLETE",
        observed_10s=0,
        traded_10s=0,
        first_stop_touch_s=None,
        first_back_below_s=None,
        first_reclaim_s=None,
        first_reclaim_available_utc=None,
        idle_10s=0,
        reclaim_reviews=[],
    )
    prior = None
    available = None
    for offset in range(0, 60, 10):
        pair = []
        for start in (edge + offset, edge + offset + 5):
            if start not in samples:
                result["state"] = "WINDOW_END" if start + 5 > end else "GAP"
                return result
            sample = samples[start]
            if not sample or sample[2].timestamp() > end:
                result["state"] = "UNVERIFIED_BAR"
                return result
            if available is not None and sample[2] < available:
                result["state"] = "UNVERIFIED_BAR"
                return result
            available = sample[2]
            pair.append(sample)
        result["observed_10s"] += 1
        trades = [bar for bar, volume, _ in pair if volume > 0]
        if not trades:
            # Match ClosedTradeStream's contiguous 10s suffix. A fully observed
            # idle slot proves coverage but cannot carry an earlier traded edge.
            result["idle_10s"] += 1
            prior = None
            continue
        result["traded_10s"] += 1
        close = trades[-1][-1]
        if result["first_stop_touch_s"] is None and min(t[2] for t in trades) <= stop:
            result["first_stop_touch_s"] = offset + 10
        if close <= level and result["first_back_below_s"] is None:
            result["first_back_below_s"] = offset + 10
        if prior is not None and prior <= level < close:
            result["reclaim_reviews"].append(dict(
                elapsed_s=offset + 10, available_utc=available.isoformat(),
                stop_touched_by_close=result["first_stop_touch_s"] is not None,
                execution_allowed=False,
            ))
            if result["first_reclaim_s"] is None:
                result["first_reclaim_s"] = offset + 10
                result["first_reclaim_available_utc"] = available.isoformat()
        prior = close
    if not result["traded_10s"]:
        result["state"] = "NO_TRADES"
    return result


def historical_comparison(archive, meta):
    """Compare delayed reconstruction with the same contract and candle close in the live chart log."""
    if meta.get("execution_allowed") is not False:
        raise ValueError("research archives only")
    if "engine2_triggers.jsonl" not in archive.namelist():
        return []
    grouped = defaultdict(list)
    for event in map(json.loads, archive.open("engine2_triggers.jsonl")):
        if event.get("source") != "E2_HISTORICAL_ONLY" or event.get("execution_allowed") is not False:
            continue
        key = event["symbol"], event["con_id"], _clock(event["bar_close_utc"])
        decision = _clock(event["decision_utc"])
        if decision < key[-1]:
            raise ValueError("reconstructed before bar closed")
        grouped[key, event["event_id"]].append((decision, event))
    if not grouped:
        return []
    charts = defaultdict(list)
    for r in map(json.loads, archive.open("focus_bars.jsonl")):
        if (r.get("connection_epoch") == meta["connection_epoch"] and r.get("execution_allowed") is False
                and r["kind"] in ("CHART_REVIEW", "REVIEW_BLOCKED", "STALE_REVIEW")
                and r.get("bar_close_utc")):
            charts[r["symbol"], r["con_id"], _clock(r["bar_close_utc"])].append(r)
    results = []
    for (key, identity), versions in grouped.items():
        symbol, cid, close = key
        decision, event = min(versions, key=lambda v: v[0])
        reviews = charts[key]
        if len({(t["family"], t["trigger_cents"], t["stop_cents"]) for _, t in versions}) > 1:
            status = "REVISED_LEVELS"
        elif len(reviews) > 1:
            status = "AMBIGUOUS_REVIEW"
        elif not reviews:
            status = "NO_SAME_CLOSE_REVIEW"
        else:
            chart = reviews[0]
            status = chart["kind"]
            if status == "REVIEW_BLOCKED" and chart.get("detail") == "missing current 1m":
                status = "MISSING_CURRENT_1M"
            elif status == "CHART_REVIEW":
                if not close <= _clock(chart["decision_utc"]) <= decision:
                    status = "UNALIGNED_REVIEW"
                elif chart.get("risk_off"):
                    status = "RISK_OFF"
                elif any(t["event_id"] == identity and _clock(t["bar_close_utc"]) == close
                         for t in chart["triggers"]):
                    status = "ALSO_SEEN_ON_CHART"
                else:
                    status = "REVIEWED_WITHOUT_EVENT"
        results.append(dict(symbol=symbol, con_id=cid, family=event["family"], event_id=identity,
                            close_utc=close.isoformat(), historical_delay_s=(decision-close).total_seconds(),
                            state=status, execution_allowed=False))
    return results


def review(z):
    """Track the next minute on chart time. Values in seconds denote bin ends, never fill times."""
    meta = json.loads(z.read("metadata.json"))
    if meta.get("execution_allowed") is not False:
        raise ValueError("requires research archive")
    epoch = meta["connection_epoch"]
    begin, end = (_clock(meta[k]).timestamp() for k in ("capture_start_utc", "capture_end_utc"))
    streams = defaultdict(dict)
    events = {}
    reviews = Counter()
    for line in z.open("focus_bars.jsonl"):
        r = json.loads(line)
        if (
            r["kind"] not in ("TRADES_5S", "CHART_REVIEW", "REVIEW_BLOCKED", "STALE_REVIEW")
            or r.get("execution_allowed") is not False
            or r.get("connection_epoch") != epoch
        ):
            continue
        scope = r["symbol"], r["con_id"], r["request_id"]
        if r["kind"] == "TRADES_5S":
            raw = r["start"]
            if type(raw) not in (str, int) or not str(raw).isascii() or not str(raw).isdigit():
                continue
            start = int(raw)
            if start % 5:
                continue
            samples = streams[scope]
            sample = _sample(r, start)
            if start not in samples:
                samples[start] = sample
            elif samples[start] and (not sample or samples[start][:2] != sample[:2]):
                samples[start] = None
            continue
        if r["kind"] != "CHART_REVIEW":
            reason = "MISSING_CURRENT_1M" if (r["kind"] == "REVIEW_BLOCKED" and
                     r.get("detail") == "missing current 1m") else r["kind"]
            reviews[reason] += 1
            continue
        reviews["REVIEWED"] += 1
        if r["risk_off"]:
            continue
        for trigger in r["triggers"]:
            if trigger["bar_close_utc"] != r["bar_close_utc"]:
                continue
            edge = _clock(r["bar_close_utc"]).timestamp()
            decision = _clock(r["decision_utc"]).timestamp()
            if edge % 10 or not begin <= decision <= end or decision < edge:
                raise ValueError("invalid setup chronology")
            key = trigger["event_id"]
            if key in events:
                raise ValueError("duplicate setup event")
            events[key] = (scope, int(edge), trigger)
    rows = [
        dict(event_id=k, symbol=scope[0], family=t["family"], **_trace(streams[scope], edge, t, end))
        for k, (scope, edge, t) in events.items()
    ]
    return dict(execution_allowed=False, chart_reviews=dict(reviews), counts=dict(Counter(r["state"] for r in rows)), events=rows)
