"""Breakout and relative strength diagnostics for the historical comparison."""

import itertools
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import ceil, floor

from .costs import adverse, net100
from .recovery import WatchRecovery, _valid, feed
from .replay import evaluate
from .selection import M, state_at

S = M


@dataclass(frozen=True)
class Threshold:
    turnover: int = 200000
    swing_pct: float = 5
    trend_pct: float = 5
    skew: float = 1 / 3
    votes: int = 4
    extension: int = 3


def linked(x, y):
    return (
        x[8]
        and y[8]
        and 0 < x[4] < x[5]
        and 0 < y[4] < y[5]
        and min(*x[6:8], *y[6:8]) > 0
        and x[2:4] == y[2:4]
        and 0 < y[0] - x[0] <= S
        and 0 <= y[1] - x[1] <= 2 * S
        and 0 <= x[0] - x[1] <= 2 * S
        and 0 <= y[0] - y[1] <= 2 * S
    )


def ofi(books):
    # Signed changes in displayed supply and demand, including size replacements.
    return sum(
        y[6] * (y[4] >= x[4])
        - x[6] * (y[4] <= x[4])
        - y[7] * (y[5] <= x[5])
        + x[7] * (y[5] >= x[5])
        for x, y in itertools.pairwise(books)
    )


def evidence(t, q, bars, prints):
    if not q or len(bars) != 6:
        return
    last = bars[-1]
    if not 0 <= t - last[0] <= 7 * S:
        return
    if not all(
        0 < x[6] <= x[4] <= x[5]
        and x[2] > 0
        and x[3] == last[3]
        and last[0] - x[0] == i * 5 * S
        and x[0] <= x[1] <= t
        for i, x in enumerate(reversed(bars))
    ):
        return
    book = q[-1]
    b, a, bs, az = book[4:8]
    if not (
        book[8]
        and a - b == 1
        and 100 <= b < a <= 2000
        and min(bs, az) >= 20
        and 0 <= t - book[0] <= S // 2
        and 0 <= book[0] - book[1] <= 2 * S
        and t - book[1] <= 2 * S
    ):
        return
    hi = max(x[5] for x in bars)
    lo = min(x[6] for x in bars)
    value = sum(x[2] * x[4] for x in bars) / 100
    loRun = len(q) - 1
    while loRun and q[loRun - 1][0] >= t - 5 * S and linked(q[loRun - 1], q[loRun]):
        loRun -= 1
    if loRun and q[loRun - 1][0] == q[loRun][0]:
        loRun += 1
    long = q[loRun:]
    short = [x for x in long if x[0] >= t - 2 * S]
    if len(short) < 2:
        return
    c = [x[4] for x in bars]
    changes = [y[4] - x[4] for x, y in itertools.pairwise(short)]
    imbalance = sum((x[6] - x[7]) / (x[6] + x[7]) for x in short) / len(short)
    observed = [
        x for x in prints if t - 2 * S < x[0] <= t and x[2] == book[2] and x[6] and x[7]
    ]
    return {
        "bid": b,
        "bid_size": bs,
        "ask_size": az,
        "turnover": value,
        "high": hi,
        "low": lo,
        "prior_high": max(x[5] for x in bars[:-1]),
        "close": c[-1],
        "first": c[0],
        "rising": sum(y > x for x, y in itertools.pairwise(c)),
        "raised": sum(y[6] > x[6] for x, y in itertools.pairwise(bars)),
        "recovery": min(c[1:3]) < c[0] < c[-1] and c[2] < c[3] < c[4] < c[5],
        "bid_move": b - short[0][4],
        "bid_up": sum(v > 0 for v in changes),
        "bid_down": sum(v < 0 for v in changes),
        "span": t - long[0][0],
        "skew": imbalance,
        "flow_2s": ofi(short),
        "flow_5s": ofi(long),
        "quotes": len(short),
        "prints": len(observed),
        "shares": sum(x[4] for x in observed),
    }


def classify(z, k=Threshold()):
    if not z:
        return
    b = z["bid"]
    h = z["high"]
    if z["turnover"] < k.turnover or 100 * (h - z["low"]) < k.swing_pct * b:
        return
    trend = (
        100 * (z["close"] - z["first"]) >= k.trend_pct * b
        and z["close"] >= z["prior_high"]
        and min(z["rising"], z["raised"]) >= k.votes
    )
    if trend and 0 < b - h <= k.extension and z["bid_move"] < 0 and z["bid_up"] > 0:
        return "retest"
    if (
        trend
        and z["rising"] == z["raised"] == 5
        and 0 <= h - b <= 1
        and z["bid_up"] == z["bid_down"] == 0
        and z["span"] >= 4 * S
        and z["flow_5s"] > 0
    ):
        return "shelf"
    if (
        z["recovery"]
        and 2 <= b - h <= k.extension
        and z["bid_move"] >= 2
        and z["bid_up"] > z["bid_down"]
        and z["flow_2s"] > 0
        and z["skew"] <= -k.skew
    ):
        return "absorption"


def candles(history):
    # A minimum 30 s of published, consecutive bars. Work in cents and shares.
    if len(history) != 6:
        return ()
    if any(
        not (v[0] <= v[1] and v[2] > 0 and 0 < v[6] <= v[4] <= v[5]) for v in history
    ):
        return ()
    if any(
        v[0] != u[0] + 5 * M or v[3] != u[3] for u, v in itertools.pairwise(history)
    ):
        return ()
    close, high, low, vol = ([row[j] for row in history] for j in (4, 5, 6, 2))
    if 100 * (max(high) - min(low)) < 3 * close[-1]:
        return ()
    if close[-1] * vol[-1] < 2_000_000:
        return ()
    up = close[-1] > close[-2] > close[-3]
    down = close[-1] < close[-2] < close[-3]
    drive = (
        up
        and close[-3] > close[-4]
        and vol[-1] > vol[-2] > vol[-3]
        and high[-1] >= max(high[:-1])
        and close[-1] >= high[-1] - 1
        and 100 * (close[-1] - close[-4]) >= 3 * close[-1]
    )
    turn = (
        up
        and close[-3] > close[-4]
        and low[-1] > low[-2] > low[-3]
        and low[-3] < min(low[:-3])
        and vol[-3] >= max(vol)
        and vol[-1] > vol[-2]
        and close[-1] >= min(high[-2:]) - 2
    )
    flush = (
        down
        and low[-1] < low[-2] <= low[-3]
        and low[-1] < min(low[:-1])
        and vol[-1] >= max(vol[-4:])
        and vol[-1] > vol[-2]
        and close[-1] - low[-1] >= 1
    )
    if not (drive or flush or turn):
        return ()
    return drive, turn, flush, high, low, vol, close


def detect(t, q, j, ctx):
    drive, turn, flush, high, low, _vol, close = ctx
    b, a, bs, az = q[j][4:8]
    if not _valid(q[j]) or min(bs, az) < 100:
        return ()
    # Compare snapshots at least 50 ms apart. A batched callback is one observation.
    snap = [q[j]]
    for i in range(j - 1, -1, -1):
        if (
            q[i][0] < t - 6 * M
            or q[i + 1][0] - q[i][0] > 2 * M
            or q[i][2:4] != q[j][2:4]
        ):
            break
        if snap[-1][0] - q[i][0] >= 50_000:
            if not _valid(q[i]) or (i and q[i - 1][0] == q[i][0]):
                break
            snap.append(q[i])
    if len(snap) < 3:
        return ()
    snap.reverse()
    prior = snap[:-1]
    bids = [x[4] for x in prior]
    if t - prior[-1][0] > M:
        return ()
    last = prior[-1]
    min(bids)
    hi = max(bids)
    result = []
    if drive and b > last[4] and b >= max(high):
        peak = max(range(len(bids)), key=bids.__getitem__)
        low_after = min(bids[peak:])
        if (
            hi > b
            and hi - low_after >= 2
            and low_after >= max(high) - 1
            and 2 * (b - low_after) >= hi - low_after
        ):
            result.append("drive")
    if (
        turn
        and b > last[4]
        and b >= hi
        and b >= max(high)
        and hi > last[4] >= min(close[-2:])
    ):
        result.append("turn")
    if (
        flush
        and floor(low[-1]) <= b <= ceil(low[-1]) + 1
        and min(bids) <= b
        and hi >= b + 1
        and bs <= az
        and last[5] - last[4] > 1
        and a <= last[5]
    ):
        result.append("flush")
    return result


def tail(bars, t, n=12):
    k = bisect_left(bars, t, key=lambda b: b[1])
    if k < n:
        return []
    z = bars[k - n : k]
    if t - z[-1][0] > 7 * M:
        return []
    if not all(
        b[3] == z[0][3]
        and b[0] == z[0][0] + 5 * M * i
        and b[0] <= b[1] < t
        and 0 < b[6] <= b[4] <= b[5]
        and b[2] > 0
        for i, b in enumerate(z)
    ):
        return []
    return z


def strength(t, q, j, h, trades, events, cid, peers):
    z = tail(h, t)
    if not z:
        return
    b, _a, bs, az = q[j][4:8]
    # Compare the preceding half-minute with the latest six published bars.
    v = [u[2] for u in z]
    p = [u[4] for u in z]
    turnover = [round(vv * pp) for vv, pp in zip(v, p)]
    money = sum(turnover[-6:])
    if money < 10 * 200000:
        return
    k = bisect_right(events, t, key=lambda e: e.at)
    recent = events[bisect_left(events, t - 10 * M, 0, k, key=lambda e: e.at) : k]
    if any(e.at == y.at for e, y in itertools.pairwise(recent)):
        return
    approved = [
        e for e in recent if e.selected and e.scanner and e.quote and e.contract == cid
    ]
    if not approved:
        return
    st = bisect_right(trades, t - 2 * M, key=lambda w: w[0])
    en = bisect_right(trades, t, key=lambda w: w[0])
    prints = [
        u for u in trades[st:en] if u[2] == q[j][2] and u[6] and u[7] and u[1] <= u[0]
    ]
    # Book quality is strictly bounded by available information.
    l = bisect_left(q, t - 5 * M, 0, j + 1, key=lambda u: u[0])
    hist = q[l : j + 1]
    if len(hist) < 3:
        return
    good = [
        y
        for y in hist
        if y[8]
        and 0 <= y[0] - y[1] <= 2 * M
        and y[4] > 0
        and y[5] - y[4] == 1
        and min(y[6:8]) >= 20
        and y[2:4] == q[j][2:4]
    ]
    if not good:
        return
    depth = min(bs, az)
    previous = [
        (sum(int(y[2] * y[4]) for y in x), x[-1][4] / x[0][4] - 1)
        for c, bars in peers.items()
        if c != cid and (x := tail(bars, t, 6))
    ]
    strength = p[-1] / p[-6] - 1
    return {
        "b": b,
        "depth": depth,
        "bs": bs,
        "az": az,
        "age": t - q[j][0],
        "count": len(approved),
        "bad": len(recent) - len(approved),
        "fresh": t - approved[-1].at,
        "history": approved[-1].at - approved[0].at,
        "prints": len(prints),
        "lots": sum(u[4] for u in prints),
        "money": money,
        "prior": sum(turnover[:6]),
        "slope": p[-1] - p[-6],
        "rise": b - p[-6],
        "minute": b - p[0],
        "green": sum(p[i] > p[i - 1] for i in range(7, 12)),
        "red": sum(p[i] < p[i - 1] for i in range(7, 12)),
        "ascending": p[-1] > p[-2] > p[-3],
        "accel": turnover[-1] > turnover[-2] > turnover[-3],
        "faster": sum(turnover[-3:]) > sum(turnover[-6:-3]),
        "hi": max(y[5] for y in z[:-1]),
        "lo": min(y[6] for y in z[-6:]),
        "last": p[-1],
        "avg": money / sum(v[-6:]),
        "lead": all(strength > x[1] for x in previous),
        "dominant": all(money > x[0] for x in previous),
        "peers": len(previous),
        "q": len(hist),
        "valid": len(good),
        "held": sum(y[4] >= p[-1] for y in good),
        "supported": sum(y[6] >= y[7] for y in good),
        "top": max(y[4] for y in good),
        "bottom": min(y[4] for y in good),
        "lift": b - good[0][4],
    }


def level(f):
    b = f["b"]
    # A repeated bid move must cover one cent of spread, two cents of
    # buy allowance, adverse sell slippage and both commissions.
    repeat = b + floor(f["rise"])
    return (
        f["lead"]
        and f["peers"] >= 2
        and f["count"] >= 5
        and f["count"] > f["bad"]
        and f["green"] == 5
        and f["money"] >= 200000 * 100
        and f["money"] > f["prior"]
        and min(f["rise"], f["minute"]) * 20 >= b
        and net100(1, b + 3, repeat - adverse(repeat, 1)) > 0
    )


def enter(f):
    b = f["b"]
    return (
        level(f)
        and f["depth"] >= 100
        and f["valid"] >= 100
        and 2 * f["valid"] >= f["q"]
        and b + 1 <= f["last"]
        and b > f["avg"]
        and f["lift"] >= 2
        and f["top"] - b >= 2
    )


def active_windows(events, contract, start, end):
    # Schedule each 50 ms observation only from earlier selections. Superseded
    # selections may schedule extra ticks but are rejected inside the stream.
    times = set()
    for e in events:
        if e.contract != contract or not (e.selected and e.scanner and e.quote):
            continue
        first = max(start, e.at)
        times.update(
            range(first + (-first) % 50_000, min(end, e.at + 2 * M + 1), 50_000)
        )
    return sorted(times)


def historical(
    index, seg, s, c, epoch, phase, start, end, q, bars, trades, peers, tight
):
    """Controls are separate from the paired research candidates."""
    events = index.rows.get((seg, s))
    if not events or not q or phase not in ("PRE", "RTH", "AH"):
        return
    ticks = active_windows(events, c, start, end)
    if not ticks:
        return
    watch = WatchRecovery(seg, epoch, s, c, start, end, phase=phase)
    hits = []
    for t, d, _ in feed(watch, (events, q, bars, trades), ticks):
        if d and d.first_guarded:
            hits.append((t, "recovery"))
        if t % (M // 2):
            continue
        j = bisect_right(q, t, key=lambda a: a[0]) - 1
        if not state_at(q, j, t) or index.state(seg, s, c, t) != "QUALIFIED":
            continue
        h = bisect_right(bars, t, key=lambda b: b[1])
        if h < 6:
            continue
        i = bisect_right(q, t - 10 * M, hi=j + 1, key=lambda a: a[0])
        u = bisect_right(trades, t - 2 * M, key=lambda a: a[0])
        v = bisect_right(trades, t, key=lambda a: a[0])
        rule = classify(
            evidence(t, q[max(0, i - 1) : j + 1], bars[h - 6 : h], trades[u:v])
        )
        if rule:
            hits.append((t, rule))
        f = strength(t, q, j, bars, trades, events, c, peers)
        if f and enter(f):
            hits.append((t, "leader_retrace"))
    for j, x in enumerate(q):
        t = x[0] + 250000
        if not start <= t < end or min(x[6:8]) < 100 or not state_at(q, j, t):
            continue
        if index.state(seg, s, c, t) != "QUALIFIED":
            continue
        h = bisect_right(bars, t, key=lambda a: a[1])
        if h < 6 or t - bars[h - 1][0] > 7 * M:
            continue
        ctx = candles(bars[h - 6 : h])
        if ctx:
            hits.extend((t, rule) for rule in detect(t, q, j, ctx))
    previous = -60 * M
    for t, rule in sorted(hits):
        if t - previous < 60 * M:
            continue
        previous = t
        j = bisect_right(q, t, key=lambda a: a[0]) - 1
        bs, az = q[j][6:8]
        if min(bs, az) >= 100 and bs + az >= 500:
            yield evaluate(q, t, rule, 4, tight=tight)
