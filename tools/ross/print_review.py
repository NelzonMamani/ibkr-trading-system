"""Offline tick 48 quality. Never sum since-connect counters across files."""

from collections import Counter
from csv import DictReader
from io import TextIOWrapper
import json
import re
from src.strategies.ross_momentum.focus_bidask import instant
from src.strategies.ross_momentum.observation_pulse import decode_print


def promotion_review(z, meta):
    """Measure promotion to first callback separately from first age-qualified print."""
    ledger = meta.get("stream_audit")
    if not ledger:
        return []
    if (ledger.get("epoch") != meta.get("connection_epoch") or ledger.get("dropped") != 0
            or meta.get("quote_events_dropped") != 0 or meta.get("execution_allowed") is not False):
        return [dict(state="INCOMPLETE", execution_allowed=False)]
    pending, active, report = {}, {}, []
    for e in ledger["events"]:
        key = e["symbol"], e["con_id"]
        stream = e["stream_id"]
        when = instant(e["utc"])
        if e["action"] == "PROMOTE_RT":
            item = dict(symbol=key[0], con_id=key[1], previous_stream=stream, state="NO_NEW_REQUEST",
                        promotion_utc=e["utc"], execution_allowed=False, decoded=0, fresh=0,
                        future_before_first_fresh=0, stale_before_first_fresh=0)
            report.append(item)
            pending[key] = item
        if e["action"] == "REQUEST" and key in pending:
            item = pending.pop(key)
            if (e["rt_requested"] is not True or stream <= item["previous_stream"]
                    or when < instant(item["promotion_utc"]) or e["rank"] not in range(1, 6)):
                item["state"] = "UNVERIFIED_REQUEST"
                continue
            item.update(state="NO_PRINT", stream=stream)
            active[key, stream, e["requested_utc"]] = [item, when, None]
        elif e["action"] not in ("REQUEST", "CARRIED_IN"):
            for (identity, rid, _), record in active.items():
                if identity == key and rid == stream and record[2] is None:
                    record[2] = when
    if not active:
        return report
    with TextIOWrapper(z.open("quote_events.csv")) as source:
        for tick in DictReader(source):
            if tick["field"] not in ("bid", "ask", "rt_volume"):
                continue
            key = (tick["symbol"], int(tick["con_id"])), int(tick["stream_id"]), tick["requested_utc"]
            if (key not in active or int(tick["connection_epoch"]) != ledger["epoch"]
                    or tick["market_data_type"] != "1" or tick["broker_error"]
                    or tick["feed_conflict"] not in ("", "False")):
                continue
            item, start, end = active[key]
            at = instant(tick["received_utc"])
            if at < start or (end and at >= end):
                continue
            elapsed = (at - instant(item["promotion_utc"])).total_seconds()
            if tick["field"] != "rt_volume":
                try:
                    if 0 < float(tick["value"]) < 1e10:
                        item.setdefault("first_" + tick["field"] + "_s", elapsed)
                except ValueError:
                    pass
                continue
            item["decoded"] += 1
            item.setdefault("first_print_s", elapsed)
            age = at.timestamp() - json.loads(tick["value"])["market_ms"]/1000
            if not item["fresh"] and not 0 <= age <= 2:
                item["future_before_first_fresh" if age < 0 else "stale_before_first_fresh"] += 1
            if 0 <= age <= 2:
                item.setdefault("first_fresh_print_s", elapsed)
                item["fresh"] += 1
            item["state"] = "FRESH_PRINT" if item["fresh"] else "NO_FRESH_PRINT"
    return report


def audit(z, meta):
    if meta.get("execution_allowed") is not False:
        raise ValueError("requires read-only recording")
    counts = Counter()
    reasons = Counter()
    ahead = Counter()
    max_lead_us = 0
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
                    # Count the recorded no-price/no-size shape without
                    # synthesizing a price or admitting it as a transaction.
                    if (data["reason"] == "PRICE" and isinstance(data["sample"], str)
                            and data.get("length") == len(data["sample"])
                            and re.fullmatch(r";0(?:\.0+)?(?:[eE][+-]?\d{1,2})?;[1-9]\d{12};"
                                             r"\d+(?:\.\d+)?;\d+(?:\.\d+)?;(?:true|false)",
                                             data["sample"])):
                        counts["blank_price_zero_size"] += 1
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
                # Diagnostic only. Never shift a receipt or promote a future print.
                lead_us = round(-age * 1_000_000)
                max_lead_us = max(max_lead_us, lead_us)
                ahead["up_to_100ms" if lead_us <= 100000 else
                      "over_100_to_250ms" if lead_us <= 250000 else
                      "over_250_to_500ms" if lead_us <= 500000 else "over_500ms"] += 1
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
        future_market_clock=dict(buckets=dict(ahead), maximum_us=max_lead_us if ahead else None,
                                 timestamps_adjusted=False),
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


def volume_links(z, meta, *, observe=None):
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
    diagnostics = defaultdict(list)
    generation = Counter()
    last_state_change = {}
    last_valid_callback = {}
    state_change_gaps = defaultdict(list)
    valid_callback_gaps = defaultdict(list)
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
                if observe is not None:
                    observe(key, at, None, None)
                generation[key] += 1
                last_state_change.pop(key, None)
                last_valid_callback.pop(key, None)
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
                size = Decimal(data["size_raw"])
                fresh = data["fresh"]
            else:
                qty = Decimal(row["value"])
                size = None
                fresh = True
            if not qty.is_finite() or not 0 <= qty < 10**20:
                raise ValueError("invalid volume")
            prior = old.get(field)
            if not fresh:
                counters["stale_rt_volume"] += 1
                if observe is not None:
                    observe(key, at, None, None)
                generation[key] += 1
                last_state_change.pop(key, None)
                last_valid_callback.pop(key, None)
                states.pop(key, None)
                pending.pop(key, None)
                continue
            if prior is not None and qty < prior:
                if observe is not None:
                    observe(key, at, None, None)
                generation[key] += 1
                last_state_change.pop(key, None)
                last_valid_callback.pop(key, None)
                pending.pop(key, None)
                old.clear()
                prior = None
                counters["reset"] += 1
            if observe is not None:
                observe(key, at, field, qty)
            duplicate = prior == qty
            scope = key, generation[key]
            if field == "rt_volume":
                if key in last_valid_callback:
                    valid_callback_gaps[scope].append(
                        (at - last_valid_callback[key]).total_seconds()
                    )
                last_valid_callback[key] = at
            if duplicate:
                if field == "rt_volume":
                    counters["duplicate_rt_states"] += 1
                continue
            if field == "rt_volume" and prior is not None:
                counters[
                    "size_matches_delta" if qty - prior == size else "size_differs"
                ] += 1
            old[field] = qty
            diagnostics[scope].append((at, field, qty))
            if field == "rt_volume":
                if key in last_state_change:
                    state_change_gaps[scope].append(
                        (at - last_state_change[key]).total_seconds()
                    )
                last_state_change[key] = at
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
    streams = []
    for scope, records in diagnostics.items():
        (_, symbol, cid, _), _ = scope
        if any(field == "rt_volume" for _, field, _ in records):
            streams.append(
                dict(
                    symbol=symbol,
                    con_id=int(cid),
                    stream_id=int(scope[0][0]),
                    generation=scope[1],
                    **state_delay(
                        records,
                        state_change_gaps[scope],
                        valid_callback_gaps[scope],
                    ),
                )
            )
    return dict(
        counts=dict(counters),
        streams=streams,
        unit_verified=False,
        execution_allowed=False,
    )


def state_delay(records, state_gaps, callback_gaps=()):
    """Retrospective only. Reserve exact pairs first. Never normalize a near match."""
    from statistics import median

    prints = {qty: at for at, field, qty in records if field == "rt_volume"}
    native = [(at, qty) for at, field, qty in records if field == "raw_volume"]
    exact = []
    unmatched = []
    for at, qty in native:
        if qty in prints and abs((at - prints[qty]).total_seconds()) <= 30:
            exact.append((at - prints.pop(qty)).total_seconds())
        else:
            unmatched.append((at, qty))
    offsets = Counter()
    candidates = {}
    uses = Counter()
    for at, qty in unmatched:
        options = [
            x
            for x in (qty - 1, qty + 1)
            if x in prints and abs((at - prints[x]).total_seconds()) <= 30
        ]
        candidates[qty] = options
        uses.update(options)
    for qty, options in candidates.items():
        if len(options) == 1 and uses[options[0]] == 1:
            offsets[int(qty - options[0])] += 1
    return dict(
        native_states=len(native),
        exact_30s=len(exact),
        exact_2s=sum(abs(x) <= 2 for x in exact),
        native_minus_print_median_seconds=median(exact) if exact else None,
        native_plus_one=offsets[1],
        native_minus_one=offsets[-1],
        state_change_gaps_over_2s=sum(x > 2 for x in state_gaps),
        longest_state_change_gap_s=max(state_gaps, default=None),
        valid_callback_gaps_over_2s=sum(x > 2 for x in callback_gaps),
        longest_valid_callback_gap_s=max(callback_gaps, default=None),
    )
