"""P01 offline one-share competing outcomes. No broker or order interface."""

from collections import Counter, defaultdict
from math import ceil, isfinite, sqrt
from statistics import mean, stdev
from zoneinfo import ZoneInfo
from .focus_bidask import instant
from .wave_plan import scenarios, HORIZONS

EVENTS = ("TARGET", "STOP", "TIME", "UNKNOWN")
NY = ZoneInfo("America/New_York")


def turn_label(bids, at, horizon, origin, band):
    """Observe two-sided excursions on bids. Never use a gap or a later bid to invent a turn."""
    first = None
    previous = 0
    for stamp, bid, _ in bids:
        elapsed = (instant(stamp) - at).total_seconds()
        if not previous < elapsed <= previous + 2 or not isfinite(bid) or bid <= 0:
            return "UNKNOWN"
        previous = elapsed
        if elapsed <= horizon:
            side = "UP" if bid >= origin + band else "DOWN" if bid <= origin - band else None
            if side and first and first != side:
                return first + "_THEN_" + side
            first = first or side
        if elapsed >= horizon:
            return first or "INSIDE"
    return "UNKNOWN"


def turn_forecast(mark, prior):
    """Separate price-path research. Match prior dates only and expose missing coverage."""
    cohort = [p for p in prior if p["day"] < mark["day"] and p["key"] == mark["key"]
              and p.get("turn_context") == mark["turn_context"]]
    known = [p for p in cohort if p.get("turn") in
             {"UP", "DOWN", "UP_THEN_DOWN", "DOWN_THEN_UP", "INSIDE"}]
    days = len({p["day"] for p in known})
    result = dict(execution_allowed=False, state="ABSTAIN", history=len(cohort),
                  observed=len(known), days=days, missing=len(cohort) - len(known))
    if (len(known) < 30 or days < 5 or len(known) < .9 * len(cohort)
            or mark["turn_context"] == "MISSING"):
        return result
    counts = Counter(p["turn"] for p in known)
    result.update(state="RESEARCH_ONLY", frequencies={name: counts[name] / len(known)
                  for name in ("UP", "DOWN", "UP_THEN_DOWN", "DOWN_THEN_UP", "INSIDE")})
    return result


def adverse_label(bids, at, horizon, ask, spread, risk):
    """Worst observed loss in R through the first stop or horizon, including entry spread."""
    worst = spread / risk
    previous = 0
    for stamp, bid, _ in bids:
        age = (instant(stamp) - at).total_seconds()
        if not previous < age <= previous + 2 or not isfinite(bid) or bid <= 0:
            return None
        if age > horizon:
            return worst
        previous = age
        worst = max(worst, (ask - bid) / risk)
        if worst >= 1 or age == horizon:
            return worst
    return None


def adverse_forecast(mark, prior):
    """Prior-day entry cohorts only. Nearest-rank quantiles, not loss guarantees."""
    if mark["key"][2] != "ENTRY":
        return None
    pool = [p for p in prior if p["day"] < mark["day"] and p["key"] == mark["key"]
            and p["turn_context"] == mark["turn_context"]]
    known = [p for p in pool if p.get("mae_r") is not None and isfinite(p["mae_r"]) and p["mae_r"] >= 0]
    days = len({p["day"] for p in known})
    out = dict(state="ABSTAIN", execution_allowed=False, history=len(pool), observed=len(known), days=days)
    if len(known) >= 30 and days >= 5 and len(known) >= .9 * len(pool) and mark["turn_context"] != "MISSING":
        losses = sorted(p["mae_r"] for p in known)
        out.update(state="RESEARCH_ONLY", median_r=losses[ceil(.5*len(losses))-1],
                   p90_r=losses[ceil(.9*len(losses))-1],
                   stop_frequency=sum(x >= 1 for x in losses)/len(losses))
    return out


def landmarks(x):
    """At entry and first observed 1R before stop. A gap terminates the usable prefix."""
    start = instant(x["entry"])
    day = start.astimezone(NY).date().isoformat()
    ask = x["ask"]
    risk = ask - x["stop"]
    if x["spread"] == 0:
        return []
    if day != x["day"] or not 0 < x["stop"] < ask - x["spread"] < ask or not isfinite(ask):
        raise ValueError("invalid day or entry")
    marks = [("ENTRY", start, 0, ask - x["spread"], x["spread"])]
    last = start
    for i, (stamp, bid, offer) in enumerate(x["bids"]):
        at = instant(stamp)
        if (
            not 0 < (at - last).total_seconds() <= 2
            or (at - start).total_seconds() >= 120
            or not isfinite(bid)
            or bid <= x["stop"]
        ):
            break
        last = at
        if bid >= ask + risk:
            if bid < ask + 2 * risk and offer is not None and isfinite(offer) and offer > bid:
                marks.append(("ONE_R", at, i + 1, bid, offer - bid))
            break
    result = []
    for stage, at, index, bid, spread in marks:
        f = scenarios(x, at, bid, 10)
        trend = (
            "MISSING"
            if not f
            else "WEAK"
            if f["danger"] or f["delta_cents"]["impulse"] <= 0
            else "RISING"
        )
        group = "ETF" if x["symbol"] in ("SPY", "QQQ") else "STOCK"
        key = (group, x["phase"], stage, trend, "WIDE" if spread / risk > 0.25 else "TIGHT")
        for horizon in HORIZONS:
            if (at - start).total_seconds() + horizon > 120:
                continue
            # Ignore sub-spread oscillation and match bands in risk units.
            band = max(spread, risk / 2)
            scenario = f if horizon == 10 else scenarios(x, at, bid, horizon)
            delta = scenario.get("delta_cents", {}).get("blend")
            direction = ("MISSING" if delta is None else "UP" if delta >= band else
                         "DOWN" if delta <= -band else "INSIDE")
            labels = {}
            for target in (1, 2, 3) if stage == "ENTRY" else (2, 3):
                labels[target] = label(x["bids"][index:], at, horizon, ask, risk, target, stage)
            result.append(
                dict(
                    key=key + (horizon,),
                    day=day,
                    at=at.isoformat(),
                    risk=risk,
                    immediate=0 if stage == "ENTRY" else (bid - ask) / risk,
                    turn_context=direction,
                    band_cents=band,
                    mae_r=adverse_label(x["bids"], at, horizon, ask, spread, risk)
                    if stage == "ENTRY" else None,
                    turn=turn_label(x["bids"][index:], at, horizon, bid, band),
                    labels=labels,
                )
            )
    return result


def label(bids, at, horizon, ask, risk, target, stage):
    previous = 0
    # Never assume an execution at a skipped stop. Use the actual observed bid.
    for stamp, bid, _ in bids:
        t = (instant(stamp) - at).total_seconds()
        if not previous < t <= previous + 2 or not isfinite(bid) or bid <= 0:
            break
        previous = t
        r = (bid - ask) / risk
        if r <= (-1 if stage == "ENTRY" else 0):
            event = "STOP"
        elif t > horizon:
            event = "TIME"
        elif r >= target:
            event = "TARGET"
        elif t == horizon:
            event = "TIME"
        else:
            continue
        return event, r, t
    return "UNKNOWN", None, None


def predict(mark, prior, friction_cents=2):
    """Historical frequencies include failures to observe. Rank only matched complete paths.
    Stress is incremental to the captured spread. The day margin is a heuristic, not a CI.
    """
    if not isfinite(friction_cents) or friction_cents < 0:
        raise ValueError("invalid stress")
    sample = [p for p in prior if p["day"] < mark["day"] and p["key"] == mark["key"]]
    matched = [p for p in sample if all(v[0] != "UNKNOWN" for v in p["labels"].values())]
    days = len({p["day"] for p in matched})
    entry = mark["key"][2] == "ENTRY"
    out = dict(
        execution_allowed=False,
        history=len(sample),
        matched=len(matched),
        days=days,
        decision="ABSTAIN" if entry else "KEEP_EXISTING_PROTECTION",
        options={},
        stress_cents=friction_cents,
    )
    if not sample:
        return dict(out, reason="NO_PRIOR_MATCHES")
    ready = (
        len(matched) >= 30
        and days >= 5
        and len(matched) >= 0.9 * len(sample)
        and mark["key"][3] != "MISSING"
    )
    for k in mark["labels"]:
        counts = Counter(p["labels"][k][0] for p in sample)
        option = out["options"][k] = dict(probabilities={e: counts[e] / len(sample) for e in EVENTS})
        if not matched:
            continue
        by_day = defaultdict(list)
        for p in matched:
            value = p["labels"][k][1]
            by_day[p["day"]].append(value)
        means = list(map(mean, by_day.values()))
        # Compare a held position with liquidating now, using the current mark.
        values = sorted(v for vs in by_day.values() for v in vs)
        edge = mean(means) - mark["immediate"] - friction_cents / mark["risk"]
        option.update(
            mean_gross_r=mean(values),
            day_balanced_stressed_edge_r=edge,
            quantiles_r=[values[round(q * (len(values) - 1))] for q in (0.1, 0.5, 0.9)],
        )
        if days >= 2:
            option["score"] = edge - 2 * stdev(means) / sqrt(days)
    if not ready:
        return dict(out, reason="INSUFFICIENT_COVERAGE_OR_CONTEXT")
    best = max(out["options"], key=lambda k: out["options"][k]["score"])
    if out["options"][best]["score"] <= 0:
        return dict(out, decision="SKIP" if entry else "TAKE_PROFIT", reason="NO_POSITIVE_STRESSED_EDGE")
    return dict(
        out,
        decision="ENTER_SIM" if entry else "HOLD_RUNNER",
        target_r=best,
        stop_r=-1 if entry else 0,
        reason="POSITIVE_STRESSED_EDGE",
    )


def walk_forward(groups):
    """Freeze every prediction to previous NY dates. Realised labels are for scoring only."""
    history = defaultdict(list)
    errors = defaultdict(list)
    turn_errors = defaultdict(list)
    turn_states = Counter()
    adverse_states = Counter()
    frequencies = Counter()
    descriptive = defaultdict(Counter)
    excluded = 0
    for row, marks in sorted(groups, key=lambda pair: pair[0]["entry"]):
        row["distributions"] = []
        if not marks:
            row["distribution_block"] = "LOCKED_ENTRY"
            excluded += 1
        for m in marks:
            key = m["key"]
            result = predict(m, history[key])
            frequencies[result["decision"]] += 1
            adverse = adverse_forecast(m, history[key])
            if adverse:
                adverse_states[adverse["state"]] += 1
            turns = turn_forecast(m, history[key])
            turn_states[turns["state"]] += 1
            if turns["state"] == "RESEARCH_ONLY" and m["turn"] != "UNKNOWN":
                turn_errors[(key[0], key[2], key[-1])].append(
                    sum((prob - int(event == m["turn"])) ** 2
                        for event, prob in turns["frequencies"].items())
                )
            row["distributions"].append(
                dict(context=key, at=m["at"], forecast=result, observed=m["labels"],
                     direction=m["turn_context"], band_cents=m["band_cents"],
                     adverse_forecast=adverse, observed_mae_r=m.get("mae_r"),
                     turn_forecast=turns, observed_turn=m["turn"])
            )
            for k, opt in result["options"].items():
                actual = m["labels"][k][0]
                errors[(key[0], key[2], key[-1], k)].append(
                    sum((opt["probabilities"][e] - int(e == actual)) ** 2 for e in EVENTS)
                )
            for k, v in m["labels"].items():
                descriptive[(key[0], key[2], key[-1], k)][v[0]] += 1
            history[key].append(m)
    return dict(
        excluded_locked=excluded,
        retrospective_only=[
            dict(
                group=k[0],
                stage=k[1],
                seconds=k[2],
                target_r=k[3],
                n=sum(v.values()),
                counts={e: v[e] for e in EVENTS},
                frequencies={e: v[e] / sum(v.values()) for e in EVENTS},
            )
            for k, v in descriptive.items()
        ],
        decisions=frequencies,
        turn_states=turn_states,
        adverse_states=adverse_states,
        turn_brier=[
            dict(group=k[0], stage=k[1], seconds=k[2], n=len(v), score=mean(v))
            for k, v in turn_errors.items()
        ],
        brier=[
            dict(group=k[0], stage=k[1], seconds=k[2], target_r=k[3], n=len(v), score=mean(v))
            for k, v in errors.items()
        ],
    )
