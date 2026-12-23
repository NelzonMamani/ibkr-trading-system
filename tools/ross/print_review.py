"""Offline tick 48 quality. Never sum since-connect counters across files."""

from collections import Counter
from csv import DictReader
from io import TextIOWrapper
import json
from src.strategies.ross_momentum.focus_bidask import instant
from src.strategies.ross_momentum.observation_pulse import decode_print


def audit(z, meta):
    if meta.get("execution_allowed") is not False:
        raise ValueError("requires read-only recording")
    counts = Counter()
    reasons = Counter()
    rows = 0
    pulse = meta["pulse"]
    legacy = meta.get("collector_build") == "7.4-pulse"
    with TextIOWrapper(z.open("quote_events.csv"), encoding="utf-8") as f:
        for row in DictReader(f):
            rows += 1
            if row["field"] not in ("rt_volume", "rt_rejected"):
                continue
            if int(row["connection_epoch"]) != meta["connection_epoch"]:
                raise ValueError("unbound print")
            at = instant(row["received_utc"])
            data = json.loads(row["value"])
            if row["field"] == "rt_rejected":
                reasons[data["reason"]] += 1
                if data.get("sample") is not None:
                    counts["samples"] += 1
                    if decode_print(data["sample"], at)[0]:
                        counts["recovered_in_replay"] += 1
                continue
            counts["decoded"] += 1
            if (
                row["market_data_type"] != "1"
                or row["broker_error"]
                or row["feed_conflict"] not in ("", "False")
            ):
                counts["feed_blocked"] += 1
                continue
            age = at.timestamp() - data["market_ms"] / 1000
            if age < 0:
                counts["future"] += 1
            elif age > 2:
                counts["stale"] += 1
            else:
                counts["fresh"] += 1
    rejected = sum(reasons.values())
    reported = pulse["counts"]
    complete = (
        rows == meta["quote_events"]
        and meta["quote_events_dropped"] == 0
        and pulse["complete_tape"] is True
    )
    if not legacy:
        complete &= reported.get("atomic_prints", 0) == counts["decoded"] - counts[
            "feed_blocked"
        ] and {
            k[9:]: v for k, v in reported.items() if k.startswith("rejected_")
        } == dict(reasons)
    n = counts["decoded"] + rejected
    return dict(
        counts=dict(counts),
        reasons=dict(reasons),
        complete=complete,
        cumulative_rejected=pulse["invalid_prints_since_connect"],
        decode_rate=counts["decoded"] / n if complete and n and not legacy else None,
        status="INCOMPLETE"
        if not complete
        else "LEGACY_COUNTER_ONLY"
        if legacy
        else "MEASURED"
        if n
        else "NO_CALLBACKS",
        execution_allowed=False,
    )


def volume_links(z, meta):
    """Offline evidence only. Match cumulative states once, without rescaling."""
    from decimal import Decimal
    from collections import defaultdict
    from src.strategies.ross_momentum.observation_pulse import validated_print

    if (
        meta.get("execution_allowed") is not False
        or meta.get("quote_events_dropped") != 0
    ):
        raise ValueError("incomplete or unsafe tape")
    counters = Counter()
    states = defaultdict(dict)
    pending = defaultdict(dict)
    previous = None
    n = 0
    with TextIOWrapper(z.open("quote_events.csv"), encoding="utf-8") as f:
        for n, row in enumerate(DictReader(f), 1):
            at = instant(row["received_utc"])
            if (
                int(row["sequence"]) != n
                or int(row["connection_epoch"]) != meta["connection_epoch"]
                or (previous and at < previous)
            ):
                raise ValueError("tape chronology")
            previous = at
            key = row["stream_id"], row["symbol"], row["con_id"], row["requested_utc"]
            field = row["field"]
            if (
                row["market_data_type"] != "1"
                or row["broker_error"]
                or row["feed_conflict"] not in ("", "False")
                or field == "rt_rejected"
            ):
                states.pop(key, None)
                pending.pop(key, None)
                continue
            if field not in ("raw_volume", "rt_volume"):
                continue
            if instant(key[-1]) > at or int(key[0]) <= 0 or int(key[2]) <= 0:
                raise ValueError("invalid stream")
            old = states[key]
            if field == "rt_volume":
                data = validated_print(row["value"], at)
                qty = Decimal(data["volume_raw"])
                if field in old:
                    counters[
                        "size_matches_delta"
                        if qty - old[field] == Decimal(data["size_raw"])
                        else "size_differs"
                    ] += 1
                fresh = data["fresh"]
            else:
                qty = Decimal(row["value"])
                fresh = True
            if not qty.is_finite() or not 0 <= qty < 10**20:
                raise ValueError("invalid volume")
            if field in old and qty < old[field]:
                pending.pop(key, None)
                old.clear()
                counters["reset"] += 1
            if old.get(field) == qty:
                continue
            old[field] = qty
            if not fresh:
                pending.pop(key, None)
                continue
            cache = pending[key]
            for x in list(cache):
                if (at - cache[x][1]).total_seconds() > 2:
                    del cache[x]
            if qty in cache and cache[qty][0] != field:
                _, prior = cache.pop(qty)
                counters["matched_states"] += 1
                if (at - prior).total_seconds() <= 0.5:
                    counters["within_500ms"] += 1
            else:
                cache[qty] = field, at
    if n != meta["quote_events"]:
        raise ValueError("tape length")
    return dict(counts=dict(counters), unit_verified=False, execution_allowed=False)
