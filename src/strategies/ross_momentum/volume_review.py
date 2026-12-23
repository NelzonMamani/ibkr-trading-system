"""P01 offline volume reconciliation. Historical bars cannot certify native shares."""

from collections import defaultdict, Counter
from datetime import date, datetime, time, timezone
from decimal import Decimal, localcontext
import json
import re
from zoneinfo import ZoneInfo

from .observation_replay import stamp
from .observation_selection import _daily_volumes
from .observer_volume import calibration_history_valid

NY = ZoneInfo("America/New_York")


def _basis(row, day):
    # This is the most recent twenty observed completed dates, not a claim
    # that an exchange calendar or a corporate action was independently checked.
    keys = [i["date"] for i in row["items"]]
    if len(set(keys)) != len(keys) or any(not re.fullmatch(r"[0-9]{8}", k) for k in keys):
        return None
    prior = max((k for k in keys if k < day.strftime("%Y%m%d")), default="")
    values = _daily_volumes(row, prior, 20, research=True)
    return tuple(values) if values else None


def _minute(row, day, phase, close):
    if (row["what"], row["bar_size"], row["format_date"], row["use_rth"]) != ("TRADES", "1 min", 2, 0):
        return None
    start, end = stamp(row["requested_utc"]), stamp(row["ended_utc"])
    # Use the observed session only and never carry an RTH total into AH.
    opened = datetime.combine(day, {"PRE": time(4), "RTH": time(9, 30), "AH": close}[phase], NY)
    until = datetime.combine(
        day, {"PRE": time(9, 30), "RTH": close, "AH": time(close.hour + 4)}[phase], NY
    )
    if not opened <= start < until or end < start:
        return None
    first = int(opened.timestamp())
    cutoff = int(start.timestamp()) // 60 * 60
    values = {}
    for bar in row["items"]:
        if not start <= stamp(bar["received_utc"]) <= end:
            return None
        key = int(bar["date"])
        if first <= key < cutoff:
            raw = str(bar["volume"])
            if key % 60 or key in values or not re.fullmatch(r"[0-9]{1,18}(?:[.][0-9]{1,12})?", raw):
                return None
            values[key] = Decimal(raw)
    count = (cutoff - first) // 60
    if not count or count != len(values):
        return None
    return cutoff, count, sum(values.values())


def review(archive):
    """Return causal phase totals and exact decimal comparisons, never execution evidence."""
    meta = json.loads(archive.read("metadata.json"))
    phase = meta["phase"]
    out = dict(
        phase=phase,
        points=[],
        minute_witnesses=[],
        minute_receipt_times=[],
        reasons={},
        execution_allowed=False,
        native_tick8_verified=False,
        same_clock_verified=False,
        recorded_calibrations=len(meta.get("calibrations") or {}),
    )
    if phase not in ("PRE", "RTH", "AH") or meta.get("execution_allowed") is not False:
        out["reasons"] = {"UNSUPPORTED_WINDOW": 1}
        return out
    out["verified_contracts"] = calibrated_contracts(meta)
    out["native_tick8_verified"] = bool(out["verified_contracts"])
    day = date.fromisoformat(meta["ny_date"])
    epoch = meta["connection_epoch"]
    if type(epoch) is not int or epoch <= 0 or day.weekday() >= 5:
        raise ValueError("Invalid volume scope")
    connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000
    )
    begin, finish = stamp(meta["capture_start_utc"]), stamp(meta["capture_end_utc"])
    if not connected <= begin <= finish:
        raise ValueError("Invalid capture clocks")
    # The recorder's AH label before 16:00 can only identify an early close
    # when the window starts in the 13:00-16:00 range. Later ambiguous AH
    # clocks require a supplied closing time, so use nominal clock labels.
    close = time(13) if phase == "AH" and begin.astimezone(NY).hour < 16 else time(16)
    out["clock_basis"] = "NOMINAL_NY_" + close.strftime("%H%M")
    counts = Counter()
    rows = defaultdict(list)
    for r in json.loads(archive.read("history.json")):
        if r.get("kind") not in ("minute", "daily") or r.get("state") != "COMPLETE":
            continue
        try:
            start, end = stamp(r["requested_utc"]), stamp(r["ended_utc"])
            if (
                not connected <= start <= end <= finish
                or start.astimezone(NY).date() != day
                or end.astimezone(NY).date() != day
                or r.get("connection_epoch", epoch) != epoch
                or type(r["con_id"]) is not int
                or r["con_id"] <= 0
                or not r["symbol"]
            ):
                counts["SCOPE_OR_CLOCK"] += 1
                continue
            rows[r["symbol"], r["con_id"]].append((end, r))
        except (KeyError, ValueError, TypeError):
            counts["INVALID_RECEIPT"] += 1
    with localcontext() as ctx:
        ctx.prec = 45
        for (symbol, cid), history in sorted(rows.items()):
            bases = {}
            snapshots = defaultdict(dict)
            for end, r in sorted(history, key=lambda p: p[0]):
                try:
                    if r["kind"] == "daily":
                        basis = _basis(r, day) if calibration_history_valid(r, epoch) else None
                        if basis:
                            bases.setdefault(basis, end)
                        else:
                            counts["INCOMPLETE_ADV20"] += 1
                    else:
                        observation = _minute(r, day, phase, close)
                        if observation:
                            cutoff, n, total = observation
                            for bar in r["items"]:
                                t = int(bar["date"])
                                if max(cutoff - n * 60, int(begin.timestamp()) - 60) <= t < cutoff:
                                    out["minute_witnesses"].append((symbol, cid, t, str(bar["volume"])))
                                    # Parallel array preserves the four-field witness format for old readers.
                                    out["minute_receipt_times"].append(
                                        (bar["received_utc"], end.isoformat())
                                    )
                            snapshots[cutoff].setdefault((n, total), end)
                        else:
                            counts["NO_COMPLETE_PHASE_PREFIX"] += 1
                except (KeyError, ValueError, ArithmeticError, TypeError, OverflowError):
                    counts["INVALID_BAR"] += 1
            for cutoff, values in sorted(snapshots.items()):
                if len(values) != 1:
                    counts["CONFLICTING_MINUTES"] += 1
                    continue
                (n, total), at = next(iter(values.items()))
                point = dict(
                    symbol=symbol,
                    con_id=cid,
                    closed_minutes=n,
                    phase_volume=str(total),
                    through_utc=datetime.fromtimestamp(cutoff, timezone.utc).isoformat(),
                    phase_available_utc=at.isoformat(),
                    available_utc=at.isoformat(),
                    rvol=None,
                )
                if len(bases) == 1:
                    basis, available = next(iter(bases.items()))
                    denominator = sum(v for _, v in basis)
                    point.update(
                        adv20=str(denominator / 20),
                        prior_dates=[k for k, v in basis],
                        available_utc=max(at, available).isoformat(),
                    )
                    if phase in ("PRE", "AH"):
                        # Descriptive only. Full-day history cannot establish
                        # the usual volume at this minute of the extended session.
                        point["phase_over_full_day_adv20"] = str(total * 20 / denominator)
                    if phase == "RTH":
                        point.update(
                            rvol=str(total * 20 / denominator),
                            at_least_5x=total * 20 >= 5 * denominator,
                            basis="CLOSED_RTH_OVER_OBSERVED_FULL_DAY_ADV20",
                        )
                else:
                    counts["CONFLICTING_ADV20" if bases else "NO_ADV20"] += 1
                out["points"].append(point)
    out["reasons"] = dict(counts)
    return out


def calibrated_contracts(meta):
    """Run the same historical witness checks as the three-engine replay."""
    from .observation_windows import _volume_bound

    contracts = []
    for cid, cal in (meta.get("calibrations") or {}).items():
        try:
            tick = dict(
                con_id=int(cid),
                symbol=cal["symbol"],
                primary_exchange=cal["primary_exchange"],
                frozen_utc=meta["capture_end_utc"],
            )
            if _volume_bound(
                meta, {"calibration_id": cal["id"]}, tick, stamp(meta["capture_start_utc"])
            ):
                contracts.append(
                    dict(
                        con_id=int(cid),
                        symbol=cal["symbol"],
                        available_utc=cal["available_utc"],
                        calibration_id=cal["id"],
                    )
                )
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    return contracts


def compare_phase_history(segments):
    """Research-only volume ratio at identical elapsed minutes on 20 recorded prior dates.
    No filling missing days and no assumption of corporate-action comparability.
    """
    def phase_interval(segment, point):
        try:
            closed = point["closed_minutes"]
            if type(closed) is not int or closed <= 0:
                return None
            phase = segment["phase"]
            basis = segment.get("volume", {}).get("clock_basis")
            if phase == "PRE" and basis == "NOMINAL_NY_1600":
                start, duration = 4 * 60, 330
            elif phase == "RTH" and basis == "NOMINAL_NY_1600":
                start, duration = 9 * 60 + 30, 390
            elif phase == "AH" and basis in {"NOMINAL_NY_1300", "NOMINAL_NY_1600"}:
                start, duration = int(basis[-4:-2]) * 60, 240
            else:
                return None
            if closed > duration:
                return None
            if "through_utc" in point:
                end = stamp(point["through_utc"]).astimezone(NY)
                if (end.date().isoformat() != segment["day"] or end.second or end.microsecond
                        or end.hour * 60 + end.minute != start + closed):
                    return None
            return start, closed
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        return None

    def natural_read_only(segment):
        return (
            segment.get("evidence_class") == "NATURAL_READ_ONLY"
            and segment.get("mode") == "READ_ONLY"
        )

    history = defaultdict(lambda: defaultdict(set))
    calendars = defaultdict(set)
    counts = Counter()
    for segment in segments:
        for point in segment.get("volume", {}).get("points", []):
            # A repeated comparison must never retain authority from an earlier,
            # now-invalid evidence set.
            point["matched_phase_ratio"] = None
            point.pop("validated_phase_interval", None)
    # Index first so input ordering cannot change the prior-date denominator.
    # Never look across evidence classes, clock bases, phase boundaries or a
    # later NY date. Match both the NY start minute and elapsed length.
    # Comparing only the end minute can mix 15 minutes with 195 after an early close.
    for segment in segments:
        if not natural_read_only(segment):
            continue
        for point in segment.get("volume", {}).get("points", []):
            interval = phase_interval(segment, point)
            if interval is None:
                continue
            key = (point["symbol"], point["con_id"], segment["phase"], interval)
            if point.get("prior_dates"):
                calendars[key, segment["day"]].add(tuple(sorted(point["prior_dates"])))
            history[key][segment["day"].replace("-", "")].add(Decimal(point["phase_volume"]))
    for segment in segments:
        phase = segment["phase"]
        day = segment["day"].replace("-", "")
        for point in segment.get("volume", {}).get("points", []):
            interval = phase_interval(segment, point)
            if not natural_read_only(segment) or interval is None:
                point["missing_phase_dates"] = list(point.get("prior_dates", []))
                point["conflicting_phase_dates"] = []
                point["prior_minutes_available"] = 0
                counts["UNVERIFIED_EVIDENCE_OR_CLOCK"] += 1
                continue
            key = (point["symbol"], point["con_id"], phase, interval)
            point["validated_phase_interval"] = list(interval)
            by_day = history[key]
            prior = point.get("prior_dates", [])
            prior_keys = sorted({d for d in prior if d < day})
            point["missing_phase_dates"] = [d for d in prior_keys if not by_day.get(d)]
            point["conflicting_phase_dates"] = [d for d in prior_keys if len(by_day.get(d, ())) > 1]
            point["prior_minutes_available"] = sum(
                len(by_day.get(d, ())) == 1 for d in set(prior) if d < day
            )
            if len(by_day[day]) != 1:
                counts["CONFLICTING_CURRENT_TOTAL"] += 1
            elif len(calendars[key, segment["day"]]) > 1:
                counts["CONFLICTING_PRIOR_CALENDARS"] += 1
            elif len(prior) != 20 or len(set(prior)) != 20 or any(d >= day for d in prior):
                counts["NO_PRIOR_CALENDAR"] += 1
            elif any(not v.is_finite() or v < 0 for d in [day, *prior] for v in by_day.get(d, ())):
                counts["INVALID_PHASE_VOLUME"] += 1
            elif any(len(by_day.get(d, ())) != 1 for d in prior):
                counts["MISSING_OR_CONFLICTING_MINUTES"] += 1
            else:
                with localcontext() as ctx:
                    ctx.prec = 45
                    total = sum(next(iter(by_day[d])) for d in prior)
                    if total:
                        point["matched_phase_ratio"] = str(Decimal(point["phase_volume"]) * 20 / total)
                        counts["RESEARCH_ONLY"] += 1
                    else:
                        counts["ZERO_DENOMINATOR"] += 1

    return dict(counts)


def _history_trace(receipts, streamed, incomplete):
    """Report receipt order without selecting a winning revision or influencing decision clocks."""
    timeline = defaultdict(set)
    for received, available, value in sorted(receipts):
        timeline[received].add((available, value))
    events = []
    changes = 0
    previous = None
    ambiguous = False
    for received, entries in timeline.items():
        values = {val for _, val in entries}
        ambiguous |= len(values) > 1
        if previous is not None and previous != values:
            changes += 1
        previous = values
        events.append(
            dict(
                received_utc=received.isoformat(),
                reports=[
                    dict(
                        available_utc=t.isoformat(),
                        volume=str(v),
                        matches_stream=v in streamed if len(streamed) == 1 else None,
                    )
                    for t, v in sorted(entries)
                ],
            )
        )
    state = (
        "MISSING_RECEIPTS" if incomplete or not events else "AMBIGUOUS_ORDER" if ambiguous else "ORDERED"
    )
    return dict(
        state=state,
        events=events,
        changes=changes if state == "ORDERED" else None,
        execution_allowed=False,
    )


def revision_at(conflict, at):
    """Retrospective audit of the history source only. Never backdate a revision."""
    trace = conflict["history_trace"]
    if trace["state"] == "MISSING_RECEIPTS" or len(conflict["streamed"]) != 1:
        return dict(state="UNVERIFIED")
    known = [
        (stamp(e["received_utc"]), stamp(r["available_utc"]), Decimal(r["volume"]))
        for e in trace["events"]
        for r in e["reports"]
        if stamp(r["available_utc"]) <= at
    ]
    if not known:
        return dict(state="NOT_AVAILABLE")
    latest = max(t for t, _, _ in known)
    values = {v for t, _, v in known if t == latest}
    if len(values) != 1:
        return dict(state="AMBIGUOUS")
    value = values.pop()
    released = min(a for t, a, v in known if t == latest)
    return dict(
        state="MATCH" if value == conflict["streamed"][0] else "MISMATCH",
        historical=str(value),
        available_utc=released.isoformat(),
        delay_after_close_s=round(released.timestamp() - conflict["start"] - 60, 6),
    )


def revision_timeline(conflict):
    clocks = sorted(
        {stamp(r["available_utc"]) for e in conflict["history_trace"]["events"] for r in e["reports"]}
    )
    changes = []
    for clock in clocks:
        record = revision_at(conflict, clock)
        if not changes or (record["state"], record.get("historical")) != (
            changes[-1]["state"],
            changes[-1].get("historical"),
        ):
            changes.append(dict(record, as_of=clock.isoformat()))
    return changes


def reconcile_minutes(segments):
    """Join twelve closed 5s bars with 1m history, even across ZIPs. Retrospective only."""
    streams = defaultdict(lambda: defaultdict(set))
    history = defaultdict(set)
    receipts = defaultdict(set)
    missing_clocks = set()
    for s in segments:
        scope = (s["day"], s["phase"])
        for a in s.get("activity", []):
            if a["end"] % 60:
                continue
            key = scope + (a["symbol"], a["con_id"], a["end"] - 60)
            streams[key][s["connection_epoch"], a["request_id"]].add(a["previous"] + a["current"])
        source = s.get("volume", {})
        witnesses = source.get("minute_witnesses", [])
        times = source.get("minute_receipt_times")
        if times is not None and len(times) != len(witnesses):
            raise ValueError("minute receipt count mismatch")
        for i, (symbol, cid, start, volume) in enumerate(witnesses):
            key = scope + (symbol, cid, start)
            value = Decimal(volume)
            history[key].add(value)
            if times is None:
                missing_clocks.add(key)
                continue
            received, available = map(stamp, times[i])
            if received.timestamp() < start + 60 or available < received:
                raise ValueError("invalid minute receipt chronology")
            receipts[key].add((received, available, value))
    counts = Counter()
    rows = []
    conflicts = []
    for key, by_stream in sorted(streams.items()):
        values = set().union(*by_stream.values())
        historical = history.get(key, set())
        if len(values) != 1 or len(historical) > 1:
            counts["conflict"] += 1
            conflicts.append(
                dict(
                    day=key[0],
                    phase=key[1],
                    symbol=key[2],
                    con_id=key[3],
                    start=key[4],
                    streamed=sorted(values),
                    historical=[str(v) for v in sorted(historical)],
                    history_trace=_history_trace(receipts[key], values, key in missing_clocks),
                )
            )
            conflicts[-1]["revision_timeline"] = revision_timeline(conflicts[-1])
            continue
        if not historical:
            counts["no_history"] += 1
            continue
        v = next(iter(values))
        h = next(iter(historical))
        state = "both_zero" if v == h == 0 else "equal_positive" if v == h else "different"
        counts[state] += 1
        with localcontext() as ctx:
            ctx.prec = 45
            rows.append(
                dict(
                    day=key[0],
                    phase=key[1],
                    symbol=key[2],
                    con_id=key[3],
                    start=key[4],
                    streamed=v,
                    historical=str(h),
                    difference=str(v - h),
                    state=state,
                )
            )
    # Report later corrections separately. Never promote them to verified native units.
    corrected = 0
    for conflict in conflicts:
        events = conflict["revision_timeline"]
        if (len(events) >= 2 and events[0]["state"] == "MISMATCH"
                and events[-1]["state"] == "MATCH" and conflict["streamed"][0] > 0
                and all(e["state"] in ("MATCH", "MISMATCH") for e in events)):
            corrected += 1
    return dict(execution_allowed=False, counts=dict(counts), comparisons=rows, conflicts=conflicts,
                retrospective_positive=dict(uncontested=counts["equal_positive"],
                                            corrected=corrected,
                                            total=counts["equal_positive"] + corrected))


def evidence_at(points, event, at):
    """Keep phase totals and ADV clocks independent. No use of future denominators."""
    eligible = [
        p
        for p in points
        if (p["symbol"], p["con_id"]) == (event["symbol"], event["con_id"])
        and stamp(p["through_utc"]) <= stamp(p.get("phase_available_utc", p["available_utc"])) <= at
    ]
    if not eligible:
        return None
    latest = max(stamp(row["through_utc"]) for row in eligible)
    rows = [r for r in eligible if stamp(r["through_utc"]) == latest]
    try:
        totals = [(r["closed_minutes"], Decimal(r["phase_volume"])) for r in rows]
    except (KeyError, ArithmeticError, TypeError, ValueError):
        return None
    if any(not v.is_finite() or v < 0 or v != v.to_integral_value() for _, v in totals):
        return None
    if len(set(totals)) != 1:
        return None
    known = [r for r in rows if r.get("rvol") is not None and stamp(r["available_utc"]) <= at]
    bases = set()
    invalid = False
    with localcontext() as ctx:
        ctx.prec = 45
        for r in known:
            try:
                adv, total, ratio = map(Decimal, (r["adv20"], r["phase_volume"], r["rvol"]))
                if (
                    not all(v.is_finite() for v in (adv, total, ratio))
                    or adv <= 0
                    or total < 0
                    or ratio != total / adv
                    or (total >= 5 * adv) is not r.get("at_least_5x")
                ):
                    invalid = True
                bases.add((adv, tuple(r.get("prior_dates", ())), r.get("basis"), ratio))
            except (ArithmeticError, KeyError, TypeError, ValueError):
                invalid = True
    p = min(known or rows, key=lambda r: stamp(r["available_utc"]))
    result = dict(
        symbol=p["symbol"],
        con_id=p["con_id"],
        closed_minutes=p["closed_minutes"],
        phase_volume=p["phase_volume"],
        through_utc=p["through_utc"],
        available_utc=p.get("phase_available_utc", p["available_utc"]),
        phase_age_s=(at - stamp(p["through_utc"])).total_seconds(),
        rvol=None,
    )
    if len(bases) > 1:
        return dict(result, rvol_block="CONFLICTING_RVOL_WITNESSES")
    if invalid:
        return dict(result, rvol_block="INVALID_RVOL_WITNESS")
    if stamp(p["available_utc"]) <= at:
        if "phase_over_full_day_adv20" in p:
            # Do not pass an arbitrary stored ratio through the decision boundary.
            with localcontext() as ctx:
                ctx.prec = 45
                try:
                    adv = Decimal(p["adv20"])
                    total = Decimal(p["phase_volume"])
                    if (adv.is_finite() and adv > 0 and total.is_finite() and total >= 0
                            and Decimal(p["phase_over_full_day_adv20"]) == total / adv):
                        result["phase_over_full_day_adv20"] = str(total / adv)
                    else:
                        return dict(result, rvol_block="INVALID_PHASE_RATIO")
                except (ArithmeticError, TypeError, KeyError, ValueError):
                    return dict(result, rvol_block="INVALID_PHASE_RATIO")
        result.update(
            {
                k: p[k]
                for k in ("adv20", "prior_dates", "basis", "rvol", "at_least_5x", "available_utc")
                if k in p
            }
        )
    return result


def prior_minute_gaps(segments):
    """Compact missing same-clock evidence after compare_phase_history. No acquisition or imputation."""
    missing = defaultdict(set)
    conflicts = defaultdict(set)
    for segment in segments:
        if (segment.get("evidence_class") != "NATURAL_READ_ONLY" or segment.get("mode") != "READ_ONLY"):
            continue
        volume = segment["volume"]
        for point in volume["points"]:
            prior = point.get("prior_dates") or []
            if (len(set(prior)) != 20 or len(prior) != 20
                    or any(d >= segment["day"].replace("-", "") for d in prior)):
                continue
            # Only accepted phase clocks are eligible for this inventory.
            if not point.get("validated_phase_interval"):
                continue
            start, minutes = point["validated_phase_interval"]
            for field, groups in (("missing_phase_dates", missing), ("conflicting_phase_dates", conflicts)):
                for day in point[field]:
                    groups[point["symbol"], point["con_id"], segment["phase"], start, day].add(minutes)
    rows = []
    for key in sorted(set(missing) | set(conflicts)):
        symbol, cid, phase, start, day = key
        rows.append(dict(symbol=symbol, con_id=cid, phase=phase, ny_start_minute=start, prior_date=day,
                         missing_closed_minutes=sorted(missing[key] - conflicts[key]),
                         conflicting_closed_minutes=sorted(conflicts[key])))
    return dict(execution_allowed=False, groups=rows,
                missing_intervals=sum(len(r["missing_closed_minutes"]) for r in rows))
