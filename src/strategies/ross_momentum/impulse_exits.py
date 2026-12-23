"""P01 offline one-share bid comparisons. No orders, fills or position mutation."""

from .level1_pressure import Pressure
from math import floor, ceil
from .focus_bidask import instant
from .impulse_features import features, resistance_context

TARGETS = (0.5, 1, 1.5, 2, 2.5, 3, 4)
RULES = tuple(f"fixed_{n:g}R" for n in TARGETS) + (
    "half_risk",
    "breakeven",
    "step_lock",
    "trail_50",
    "trail_75",
    "swing_low",
    "atr",
    "red_heavy",
    "wick",
    "ema_break",
    "macd_fade",
    "below_vwap",
    "stall",
    "spread_shock",
    "failed_launch",
    "fade_10s",
    "double_rejection",
    "confluence",
    "projected_target",
    "adaptive_runner",
    "supply_guard",
    "bid_runner",
    "context_switch",
    "liquidity_guard",
    "flow_defence",
    "flow_runner",
    "liquidity_decay",
    "liquidity_recovery",
    "confirmed_decay_trail",
    "spread_aware_lock",
    "resistance_fade", "effort_fade", "extended_fade",
)
FLAGS = ("red_heavy", "wick", "ema_break", "macd_fade", "below_vwap", "stall")


def deterioration(history, bid, delay, spread, signals, trial):
    """Causal SIM hypothesis. Bid updates are a proxy, never proof of depth."""
    if not history or not 0 < delay <= 2 or trial["spread"] <= 0:
        return ()
    last = history[-1]
    if (
        bid >= last["bid"]
        or signals.get("bid_pressure")
        or signals.get("bid_absorption")
    ):
        return ()
    risk = trial["ask"] - trial["stop"]
    if last["bid"] - bid < max(1, risk * 0.1):
        return ()
    cues = []
    if spread is not None and spread >= max(2 * trial["spread"], 0.35 * risk):
        cues.append("WIDE")
    if signals.get("bid_depleted") or signals.get("ask_pressure"):
        cues.append("BOOK")
    if signals.get("fresh_flow") and signals["volume_ratio_30s"] <= 0.5:
        cues.append("FADING_VOLUME")
    if len(history) >= 3 and all(0 < p["gap"] <= 2 for p in history[-2:]):
        if delay >= max(0.5, 2 * max(p["gap"] for p in history[-2:])):
            cues.append("SLOWING")
        if history[-2]["bid"] > last["bid"]:
            cues.append("LOWER_BIDS")
    # Treat related price signals as a single vote.
    if signals.get("falling_prints") and "LOWER_BIDS" not in cues:
        cues.append("LOWER_PRINTS")
    return tuple(cues)


def path(trial):
    start = instant(trial["entry"])
    ask = trial["ask"]
    risk = ask - trial["stop"]
    prev = start
    last_high = 0
    peak = ask
    wide_since = None
    reject_end = None
    pressure = Pressure(trial)
    history = []
    for stamp, bid, offer in trial["bids"]:
        t = instant(stamp)
        elapsed = (t - start).total_seconds()
        if t < prev or elapsed <= 0 or not 0 < bid < 10**12:
            raise ValueError("invalid bid chronology")
        if elapsed > 122:
            break
        delay = (t - prev).total_seconds()
        prev = t
        if bid > peak:
            peak, last_high = bid, elapsed
        f = features(trial["bars"], t, risk)
        f.update(pressure.at(t, bid))
        if bid > ask and history and 0 < delay <= 2:
            scoped = [b for b in trial["bars"] if (b.get("symbol"), b.get("con_id"),
                      b.get("connection_epoch")) == (trial["symbol"], trial.get("con_id"),
                                                    trial.get("epoch"))]
            context = resistance_context(scoped, t, bid, risk)
            f["resistance_context"] = context
            f["effort_fade"] = bool(context.get(10, {}).get("effort_fade"))
            f["extended_fade"] = bool(
                f["effort_fade"] and context.get(60, {}).get("extension_r", 0) >= 1
                and 300 in context and 0 <= context[300]["distance_r"] <= .5
            )
            f["resistance_fade"] = bid < history[-1]["bid"] and bool(
                context.get(10, {}).get("red") and 60 in context and 300 in context
                and any(0 <= context[k]["distance_r"] <= 0.5 for k in (60, 300))
            )
        # Spread is unknown when only a bid arrived. Require consecutive observations.
        spread = None if offer is None else offer - bid
        if spread is None or spread < max(2, 2 * trial["spread"], 0.5 * risk):
            wide_since = None
        elif wide_since is None or delay > 2:
            wide_since = t
        f["spread_shock"] = wide_since is not None and t > wide_since
        f["failed_launch"] = elapsed >= 15 and peak - ask < 0.25 * risk and bid < ask
        f["fade_10s"] = (
            peak - ask >= 0.5 * risk
            and elapsed - last_high >= 10
            and peak - bid >= 0.25 * risk
        )
        f["double_rejection"] = False
        if f.get("wick") and f["end"] > start.timestamp():
            if reject_end is not None and 0 < f["end"] - reject_end <= 15:
                f["double_rejection"] = True
            reject_end = f["end"]
        # Count independent evidence groups once each.
        exhaustion = sum(
            (
                bool(f.get("red_heavy")),
                bool(f.get("wick") or f.get("stall")),
                bool(f.get("macd_fade") or f.get("ema_break") or f.get("below_vwap")),
                f["spread_shock"],
                f["fade_10s"],
            )
        )
        f["confluence"] = exhaustion >= 2
        # Re-evaluate only on a newly observed bid. Silence alone cannot price an exit.
        f["weak_recovery"] = bool(
            history
            and delay > 0
            and (delay > 2 or history[-1]["gap"] > 2)
            and bid < history[-1]["bid"]
            and bid < ask
            and ask - bid >= risk / 2
            and not f.get("bid_pressure")
            and not f.get("bid_absorption")
        )
        f["decay_cues"] = deterioration(history, bid, delay, spread, f, trial)
        history.append(
            dict(age=elapsed, bid=bid, gap=delay, peak=peak, spread=spread, signals=f)
        )
        if bid <= trial["stop"] or elapsed >= 120:
            break
    return history


def simulate(trial, history, rule):
    if rule not in RULES:
        raise ValueError("unknown policy")
    ask = trial["ask"]
    risk = ask - trial["stop"]
    stop = trial["stop"]
    target = float(rule[6:-1]) if rule.startswith("fixed_") else 2.0
    if rule == "half_risk":
        stop = max(stop, ask - ceil(risk / 2))
    if rule == "adaptive_runner":
        target = 3.0
    if stop >= ask - trial["spread"]:
        return dict(state="ENTRY_SPREAD_CONFLICT")
    locked = False
    warning_at = None
    gap = 0
    for p in history:
        t, bid, peak, f = p["age"], p["bid"], p["peak"], p["signals"]
        gap = max(gap, p["gap"])
        r = (bid - ask) / risk
        reason = None
        if bid <= stop:
            reason = "STOP" if stop == trial["stop"] else "TIGHTER_STOP"
        elif r >= target:
            reason = "TARGET"
        elif t >= 120:
            reason = "TIME"
        elif rule in FLAGS + (
            "confluence",
            "spread_shock",
            "failed_launch",
            "fade_10s",
            "double_rejection",
            "resistance_fade", "effort_fade", "extended_fade",
        ) and f.get(rule):
            reason = rule
        elif rule == "adaptive_runner" and (f["confluence"] or f["failed_launch"]):
            reason = "EXHAUSTION" if f["confluence"] else "FAILED_LAUNCH"
        demand = f.get("bid_pressure") or f.get("bid_absorption")
        supply = f.get("ask_pressure") or f.get("ask_absorption")
        weak = (
            f["failed_launch"]
            or f["fade_10s"]
            or f["spread_shock"]
            or f.get("wick")
            or f.get("red_heavy")
            or f.get("stall")
        )
        if (
            not reason
            and rule == "liquidity_guard"
            and f.get("bid_depleted")
            and not demand
            and p["spread"] is not None
            and p["spread"] > trial["spread"]
            and bid < peak
            and (supply or weak)
        ):
            reason = "BID_DEPLETION"
        flow = (
            f.get("fresh_flow")
            and f["volume_ratio_30s"] >= 1.5
            and gap <= 2
            and trial["spread"] > 0
        )
        if (
            not reason
            and rule in ("flow_defence", "flow_runner")
            and flow
            and f["red_fraction"] >= 0.6
            and f["velocity_r_s"] < 0
            and bid < peak
            and p["spread"] is not None
            and p["spread"] > trial["spread"]
            and (weak or supply or f.get("bid_depleted"))
        ):
            reason = "SELLING_INTO_WIDER_SPREAD"
        if (
            not reason
            and rule in ("context_switch", "supply_guard")
            and supply
            and not demand
            and weak
        ):
            reason = "SUPPLY_CONFIRMED"
        if not reason and rule == "liquidity_recovery" and f["weak_recovery"]:
            reason = "WEAK_RECOVERY"
        if not reason and rule == "liquidity_decay" and len(f["decay_cues"]) >= 2:
            reason = "LIQUIDITY_DECAY"
        # Separate hypothesis. One price drop cannot both raise a stop and trip it.
        # Require a second, later adverse book inside the same continuous interval.
        if not reason and rule == "confirmed_decay_trail":
            cues = f["decay_cues"]
            adverse = ("WIDE" in cues or "BOOK" in cues) and not demand
            # Same 250ms separation used by Level 1 pressure. A burst of
            # repricing callbacks alone cannot confirm persistent weakness.
            if not adverse:
                warning_at = None
            elif warning_at is None or t - warning_at > 2:
                warning_at = t
            elif t - warning_at >= 0.25:
                reason = "REPEATED_BOOK_DECAY"
        if reason:
            return dict(
                state="OBSERVED",
                reason=reason,
                age=t,
                bid=bid,
                stop=stop,
                target=target,
                gross_r=r,
                stress_r=r - 2 / risk,
                gross_cents=bid - ask,
                max_gap=gap,
                giveback_r=(peak - bid) / risk,
                continuous=gap <= 2,
            )
        # A revision is effective only on a subsequent bid, never on a previous low.
        gain = (peak - ask) / risk
        candidate = stop
        if rule == "confirmed_decay_trail" and gain >= 1 and gap <= 2:
            # Start at breakeven after +1R. Narrow only on observed weakness.
            weak_book = warning_at is not None or (f["spread_shock"] and not demand)
            distance = 0.5 if weak_book or (f["confluence"] and not demand) else 1
            candidate = max(ask, peak - max(1, distance * risk))
        if rule == "liquidity_decay" and f["decay_cues"] and bid > ask:
            # Protect part of an open gain only on subsequent receipts.
            candidate = ask + (bid - ask) / 2
        if rule in ("context_switch", "bid_runner"):
            if (
                r >= 0.75
                and demand
                and not supply
                and not weak
                and not f["confluence"]
                and f.get("velocity_r_s", 0) > 0
                and p["spread"] is not None
                and 0 < p["spread"] <= trial["spread"]
            ):
                target = 3.0
            if target == 3.0:
                candidate = max(ask, peak - 0.75 * risk)
        if rule == "flow_runner":
            if (
                flow
                and r >= 1
                and bid == peak
                and f["green_fraction"] >= 0.6
                and f["accelerating"]
                and not weak
                and not supply
                and not f["confluence"]
                and not f.get("bid_depleted")
                and p["spread"] is not None
                and 0 < p["spread"] <= trial["spread"]
            ):
                target = 3.0
            if target == 3.0:
                candidate = max(ask, peak - (0.5 if weak or supply else 0.75) * risk)
        if rule == "breakeven" and gain >= 1:
            candidate = ask
        if rule == "step_lock" and gain >= 0.75:
            candidate = ask + max(0, floor(gain * 2) / 2 - 0.75) * risk
        if rule in ("trail_50", "trail_75") and gain >= 0.75:
            candidate = peak - risk * (0.5 if rule == "trail_50" else 0.75)
        if rule == "swing_low" and gain >= 0.5 and "swing_low_cents" in f:
            candidate = f["swing_low_cents"] - 1
        if rule == "atr" and gain >= 0.5 and "atr_cents" in f:
            candidate = peak - max(1, 1.5 * f["atr_cents"])
        if rule == "projected_target" and not locked and "projected_r" in f and t <= 30:
            target = max(1, min(3, r + max(0, f["projected_r"])))
            locked = True
        if rule == "spread_aware_lock" and gain >= .75 and gap <= 2:
            spread = p["spread"]
            if spread is not None and 0 < spread <= risk / 2:
                fading = f.get("effort_fade") or f.get("confluence") or f.get("decay_cues")
                distance = max(2 * spread, risk * (.35 if fading else .75))
                candidate = min(peak - distance, bid - spread)
        if rule == "adaptive_runner" and gain >= 0.75:
            distance = 1 if f.get("accelerating") else 0.5
            if f.get("stall") or f.get("wick"):
                distance = 0.25
            candidate = max(ask, peak - max(1, distance * risk))
        stop = max(stop, min(floor(candidate), ceil(bid) - 1))
    return dict(state="CENSORED", stop=stop, target=target)


def forecast(trial, history):
    """One landmark per entry. Require full bid coverage through the assessment."""
    risk = trial["ask"] - trial["stop"]
    for i, p in enumerate(history):
        if p["age"] > 30:
            break
        f = p["signals"]
        if "projected_r" not in f:
            continue
        result = dict(
            at=p["age"],
            projected_r=f["projected_r"],
            velocity_r_s=f["velocity_r_s"],
            duration_s=f["duration_s"],
        )
        # Offline scoring only. The next two traded closes must be on this chart.
        from .impulse_features import _validated

        end = f["end"]
        future = []
        for start in (end - 5, end, end + 5):
            bars = [bar for bar in trial["bars"] if int(bar["start"]) == start]
            if (
                len(bars) != 1
                or not _validated(bars[0])
                or instant(bars[0]["received_utc"]).timestamp() < start + 5
            ):
                break
            future.append(bars[0])
        if len(future) == 3 and len({x["request_id"] for x in future}) == 1:
            closes = [float(x["ohlc"][3]) * 100 for x in future]
            result["subsequent_close_r"] = (closes[-1] - closes[0]) / risk
            result["seconds_to_close"] = (
                end + 10 - instant(trial["entry"]).timestamp() - p["age"]
            )
        for q in history[i + 1 :]:
            if q["gap"] > 2:
                break
            if q["age"] >= p["age"] + 10:
                result["actual_r"] = (q["bid"] - p["bid"]) / risk
                result["horizon_s"] = q["age"] - p["age"]
                break
        return result
    return None
