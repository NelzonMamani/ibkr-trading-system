"""Retrospective P01 SIM diagnostics. Never pass these results to an entry or exit rule.

Gross R uses the entry ask and observed bid without fills, fees or latency.
Extrema belong to the held interval only. The separate 10s recovery sample
requires observations through the horizon and gaps of at most two seconds.
"""

import itertools
from datetime import timedelta
from math import isclose
from statistics import mean

from .focus_bidask import instant


def _recovery(points, exit_time, exit_bid, ask, risk):
    previous = exit_time
    window = []
    for t, bid in points:
        if t <= exit_time:
            continue
        if t - previous > 2:
            break
        previous = t
        elapsed = round(t - exit_time, 6)
        if elapsed <= 10:
            window.append((elapsed, bid))
        if elapsed >= 10:
            # Later samples establish coverage but cannot improve the observed peak.
            return {
                "best_change_r": (max(b for _, b in window) - exit_bid) / risk,
                "worst_change_r": (min(b for _, b in window) - exit_bid) / risk,
                "return_to_entry_s": next((s for s, b in window if b >= ask), None)
                if exit_bid < ask
                else None,
                "samples": len(window),
            }
    return None


def delayed_marks(points, decision, bid, risk):
    """Next observed bid at/after each reaction delay. Reject gaps and price ties.
    These stress marks cannot stand in for actual broker execution receipts.
    """
    result = {}
    for ms in (250, 500, 1000):
        previous = decision
        for t, group in itertools.groupby(points, key=lambda x: x[0]):
            prices = {v for _, v in group}
            if len(prices) != 1 or t - previous > 2 or t <= previous:
                break
            previous = t
            elapsed = round((t - decision) * 1000000)
            if elapsed < 1000 * ms:
                continue
            if elapsed <= 1000 * ms + 250000:
                value = prices.pop()
                result[str(ms)] = dict(
                    elapsed_ms=elapsed / 1000, bid_cents=value, change_r=(value - bid) / risk
                )
            break
    return result


def metrics(trial, outcome):
    """Evaluate a single impulse_exits outcome against its original full bid tape."""
    state = outcome["state"]
    start = instant(trial["entry"])
    data = {"state": state, "symbol": trial["symbol"], "entry": start.isoformat()}
    if state in ("CENSORED", "ENTRY_SPREAD_CONFLICT"):
        return data
    if state != "OBSERVED":
        raise ValueError("unknown SIM state")
    ask, spread, initial_stop = (trial[k] for k in ("ask", "spread", "stop"))
    risk = ask - initial_stop
    if not 0 < initial_stop < ask - spread <= ask < 10**12:
        raise ValueError("invalid starting risk")
    t, bid = outcome["age"], outcome["bid"]
    stop = outcome["stop"]
    if not (0 < t <= 122 and 0 < bid < 10**12 and initial_stop <= stop < 10**12):
        raise ValueError("invalid exit")
    gross = (bid - ask) / risk
    if not isclose(gross, outcome["gross_r"], abs_tol=1e-10):
        raise ValueError("unmatched exit return")
    points = []
    previous = 0
    exit_index = None
    for stamp, value, _ in trial["bids"]:
        age = (instant(stamp) - start).total_seconds()
        if age > 122:
            break
        if not (age > 0 and age >= previous and 0 < value < 10**12):
            raise ValueError("invalid bid path")
        previous = age
        if (age, value) == (t, bid) and exit_index is None:
            exit_index = len(points)
        points.append((age, value))
    if exit_index is None:
        raise ValueError("missing exit receipt")
    held = [(0, ask - spread), *points[: exit_index + 1]]
    prior_age, prior_bid = held[-2]
    gap = max(b[0] - a[0] for a, b in itertools.pairwise(held))
    peak_s, peak = max(held, key=lambda pair: pair[1])
    mfe = max(0, peak - ask) / risk
    trough_s, trough = min(held, key=lambda pair: pair[1])
    mae = (ask - trough) / risk
    data.update(
        gross_r=gross,
        age_s=t,
        mfe_r=mfe,
        mae_r=mae,
        mfe_cents=max(0, peak - ask),
        mae_cents=ask - trough,
        trough_s=trough_s if mae else None,
        peak_s=peak_s if mfe else None,
        first_profit_s=next((s for s, b in held if b > ask), None),
        giveback_r=mfe - gross,
        capture_ratio=gross / mfe if mfe else None,
        stop_overshoot_r=max(0, stop - bid) / risk,
        initial_stop_overshoot_r=max(0, initial_stop - bid) / risk,
        max_gap_s=gap,
        final_bid_gap_s=t - prior_age,
        final_bid_drop_r=max(0, prior_bid - bid) / risk,
        spread_cost_r=spread / risk,
        exit_after_gap=t - prior_age > 2,
        continuous=gap <= 2,
        delayed_bid_marks=delayed_marks(points[exit_index + 1 :], t, bid, risk),
        post_10s=_recovery(points[exit_index + 1 :], t, bid, ask, risk),
    )
    return data


def summary(rows):
    """One policy per call. Sequential equal-risk drawdown is not portfolio P&L."""
    ordered = sorted(rows, key=lambda x: instant(x["entry"]))
    seen = set()
    observed = []
    overlap = False
    prior_end = None
    for row in ordered:
        start = instant(row["entry"])
        key = (row["symbol"], start)
        if key in seen:
            raise ValueError("duplicate policy observation")
        seen.add(key)
        if row["state"] != "OBSERVED":
            continue
        if prior_end is not None and start <= prior_end:
            overlap = True
        prior_end = start + timedelta(seconds=row["age_s"])
        observed.append(row)
    continuous = [r for r in observed if r["continuous"]]
    dd = None
    if ordered and not overlap and len(continuous) == len(ordered):
        equity = high = dd = 0.0
        for row in continuous:
            equity += row["gross_r"]
            high = max(high, equity)
            dd = max(dd, high - equity)
    return {
        "total": len(ordered),
        "observed": len(observed),
        "censored": sum(r["state"] == "CENSORED" for r in ordered),
        "blocked": sum(r["state"] == "ENTRY_SPREAD_CONFLICT" for r in ordered),
        "continuous": len(continuous),
        "recovery_evaluable": sum(r["post_10s"] is not None for r in observed),
        "observed_gross_expectancy_r": mean(r["gross_r"] for r in observed) if observed else None,
        "continuous_gross_expectancy_r": mean(r["gross_r"] for r in continuous) if continuous else None,
        "overlapping": overlap,
        "sequential_max_drawdown_r": dd,
    }
