"""Compare tick 8 changes to complete bar windows. A ratio is not a unit certificate."""

from collections import Counter, defaultdict
from csv import DictReader
from io import TextIOWrapper
from bisect import bisect_left
from .focus_bidask import instant
from .observer_volume import whole_live_shares


def samples(z, meta):
    if (
        meta.get("execution_allowed") is not False
        or meta.get("quote_events_dropped") != 0
    ):
        return None
    if "quote_events.csv" not in z.namelist():
        return None
    windows = defaultdict(list)
    identities = {}
    generation = Counter()
    last = {}
    edge = instant(meta["capture_start_utc"])
    end = instant(meta["capture_end_utc"])
    seq = 0
    with TextIOWrapper(z.open("quote_events.csv")) as stream:
        for row in DictReader(stream):
            seq += 1
            now = instant(row["received_utc"])
            sid = int(row["stream_id"])
            identity = row["symbol"], int(row["con_id"]), row["requested_utc"]
            if (
                int(row["sequence"]) != seq
                or int(row["connection_epoch"]) != meta["connection_epoch"]
                or now < edge
                or (now - end).total_seconds() >= 0.001
                or sid <= 0
                or identity[1] <= 0
                or identities.setdefault(sid, identity) != identity
            ):
                return None
            edge = now
            if (
                row["market_data_type"] != "1"
                or row["broker_error"]
                or row["feed_conflict"] not in ("", "False")
            ):
                generation[sid] += 1
                continue
            if row["field"] != "raw_volume":
                continue
            qty = whole_live_shares(row["value"])
            if qty is None or instant(identity[2]) > now:
                generation[sid] += 1
                continue
            if sid in last and last[sid] > qty:
                generation[sid] += 1
            last[sid] = qty
            windows[identity[:2]].append((now.timestamp(), sid, generation[sid], qty))
    return windows if seq == meta.get("quote_events") else None


def compare(events, activity):
    rows = []
    counts = Counter()
    if events is None:
        return dict(
            status="INCOMPLETE_TAPE", execution_allowed=False, rows=[], counts={}
        )
    by_minute = defaultdict(set)
    for r in activity:
        if r["end"] % 60 == 0:
            by_minute[r["symbol"], r["con_id"], r["end"]].add(
                r["previous"] + r["current"]
            )
    for (sym, cid, end), values in by_minute.items():
        tape = events.get((sym, cid), [])
        # Last pre-boundary samples only. Never backfill from a later callback.
        i, j = (bisect_left(tape, (t,)) - 1 for t in (end - 60, end))
        if len(values) != 1:
            counts["CONFLICTING_BARS"] += 1
            continue
        if i < 0 or j <= i or end - 60 - tape[i][0] > 2 or end - tape[j][0] > 2:
            counts["NO_FRESH_ENDPOINTS"] += 1
            continue
        a, b = tape[i], tape[j]
        if any(
            e[1:3] != a[1:3]
            or (k and e[0] == tape[k - 1][0] and e[3] != tape[k - 1][3])
            for k, e in enumerate(tape[i : j + 1], i)
        ):
            counts["DISCONTINUITY"] += 1
            continue
        change = b[3] - a[3]
        bars = next(iter(values))
        state = (
            "NO_CHANGE"
            if bars == change == 0
            else "EXACT"
            if bars == change
            else "BARS_100X"
            if bars == 100 * change
            else "NATIVE_100X"
            if change == 100 * bars
            else "DIFFERENT"
        )
        counts[state] += 1
        rows.append(
            dict(
                symbol=sym,
                con_id=cid,
                end=end,
                native_delta=change,
                stream_generation=f"{a[1]}:{a[2]}",
                offline_boundary_test=boundary_test(tape, i, j, end, bars),
                bar_total=bars,
                state=state,
                start_age_s=round(end - 60 - a[0], 6),
                end_age_s=round(end - b[0], 6),
            )
        )
    return dict(
        status="DIAGNOSTIC_ONLY",
        counts=dict(counts),
        rows=rows,
        five_minute=sustained(rows),
        execution_allowed=False,
    )


def breakdown(segments):
    """Diagnostics grouped by contract and phase. No pooled scale factors."""
    from statistics import median

    bins = defaultdict(list)
    for s in segments:
        for r in s.get("native_volume_delta", {}).get("rows", ()):
            bins[s["day"], s["phase"], r["symbol"], r["con_id"]].append(r)
    out = []
    for (day, phase, symbol, cid), rows in sorted(bins.items()):

        def stats(limit, rows=rows):
            matched = [
                x
                for x in rows
                if max(x["start_age_s"], x["end_age_s"]) <= limit and x["bar_total"] > 0
            ]
            ratios = [x["native_delta"] / x["bar_total"] for x in matched]
            return dict(
                n=len(matched),
                median_ratio=median(ratios) if ratios else None,
                higher=sum(k > 1 for k in ratios),
                lower=sum(k < 1 for k in ratios),
            )

        out.append(
            dict(
                day=day,
                phase=phase,
                symbol=symbol,
                con_id=cid,
                within_2s=stats(2),
                within_250ms=stats(0.25),
                unit_verified=False,
            )
        )
    return out


def boundary_test(tape, i, j, end, bars):
    """Offline only. Allow one adjacent callback either side of each clock edge."""
    if i + 1 >= j or j + 1 >= len(tape):
        return "UNBOUNDED"
    left, right = tape[i + 1], tape[j + 1]
    if left[0] > end - 58 or right[0] > end + 2:
        return "UNBOUNDED"
    if right[1:3] != tape[i][1:3] or right[3] < tape[j][3]:
        return "UNBOUNDED"
    if j + 2 < len(tape) and tape[j + 2][0] == right[0]:
        return "UNBOUNDED"
    low = tape[j][3] - left[3]
    high = right[3] - tape[i][3]
    if low > bars:
        return "NATIVE_HIGH"
    if high < bars:
        return "NATIVE_LOW"
    return "WITHIN_RANGE"


def sustained(rows, minutes=5):
    """Use only nonoverlapping clock blocks from a single archive. No scale inference."""
    if type(minutes) is not int or minutes < 2:
        raise ValueError("invalid horizon")
    groups = defaultdict(list)
    for row in rows:
        groups[row["symbol"], row["con_id"], (row["end"] - 1) // (60 * minutes)].append(
            row
        )
    result = []
    for (symbol, cid, block), group in sorted(groups.items()):
        if len(group) != minutes or len({r["stream_generation"] for r in group}) != 1:
            continue
        if sorted(r["end"] for r in group) != [
            (block * minutes + i + 1) * 60 for i in range(minutes)
        ]:
            continue
        bars = sum(r["bar_total"] for r in group)
        if bars:
            result.append(
                dict(
                    symbol=symbol,
                    con_id=cid,
                    end=(block + 1) * minutes * 60,
                    ratio=sum(r["native_delta"] for r in group) / bars,
                )
            )
    return result


def triangulate(segments, reconciliation):
    """Retrospective cross-check. Shared IBKR sources cannot certify units."""
    from decimal import Decimal

    def key(r):
        return (r["day"], r["phase"], r["symbol"], r["con_id"], r["start"])

    index = {key(r): r for r in reconciliation["comparisons"]}
    conflicts = {key(r) for r in reconciliation["conflicts"]}
    native = defaultdict(set)
    for s in segments:
        for r in s.get("native_volume_delta", {}).get("rows", ()):
            k = (s["day"], s["phase"], r["symbol"], r["con_id"], r["end"] - 60)
            native[k].add((r["native_delta"], r["bar_total"]))
    counts = Counter()
    for k, pairs in native.items():
        row = index.get(k)
        if k in conflicts or len(pairs) != 1:
            counts["conflict"] += 1
            continue
        delta, bars = next(iter(pairs))
        if row is None:
            counts["no_history"] += 1
        elif row["streamed"] != bars:
            counts["conflict"] += 1
        else:
            historical = Decimal(row["historical"])
            if historical == bars == delta:
                counts["all_equal"] += 1
            elif historical == bars:
                counts["bars_only"] += 1
            elif historical == delta:
                counts["native_only"] += 1
            else:
                counts["neither"] += 1
    return dict(counts=dict(counts), execution_allowed=False, unit_verified=False)
