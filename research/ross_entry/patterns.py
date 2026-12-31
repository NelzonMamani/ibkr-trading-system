"""Engine 2 predicates consume a single instrument and published evidence only."""

import itertools
from bisect import bisect_right

from .costs import adverse, breakeven, net100
from .selection import M, state_at

STEP = M // 2


def clean(x):
    return (
        x[8] is True
        and 0 < x[4] < x[5]
        and min(x[6:8]) > 0
        and 0 <= x[0] - x[1] <= 2 * M
    )


def setup(t, bars):
    if len(bars) != 6 or t - bars[-1][0] > 7 * M:
        return False
    if any(
        not (0 < z[6] <= z[4] <= z[5] and z[2] > 0 and z[0] <= z[1] <= t) for z in bars
    ):
        return False
    if any(
        x[0] + 5 * M != y[0] or x[1] >= y[1] or x[3] != y[3]
        for x, y in itertools.pairwise(bars)
    ):
        return False
    c = [z[4] for z in bars]
    v = [z[2] for z in bars]
    return (
        c[0] < c[1] < c[2] < c[3]
        and c[3] > c[5] > c[4] > c[0]
        and bars[-1][6] >= bars[-2][6]
        and v[3] > v[4] > v[5]
        and sum(z[4] * z[2] for z in bars) >= 200000 * 100
        and (max(z[5] for z in bars) - min(z[6] for z in bars)) * 20 >= c[5]
    )


def compressed(prev, now):
    if not clean(prev) or not clean(now) or prev[2:4] != now[2:4]:
        return False
    if not 250000 <= now[0] - prev[0] <= M or not 0 <= now[1] - prev[1] <= 2 * M:
        return False
    b, a, bq, aq = now[4:8]
    return (
        a - b == 1
        and b == prev[4]
        and a < prev[5]
        and bq >= prev[6]
        and min(bq, aq) >= 100
        and bq >= 2 * aq
        and 2 * aq <= prev[7]
    )


def fair(bid, ask, bars):
    # Require the observed earlier climb to be large enough to cover stressed costs if repeated.
    repeat = bid + int(bars[3][4] - bars[0][4])
    return (
        bars[-1][6] <= bid < ask <= bars[-1][4]
        and net100(1, ask + 2, repeat - adverse(repeat, 1)) > 0
    )


def decision(t, prev, now, bars):
    return (
        50000 <= t - now[0] <= 500000
        and 0 <= t - now[1] <= 2 * M
        and compressed(prev, now)
        and setup(t, bars)
        and fair(now[4], now[5], bars)
    )


def coverage(t, prev, now, bars):
    if not decision(t, prev, now, bars):
        return None
    bid, ask = now[4:6]
    limit = ask + 4
    # Preserve the previous offer and last published close as hard ceilings.
    if limit > min(prev[5], bars[-1][4]):
        return None
    # A repeat of three quarters of the pre-pullback impulse has to cover
    # fees at the worst allowed adjusted buy price and a stressed exit.
    drive = int(bars[3][4] - bars[0][4])
    hurdle = bid + 3 * drive // 4
    net = net100(1, limit, hurdle - adverse(hurdle, 2))
    if net <= 0:
        return None
    return {
        "drive_cents": drive,
        "hurdle_cents": hurdle,
        "margin_usd_per_share": net / 10000,
    }


def pooling(t, q, j):
    now = q[j]
    b, a, bq, aq = now[4:8]
    if not clean(now) or a - b != 1 or min(bq, aq) < 1000 or bq * 4 < 5 * aq:
        return
    if j < 3:
        return
    k = j
    while k > 0 and q[k][0] > t - 5 * M:
        x, y = q[k - 1], q[k]
        if (
            not clean(x)
            or x[2:5] != y[2:5]
            or not 0 < y[0] - x[0] <= 3 * M
            or not 0 <= y[1] - x[1] <= 3 * M
        ):
            return
        k -= 1
    settled = [q[i] for i in range(k, j) if q[i + 1][0] - q[i][0] >= 50000]
    if len(settled) < 3 or any(x[5] != a for x in settled) or settled[-1][6] >= bq:
        return
    if q[k][0] > t - 5 * M or bq <= q[k][6] or q[k][6] >= q[k][7]:
        return
    return q[k : j + 1]


def kind(t, window, bars):
    if len(bars) != 6 or t - bars[-1][0] > 7 * M:
        return
    if any(
        not (0 < z[6] <= z[4] <= z[5] and z[2] > 0 and z[0] <= z[1] <= t) for z in bars
    ):
        return
    if any(
        x[0] + 5 * M != y[0] or x[1] >= y[1] or x[3] != y[3]
        for x, y in itertools.pairwise(bars)
    ):
        return
    b, a, bq, _aq = window[-1][4:8]
    c = [z[4] for z in bars]
    v = [z[2] for z in bars]
    if (max(z[5] for z in bars) - min(z[6] for z in bars)) * 100 < 2 * b:
        return
    if not c[0] <= b <= c[-1] <= a:
        return
    if (
        v[-3] == max(v)
        and 10 * max(v[-2:]) <= v[-3]
        and c[-3] > c[-2] > c[-1]
        and c[-3] > c[0]
    ):
        return "fading_pullback"
    if (
        v[-2] == max(v)
        and 2 * v[-1] <= v[-2]
        and c[-2] == min(c)
        and c[-1] - c[-2] >= 2
        and 2 * window[0][6] <= bq
    ):
        return "flush_rebuild"


def pad(branch, current, prior):
    # Additional penny of headroom only when the offer has fallen by at
    # least the whole allowance or a large, stable queue is being depleted.
    b, a, bs, az = current[4:8]
    if a != b + 1 or min(bs, az) < 100:
        return 1
    if branch == "held_offer":
        return (
            3
            if b == prior[4]
            and prior[5] - a >= 3
            and az * 2 <= prior[7]
            and bs >= 2 * az
            else 2
        )
    if branch in ("fading_pullback", "flush_rebuild"):
        return (
            3
            if (
                prior[4:6] == current[4:6]
                and min(bs, az) >= 1000
                and bs > prior[6]
                and 5 * az <= 4 * prior[7]
                and 4 * bs >= 5 * az
            )
            else 2
        )
    raise ValueError("Unknown rule")


def branches(t, q, j, hist):
    now = q[j]
    prior = q[j - 1]
    if decision(t, prior, now, hist):
        return "held_offer", pad("held_offer", now, prior)
    window = pooling(t, q, j)
    if window:
        label = kind(t, window, hist)
        if label:
            return label, pad(label, now, window[0])
    return None


def wake_times(ts, received, wait):
    trigger = received + wait
    yield trigger
    # A new scanner state can complete the evidence after the book has settled.
    yield from ts[bisect_right(ts, trigger) : bisect_right(ts, received + 500000)]


def climax(v, t, mult=2):
    if len(v) != 6 or not 0 <= t - v[-1][0] <= 7 * M:
        return False
    if any(
        not (0 < r[6] <= r[4] <= r[5] and r[2] > 0 and r[0] <= r[1] <= t) for r in v
    ):
        return False
    if any(
        a[0] + 5 * M != b[0] or a[1] >= b[1] or a[3] != b[3]
        for a, b in itertools.pairwise(v)
    ):
        return False
    _, _, _, r, x, y = v
    span = x[5] - x[6]
    return bool(
        x[6] < min(z[6] for z in v[:-2])
        and x[2] >= max(z[2] for z in v)
        and x[2] * x[4] >= 10_000_000
        and span * 100 >= 3 * x[4]
        and x[4] > r[4]
        and (x[4] - x[6]) * 3 >= 2 * span
        and x[6] < y[6] <= y[4] <= y[5] <= x[5]
        and y[4] > x[4]
        and (y[5] - y[6]) * mult <= span
        and y[2] * mult <= x[2]
    )


def lift(q, j, t, y):
    if not state_at(q, j, t):
        return False
    x = q[j]
    if min(x[6], x[7]) < 100 or x[4] < y[4] or x[5] > y[5]:
        return False
    i = bisect_right(q, t - 500_000, key=lambda r: r[0]) - 1
    if i < 0:
        return False
    u = q[i]
    return bool(
        0 <= t - 500000 - u[0] <= M
        and u[8]
        and min(u[6:8]) > 0
        and 0 < u[4] < x[4]
        and x[5] <= u[5]
        and u[5] - u[4] >= 2
        and x[2:4] == u[2:4]
        and 0 <= u[0] - u[1] <= 2 * M
        and all(
            a[0] < b[0] <= a[0] + M and a[1] <= b[1] and a[2:4] == b[2:4]
            for a, b in zip(q[i:j], q[i + 1 : j + 1])
        )
    )


def weighted(rows, price, volume):
    return sum(x[price] * x[volume] for x in rows) / sum(x[volume] for x in rows)


def pullback(t, bars):
    """Look for a higher low and volume expansion on a second pullback."""
    if len(bars) != 12 or t - bars[-1][0] > 7 * M:
        return
    if any(
        x[2] <= 0 or not 0 < x[6] <= x[4] <= x[5] or not x[0] <= x[1] <= t for x in bars
    ):
        return
    if any(
        x[0] + 5 * M != y[0] or x[1] >= y[1] or x[3] != y[3]
        for x, y in itertools.pairwise(bars)
    ):
        return
    if sum(x[2] * x[4] for x in bars) < 10_000_000:
        return
    if bars[-1][4] >= bars[-2][4] or bars[-1][2] <= bars[-2][2]:
        return
    floor = min(x[6] for x in bars[:-2])
    if min(x[6] for x in bars[-2:]) <= floor:
        return
    return {
        "retreat": max(x[5] for x in bars[:6]) - floor,
        "low": floor,
        "higher_low": min(x[6] for x in bars[-2:]),
        "prior": bars[-2][4],
        "close": bars[-1][4],
        "bar30": weighted(bars[-6:], 4, 2),
        "bar60": weighted(bars, 4, 2),
        "bar_received": bars[-1][1],
    }


def reclaim(t, q, setup, tr, buffer=1):
    if not setup:
        return
    b, a, bs, az = q[4:8]
    if not q[8] or not 0 <= t - q[0] <= STEP or not 0 <= t - q[1] <= 2 * M:
        return
    if min(bs, az) < 100 or a - b != 1 or not 100 <= b < a <= 2000:
        return
    if setup["retreat"] * 10 < b or b < setup["prior"]:
        return
    if not setup["bar30"] + buffer <= b <= setup["bar60"] - buffer:
        return
    prints = [x for x in tr if t - 10 * M <= x[0] <= t and t - 10 * M <= x[1] <= x[0]]
    if len(prints) < 3 or t - prints[-1][0] > STEP:
        return
    if any(not x[7] or x[2] != q[2] or x[3] <= 0 or x[4] <= 0 for x in prints):
        return
    if any(
        x[0] >= y[0] or x[1] > y[1] or x[5] >= y[5]
        for x, y in itertools.pairwise(prints)
    ):
        return
    recent = [x[3] for x in prints if x[0] >= t - 2 * M]
    if len(recent) < 3 or min(recent) < b or max(recent) < a:
        return
    shares = sum(x[4] for x in prints)
    v = weighted(prints, 3, 4)
    if shares < 10000 or v + buffer > b:
        return
    return dict(
        **setup,
        quote=q[0],
        bid=b,
        ask=a,
        tape10=v,
        updates=len(prints),
        shares=shares,
        latest_trade=prints[-1][0],
        recent=recent,
    )


def restored(index, seg, s, c, u):
    """A recovery must follow a quote rejection on the same still-fresh selection."""
    return (
        index.state(seg, s, c, u - 1) == "E1_QUOTE"
        and index.state(seg, s, c, u) == "QUALIFIED"
    )


def observe(t, quote, bars, trades):
    if not 100_000 <= t - quote[0] <= 500_000:
        return
    setup = pullback(t, bars)
    if setup is None or setup["higher_low"] <= setup["low"]:
        return
    return reclaim(t, quote, setup, trades, buffer=1)


def renewed_depth(t, anchor, book, bars, minimum=1000):
    """Inputs contain the latest observed quote and the two latest published bars."""
    a = anchor["details"]
    if not anchor["t"] < t <= anchor["t"] + 7 * M or len(bars) != 2:
        return False
    prev, last = bars
    if not (
        prev[1] == a["bar_received"]
        and prev[0] + 5 * M == last[0]
        and prev[3] == last[3]
        and prev[1] < last[1] <= t
        and last[0] <= last[1]
        and t - last[0] <= 7 * M
        and last[2] > 0
    ):
        return False
    u, src, _, _, bid, ask, bs, az, ok, _ = book
    return (
        ok
        and last[1] <= u <= t <= u + M // 2
        and 0 <= t - src <= 2 * M
        and ask == a["ask"]
        and bid == a["bid"]
        and ask - bid == 1
        and a["higher_low"] < last[6] <= last[4] <= last[5]
        and last[4] >= bid > prev[4]
        and bs >= az >= minimum
    )


def frame(t, rows):
    if len(rows) != 6 or t - rows[-1][0] > 7 * M:
        return False
    if any(
        not (v[0] <= v[1] <= t and v[2] > 0 and 0 < v[6] <= v[4] <= v[5]) for v in rows
    ):
        return False
    return all(
        x[0] + 5 * M == y[0] and x[1] < y[1] and x[3] == y[3]
        for x, y in itertools.pairwise(rows)
    )


def recent(t, x, prints):
    if len(prints) < 2 or not t - 500000 <= prints[-1][0] <= t:
        return 0
    if any(
        not (
            p[7]
            and 0 <= p[0] - p[1] <= 2 * M
            and t - 3 * M <= p[0] <= t
            and p[2] == x[2]
            and p[4] > 0
            and p[3] > 0
        )
        for p in prints
    ):
        return 0
    if any(
        a[0] >= b[0] or a[1] >= b[1] or a[5] >= b[5]
        for a, b in itertools.pairwise(prints)
    ):
        return 0
    if prints[-1][3] < x[4]:
        return 0
    # One aggregate callback is usable when its increase in cumulative volume agrees.
    if any(b[5] - a[5] != b[4] for a, b in itertools.pairwise(prints)):
        return 0
    return sum(p[4] for p in prints[1:] if p[0] >= t - 2 * M)


def start(t, x, bars, volume):
    b, _a, bq, aq = x[4:8]
    if min(bq, aq) < 1000 or bq >= aq or not frame(t, bars):
        return False
    hi = max(v[5] for v in bars)
    lo = min(v[6] for v in bars)
    return (
        0 < b - hi <= 2
        and hi - lo <= 2
        and bars[-1][4] >= hi - 1
        and volume >= max(aq, sum(v[2] for v in bars[-3:]))
    )


def confirm(t, x, bars, volume, watch):
    start_at, first = watch
    if not (
        5 * M <= t - start_at <= 20 * M
        and x[2:4] == first[2:4]
        and x[4:6] == first[4:6]
    ):
        return False
    if not frame(t, bars):
        return False
    b, a, bq, aq = x[4:8]
    if not (
        min(bq, aq) >= 1000 and bq > first[6] and aq < first[7] and 4 * bq >= 5 * aq
    ):
        return False
    if 2 * volume < aq:
        return False
    post = [v for v in bars if v[1] > start_at]
    if len(post) < 2:
        return False
    burst = post[0]
    later = post[1:]
    return (
        burst[4] >= b
        and burst[5] >= b
        and burst[2] >= sum(v[2] for v in bars[: -len(post)])
        and all(v[6] >= b and v[5] <= a and v[2] * 2 <= burst[2] for v in later)
    )


def room(s, rows):
    rise = breakeven(s, 4)
    floor = s.bid + rise if rise is not None else None
    # Require a continuous minute of completed bars on the same request.
    if floor is None or len(rows) != 12:
        return floor, None
    if any(
        not (v[0] <= v[1] <= s.now and v[2] > 0 and 0 < v[6] <= v[4] <= v[5])
        for v in rows
    ):
        return floor, None
    if s.now - rows[-1][0] > 7 * M:
        return floor, None
    if any(
        a[3] != b[3] or b[0] - a[0] != 5 * M or a[1] >= b[1]
        for a, b in itertools.pairwise(rows)
    ):
        return floor, None
    return floor, round(max(v[5] for v in rows) - min(v[6] for v in rows), 6)
