"""Causal long-side research decisions. No broker imports, mutations or fill inference."""
from collections import Counter
from decimal import Decimal
from math import isfinite


def evaluate(row, horizon=120):
    result = dict(execution_allowed=False, fill_inferred=False, horizon=horizon,
                  actions=[], gross_cents=None)
    if horizon not in (30, 60, 120):
        raise ValueError("unsupported horizon")
    if not row.get("opening") or row.get("execution_allowed") is not False:
        return dict(result, state="NO_PATH")
    if row.get("level_context", {}).get("state") != "READY":
        return dict(result, state="NO_CONTEXT")
    entry, stop, trigger = map(Decimal, (row["ask"], row["stop"], row["trigger"]))
    if not 0 < stop < trigger <= entry or row["bid"] <= stop:
        return dict(result, state="ENTRY_REJECTED")
    risk = entry-stop
    levels = row["level_context"]
    weak = any(a["slowing"] and not a["volume_rising"] for a in levels["approaches"])
    reversal = (row.get("reversal") or {}).get("state") == "REVERSAL_WARNING"
    nearby = sorted({Decimal(str(p)) for p in levels["levels"].values()
                     if entry < Decimal(str(p)) <= entry+risk})
    result.update(nearby=[float(x) for x in nearby], slowing_weak=weak, reversal=reversal)
    defended = row["bid"] >= trigger
    prior, below, active, peak = 0, None, stop, Decimal(row["bid"])
    crossed = None
    actions = result["actions"]

    def record(age, action):
        actions.append(dict(seconds=age, action=action, active_stop=float(active)))

    record(0, "HOLD" if defended else "WAIT_FOR_BID_CONFIRMATION")
    for age, raw in row["opening"]["validated_path"]:
        bid = Decimal(raw)
        if not isfinite(age) or age <= 0 or age < prior or not bid.is_finite() or bid <= 0:
            raise ValueError("invalid bid path")
        if age-prior > 2:
            record(prior+2, "COVERAGE_LOST")
            return dict(result, state="GAPPED")
        prior = age
        reason = None
        if bid <= active:
            reason = "INITIAL_STOP" if active == stop else "RAISED_STOP"
        elif age >= horizon:
            reason = "TIMEOUT"
        elif bid >= entry+2*risk:
            reason = "TARGET"
        elif bid >= trigger:
            if not defended:
                record(age, "CONFIRMED")
            defended, below = True, None
        elif defended and age <= 10:
            if below is not None and age > below:
                reason = "FAILED_BREAK"
            elif below is None:
                below = age
        if reason:
            record(age, reason)
            return dict(result, state="OBSERVED", reason=reason, gross_cents=float(bid-entry))
        peak = max(peak, bid)
        if nearby and bid >= nearby[0] and crossed is None:
            crossed = age
            record(age, "LEVEL_CROSSED")
        rejected = crossed is not None and age > crossed and bid < nearby[0]
        if active < entry and bid > entry and (peak >= entry+risk or
                (peak >= entry+risk/2 and (weak or reversal or rejected))):
            active = entry
            record(age, "PROTECT_REJECTION" if rejected else "PROTECT_BREAKEVEN")
        if peak >= entry+risk*Decimal("1.5") and bid > peak-risk:
            new_stop = (peak-risk).to_integral_value(rounding="ROUND_FLOOR")
            if new_stop > active:
                active = new_stop
                record(age, "TRAIL")
    return dict(result, state="INCOMPLETE")


def compare(rows):
    reports = {}
    for horizon in ("30","60","120"):
        pairs = []
        counts = Counter()
        for row in rows:
            trial = evaluate(row, int(horizon))
            counts[trial["state"]] += 1
            baseline = row.get("callback_horizons", {}).get(horizon, {}).get("FIXED_2R", {})
            if trial["state"] == baseline.get("state") == "OBSERVED":
                pairs.append(dict(event_id=row["event_id"], symbol=row["symbol"], family=row["family"],
                                  fixed=baseline["gross_cents"], contextual=trial["gross_cents"]))
        reports[horizon] = dict(states=dict(counts), pairs=pairs,
                                delta_cents=sum(x["contextual"]-x["fixed"] for x in pairs) if pairs else None)
    return reports


def coverage(rows):
    """Keep feed timing separate from book freshness and protection outcomes."""
    delays, reasons = Counter(), Counter()
    for row in rows:
        probe = row.get("opening")
        if not probe:
            delays["NO_PROBE"] += 1
            continue
        seconds = probe["first_bid_s"]
        if seconds is not None and seconds <= 2:
            delays["WITHIN_ONE" if seconds <= 1 else "ONE_TO_TWO"] += 1
            continue
        delays["NO_BID_IN_TEN" if seconds is None else "AFTER_TWO"] += 1
        fields = probe["fields_first_2s"]
        clocks = probe["paired_seconds_first_2s"]
        if clocks.get("later") or clocks.get("invalid") or fields.get("bid"):
            reasons["REVIEW_REJECTED_RECEIPT"] += 1
        elif clocks:
            reasons["MARKET_SECOND_NOT_AFTER_ENTRY"] += 1
        elif fields.get("OTHER_STREAM"):
            reasons["STREAM_CHANGE"] += 1
        elif fields:
            reasons["NO_BID_PRICE_CALLBACK"] += 1
        else:
            reasons["NO_CALLBACK"] += 1
    return dict(first_bid=dict(delays), delayed=dict(reasons), execution_allowed=False)


def entry_clock(at, quote, first_bid_s):
    """Estimate when initial bid evidence expires without treating a snapshot as a refresh."""
    from datetime import datetime
    from src.market_data.ross_book_clock import MAX_SIDE_AGE
    clocks = [datetime.fromisoformat(quote["bid_received_utc"])]
    if quote.get("book_source") == "TICK_BID_ASK":
        clocks.append(datetime.fromisoformat(quote["book_market_utc"]))
    if any(t.utcoffset() is None or t > at for t in clocks):
        raise ValueError("invalid entry clock")
    age = (at-min(clocks)).total_seconds()
    remaining = max(0, MAX_SIDE_AGE-age)
    return dict(entry_bid_age_s=age, remaining_s=round(remaining,6),
                stale_before_next_bid=first_bid_s > round(remaining,6) if first_bid_s is not None else None,
                execution_allowed=False)


def matched_controls(rows, horizon=120):
    """Use the intersection of complete callback paths for all three controls."""
    results = []
    for r in rows:
        trial = evaluate(r, horizon)
        group = r.get("callback_horizons",{}).get(str(horizon),{})
        names = ("FIXED_2R", "ADAPTIVE_TRAIL", "FAILED_BREAK")
        if trial["state"]!="OBSERVED" or any(group.get(n,{}).get("state")!="OBSERVED" for n in names):
            continue
        results.append(dict(symbol=r["symbol"], event_id=r["event_id"], family=r["family"],
                            contextual=trial["gross_cents"], **{n:group[n]["gross_cents"] for n in names}))
    return results


def sensitivity(rows):
    """Retrospective subsets only. Next-bid timing is unavailable at entry."""
    handoff = [r for r in rows if r.get("entry_clock", {}).get("stale_before_next_bid") is False]
    expired = [r for r in rows if r.get("entry_clock", {}).get("stale_before_next_bid") is True]
    changed = []
    for r in rows:
        full = evaluate(r)
        if full["state"] not in {"OBSERVED", "INCOMPLETE", "GAPPED"}:
            continue
        neutral = dict(r, level_context=dict(state="READY", levels={}, approaches=[]), reversal={})
        baseline = evaluate(neutral)
        if full["actions"] != baseline["actions"] or full["gross_cents"] != baseline["gross_cents"]:
            changed.append(r["event_id"])
    return dict(execution_allowed=False, retrospective_only=True, on_time=len(handoff),
                expired=len(expired), unknown=len(rows)-len(handoff)-len(expired),
                level_or_warning_changed_actions=changed,
                matched_on_time={str(h):matched_controls(handoff,h) for h in (30,60,120)})
