"""Replay published events for a single contract, epoch and market session."""

import itertools
from bisect import bisect_right
from dataclasses import dataclass

from . import patterns as rules
from .costs import CASH, breakeven, budget, mark_at, offer
from .selection import M, Selection, persistence, state_at


@dataclass(frozen=True)
class Observation:
    at: int
    rule: str
    bid: int
    ask: int
    rise: int
    required: int
    allowance: int
    shares: int
    reserve_cents: int
    reason: str


def evaluate(q, t, rule, maximum, *, tight=False):
    """Evaluate cost cover at the current book, with zero size on abstention."""
    j = bisect_right(q, t, key=lambda row: row[0]) - 1
    mark = mark_at(q, j, t)
    rise, _, _ = persistence(q, t, tight=tight)
    cap = budget(mark, rise, maximum)
    required = breakeven(mark, maximum)
    plan = offer(mark, CASH, cap, 2) if cap else None
    return Observation(
        t,
        rule,
        mark.bid,
        mark.ask,
        rise,
        required,
        cap,
        plan[0] if plan else 0,
        plan[-1] if plan else 0,
        "COVERED" if cap else "INSUFFICIENT_RISE",
    )


def ordered(rows, column):
    return all(a[column] <= b[column] for a, b in itertools.pairwise(rows))


def scan(
    index: Selection,
    segment,
    symbol,
    contract,
    phase,
    begin,
    end,
    q,
    bars,
    trades,
    *,
    tight=False,
):
    """Yield independent observations. Only paired() releases a research candidate."""
    if phase not in ("PRE", "RTH", "AH") or begin >= end:
        return
    if not q or not (events := index.rows.get((segment, symbol))):
        return
    if not ordered(q, 0) or not ordered(bars, 1) or not ordered(trades, 0):
        raise ValueError("input must be sorted by receipt")

    def state(t):
        return index.state(segment, symbol, contract, t)

    scanner = {e.at for e in events if begin <= e.at < end}
    restored = {
        u + 50000
        for u in scanner
        if rules.restored(index, segment, symbol, contract, u)
    }
    # Schedule callbacks without reading future prices or outcomes.
    times = (
        scanner
        | restored
        | {v[0] + 100000 for v in q}
        | {v[1] for v in bars}
        | {v[0] for v in trades}
    )
    times.update(t + 5 * M for t in scanner)
    times.update(v[0] + 400000 for v in q)
    watch = anchor = None
    announced = False
    last_branch = -1
    for t in sorted(times):
        if not begin <= t < end:
            continue
        if watch and t > watch[0] + 20 * M:
            watch = None
        if anchor and t > anchor["t"] + 7 * M:
            anchor = None
        status = state(t)
        if status != "QUALIFIED":
            if status != "NO_RECENT":
                watch = anchor = None
            continue
        j = bisect_right(q, t, key=lambda x: x[0]) - 1
        if not state_at(q, j, t):
            continue
        now = q[j]
        age = t - now[0]
        if age < 100000:
            continue
        h = bisect_right(bars, t, key=lambda x: x[1])
        recent = bars[max(0, h - 12) : h]
        six = recent[-6:]
        if age == 400000 and rules.climax(six, t) and rules.lift(q, j, t, six[-1]):
            yield evaluate(q, t, "inside_lift", 1, tight=tight)
        if (
            j
            and j != last_branch
            and (age == 100000 or t in scanner)
            and (j == 1 or q[j - 2][0] != q[j - 1][0])
        ):
            choice = rules.branches(t, q, j, six)
            if choice:
                last_branch = j
                label, pad = choice
                if (
                    label == "held_offer"
                    and age == 100000
                    and rules.coverage(t, q[j - 1], now, six)
                ):
                    label, pad = "covered_offer", 4
                yield evaluate(q, t, label, pad, tight=tight)
        if t in restored and not any(t - 50000 < u <= t for u in scanner):
            a = bisect_right(trades, t - 10 * M - 1, key=lambda x: x[0])
            b = bisect_right(trades, t, key=lambda x: x[0])
            evidence = rules.observe(t, now, recent, trades[a:b])
            if evidence:
                anchor = {"t": t, "details": evidence, "stream": now[2:4]}
                yield evaluate(q, t, "restored_low", 1, tight=tight)
        if anchor and anchor["stream"] != now[2:4]:
            anchor = None
        if (
            anchor
            and age == 100000
            and now[0] > anchor["t"]
            and rules.renewed_depth(t, anchor, now, recent[-2:])
        ):
            yield evaluate(q, t, "renewed_depth", 2, tight=tight)
            anchor = None
        if t not in scanner and watch is None:
            continue
        a = bisect_right(trades, t - 3 * M - 1, key=lambda x: x[0])
        b = bisect_right(trades, t, key=lambda x: x[0])
        volume = rules.recent(t, now, trades[a:b])
        if watch and now[2:4] != watch[1][2:4]:
            watch = None
        if watch and rules.confirm(t, now, six, volume, watch):
            mark = mark_at(q, j, t)
            floor, span = rules.room(mark, recent)
            if floor is not None and span is not None and span >= floor - mark.bid:
                yield evaluate(q, t, "pressure_range", 4, tight=tight)
                watch = None
            elif not announced:
                yield Observation(
                    t,
                    "pressure",
                    mark.bid,
                    mark.ask,
                    persistence(q, t, tight=tight)[0],
                    None if floor is None else floor - mark.bid,
                    0,
                    0,
                    0,
                    "INSUFFICIENT_BAR_RANGE",
                )
                announced = True
        if t in scanner and rules.start(t, now, six, volume):
            watch = (t, now)
            announced = False


def paired(observations):
    """One instrument at a time. Evidence only, with no brokerage side effects."""
    previous = busy = -1
    for item in observations:
        if item.at < previous:
            raise ValueError("out of order evidence")
        previous = item.at
        if item.rule not in ("covered_offer", "renewed_depth", "pressure_range"):
            continue
        if item.reason != "COVERED" or not item.shares or item.at < busy:
            continue
        busy = item.at + 60 * M
        yield item
