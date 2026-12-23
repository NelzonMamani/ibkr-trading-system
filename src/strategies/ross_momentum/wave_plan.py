"""P01 SIM. Forecast bid scenarios from completed bars, then observe a single flat-to-flat retry."""

from math import ceil, floor, sqrt, isfinite
from statistics import median
from .focus_bidask import instant
from .impulse_features import _suffix, features
from .patterns.pattern_inputs import _ema

HORIZONS = (10, 30, 60, 120)


def scenarios(x, at, bid, horizon):
    if horizon not in HORIZONS or at.utcoffset() is None:
        raise ValueError("invalid landmark")
    bars = [
        b
        for b in x["bars"]
        if (b.get("symbol"), b.get("con_id"), b.get("connection_epoch"))
        == (x["symbol"], x["con_id"], x["epoch"])
    ]
    s, end = _suffix(bars, at)
    risk = x["ask"] - x["stop"]
    if risk <= 0 or not isfinite(bid) or bid <= 0:
        raise ValueError("invalid risk or bid")
    if len(s) < 5:
        return {}
    f = features(bars, at, risk)
    closes = [v.close for v in s]
    if abs(closes[-1] - bid) > risk + x["spread"]:
        return {}
    n = horizon // 5
    # Signed increments in cents. Attenuate long extrapolations.
    forecasts = {"flat": 0.0, "impulse": risk * f["projected_r"] * sqrt(n / 2)}
    if len(s) >= 10:
        ema = _ema(closes, 9)
        forecasts["reversion"] = (ema - closes[-1]) * (1 - 0.8**n)
        trend = (ema - _ema(closes[:-1], 9)) * sqrt(n)
        votes = sum(
            bool(f.get(k))
            for k in ("wick", "red_heavy", "macd_fade", "below_vwap", "ema_break", "stall")
        )
        forecasts["trend"] = trend if votes < 2 else min(0.0, trend)
    # Non-overlapping historical changes, anchored to the latest known close.
    moves = [closes[i] - closes[i - n] for i in range(len(s) - 1, n - 1, -n)]
    if len(moves) >= 4:
        forecasts["historical"] = median(moves)
    blended = median([v for k, v in forecasts.items() if k != "flat"])
    forecasts["blend"] = blended
    peak = max(b.high for b in s[-5:])
    trough = min(b.low for b in s[-5:])
    # Use observed retracements from earlier local highs as a scenario, never as a fill.
    drops = [max(b.high for b in s[i - 2 : i]) - s[i].low for i in range(2, len(s))]
    depth = max(1, ceil(median([d for d in drops if d > 0] or [(peak - trough) / 2])))
    return dict(
        end=end,
        horizon=horizon,
        delta_cents=forecasts,
        depth=depth,
        support=floor(bid - depth),
        resistance=ceil(peak),
        efficiency=f["efficiency"],
        danger=bool(f.get("red_heavy") or f.get("wick") or f.get("ema_break")),
        expected_bid=bid + blended,
    )


def proposal(x, horizon):
    ask = x["ask"]
    bid = ask - x["spread"]
    f = scenarios(x, instant(x["entry"]), bid, horizon)
    if not f:
        return dict(state="NO_HISTORY")
    stop = max(x["stop"], f["support"] - 1)
    target = floor(f["expected_bid"])
    if not 0 < stop < bid < ask or f["danger"] or target - ask < 2 * (ask - stop):
        return dict(state="ABSTAIN", forecast=f)
    return dict(state="PLAN", entry=ask, stop=stop, target=target, forecast=f)


def score(x, plan):
    """Separate future-label pass. No imputation through missed prices."""
    f = plan.get("forecast")
    if not f:
        return None
    start = instant(x["entry"])
    initial = x["ask"] - x["spread"]
    last = 0
    for stamp, bid, _ in x["bids"]:
        age = (instant(stamp) - start).total_seconds()
        if not last < age <= last + 2 or not isfinite(bid) or bid <= 0:
            return None
        last = age
        if age >= f["horizon"]:
            actual = bid - initial
            return dict(
                age=age,
                actual=actual,
                absolute_errors={k: abs(actual - d) for k, d in f["delta_cents"].items()},
            )
    return None


def observe(x, plan, *, detail=False):
    if plan["state"] != "PLAN":
        return plan["state"]
    start = instant(x["entry"])
    last = 0
    for stamp, bid, _ in x["bids"]:
        age = (instant(stamp) - start).total_seconds()
        if not last < age <= last + 2 or not isfinite(bid) or bid <= 0:
            return "GAP"
        last = age
        if bid <= plan["stop"]:
            return "STOP"
        if age > plan["forecast"]["horizon"]:
            return "TIME"
        if bid >= plan["target"]:
            if detail:
                return dict(reason="TARGET", age=age, bid=bid, continuous=True)
            return "TARGET"
        if age == plan["forecast"]["horizon"]:
            return "TIME"
    return "UNRESOLVED"


def retry(x, exit_mark):
    """Only after a continuous fixed-target exit. Require a dip, reclaim, then a fresh confirmation."""
    if (exit_mark.get("reason") != "TARGET" or exit_mark.get("continuous") is not True
            or x.get("execution_allowed", False) is not False or x.get("sim_rebindings")):
        return dict(state="NO_ELIGIBLE_EXIT")
    start = instant(x["entry"])
    when = exit_mark["age"]
    high = exit_mark["bid"]
    risk = x["ask"] - x["stop"]
    depth = None
    prev = when
    low = None
    armed = False
    order = None
    reached = False
    before = 0
    for stamp, bid, ask in x["bids"]:
        t = instant(stamp)
        age = (t - start).total_seconds()
        if not reached:
            if (not before < age <= before + 2 or not isfinite(bid)
                    or bid <= x["stop"] or high <= x["ask"]):
                return dict(state="NO_ELIGIBLE_EXIT")
            before = age
        if age < when:
            continue
        if age == when and not reached and bid == high:
            initial = scenarios(x, t, bid, 10)
            depth = initial.get("depth")
            reached = True
            continue
        if not reached or not prev < age <= prev + 2 or not isfinite(bid) or bid <= 0:
            return dict(state="GAP", plan=order)
        prev = age
        if order:
            reason = (
                "STOP"
                if bid <= order["stop"]
                else "TIME"
                if age > order["at"] + 30
                else "TARGET"
                if bid >= order["target"]
                else None
            )
            if reason:
                return dict(
                    state=reason,
                    plan=order,
                    exit_bid=bid,
                    age=age,
                    gross_r=(bid - order["entry"]) / (order["entry"] - order["stop"]),
                )
            continue
        if age - when > 30:
            return dict(state="EXPIRED")
        if bid >= high:
            if low is not None:
                return dict(state="MISSED")
            if bid > high:
                depth = scenarios(x, t, bid, 10).get("depth")
            high = bid
            continue
        if high - bid > risk:
            return dict(state="INVALIDATED")
        f = scenarios(x, t, bid, 10)
        if low is None:
            if depth and high - bid >= depth:
                low = bid
            continue
        if bid <= low:
            low = bid
            armed = False
            continue
        if (
            not f
            or f["danger"]
            or f["delta_cents"]["impulse"] <= 0
            or ask is None
            or not 0 < ask - bid <= x["spread"]
        ):
            armed = False
            continue
        if not armed:
            armed = bid
            continue
        if bid <= armed:
            # A lower confirmation may not quietly lower the reclaim threshold.
            armed = False
            continue
        stop = floor(low) - 1
        target = floor(min(high, f["expected_bid"]))
        if 0 < stop < bid and ask - stop <= risk and target - ask >= 2 * (ask - stop):
            order = dict(at=age, entry=ask, stop=stop, target=target, execution_allowed=False)
    return dict(state="UNRESOLVED" if order else "NO_CONFIRMATION", plan=order)


def trade_label(x, plan):
    """Diagnostic only. Contiguous future traded closes, never a bid or a SIM exit."""
    from .impulse_features import _validated

    f = plan.get("forecast")
    if not f:
        return None
    rows = {}
    for row in x["bars"]:
        if row.get("kind") != "TRADES_5S" or (
            row.get("symbol"),
            row.get("con_id"),
            row.get("connection_epoch"),
        ) != (x["symbol"], x["con_id"], x["epoch"]):
            continue
        rows.setdefault(int(row["start"]), []).append(row)
    closes = []
    requests = set()
    for start in range(f["end"] - 5, f["end"] + f["horizon"], 5):
        if len(rows.get(start, ())) != 1:
            return None
        row = rows[start][0]
        value = _validated(row)
        if not value or instant(row["received_utc"]).timestamp() < start + 5:
            return None
        requests.add(row["request_id"])
        closes.append(value[0][-1])
    if len(requests) != 1:
        return None
    actual = float((closes[-1] - closes[0]) * 100)
    return dict(actual=actual, absolute_errors={k: abs(actual - d) for k, d in f["delta_cents"].items()})


def followup(x):
    """Independent research continuation after the original last validated bid.
    Never alter original marks. Ignore ambiguous simultaneous receipts.
    """
    from .level1_pressure import Pressure
    import json

    if not x.get("tape") or not x["bids"]:
        return x
    bids = list(x["bids"])
    book = Pressure(x)
    entry = instant(x["entry"])
    last = instant(bids[-1][0])
    for row in x["tape"]:
        at = instant(row["received_utc"])
        if at <= last:
            continue
        if (at - entry).total_seconds() > 122:
            break
        try:
            seq = int(row["sequence"])
            if seq <= book.sequence or (book.last and at < book.last):
                break
            book.sequence = seq
            book.apply(row, at)
            if row["field"] not in ("bid", "paired_book") or book.counts[at] != 1:
                continue
            if row["field"] == "paired_book" and json.loads(row["value"])["second"] <= last.timestamp():
                continue
            price = book.book["bid"][0]
            ask = None
            if "ask" in book.book:
                offer, stamp, second = book.book["ask"]
                if (
                    (book.book["bid"][2] is None) == (second is None)
                    and 0 <= (at - stamp).total_seconds() <= 2
                    and offer > price
                ):
                    ask = float(offer * 100)
            bids.append((at.isoformat(), float(price * 100), ask))
        except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError, AttributeError):
            break
    return dict(x, bids=bids)
