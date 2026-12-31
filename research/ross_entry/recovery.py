"""Causal recovery signals, without a replay ledger or any order interface."""

import itertools
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass, replace
from math import ceil, floor
from types import SimpleNamespace

from .costs import adverse, net100
from .costs import offer as _plan

S = 1_000_000
HALF = S // 2
LEAD = S // 4
FAST = S // 10


@dataclass(frozen=True, slots=True)
class Signal:
    t: int
    symbol: str
    contract: int
    rules: tuple[str, ...]
    bid: int
    bs: int
    az: int
    quote_us: int
    stop: int
    drop: int
    bid_gain: int
    relief: int
    wide: int
    tight: int
    recovery: bool
    candle: bool
    warning_width: int
    pullback: bool
    execution_allowed: bool = False

    @property
    def warning(self):
        return self.warning_width > 0

    @property
    def before_quote(self):
        return self.warning and self.t - LEAD < self.quote_us

    def allowance(self, extra):
        if extra not in (0, 1):
            raise ValueError("Expected modeled or one-cent stress costs")
        return min(2, adverse(self.bid + 1, extra))


def _valid(r):
    return r[8] and 0 < r[4] < r[5] and min(r[6:8]) > 0 and 0 <= r[0] - r[1] <= 2 * S


def _link(a, b, limit=S):
    return (
        0 < b[0] - a[0] <= limit
        and a[1] <= b[1]
        and a[2:4] == b[2:4]
        and (limit != S or b[1] - a[1] <= 2 * S)
        and _valid(a)
        and _valid(b)
    )


def _warning(t, q):
    """Only the already received prefix can affect the reconstructed warning."""
    j = bisect_right(q, t, key=lambda x: x[0]) - 1
    if j < 0:
        return 0
    y = q[j]
    b, a = y[4:6]
    if not (
        _valid(y)
        and t - y[0] <= HALF
        and t - y[1] <= 2 * S
        and 100 <= b < a <= 2000
        and min(y[6:8]) >= 20
    ):
        return 0
    peak = bottom = hi = lo = b
    low_mid = b + a
    first = last = None
    for i in range(j, -1, -1):
        x = q[i]
        if (i and q[i - 1][0] == x[0]) or x[0] < t - 5 * S:
            break
        lo = min(lo, x[4])
        hi = max(hi, x[4])
        if x[4] - lo > peak - bottom:
            peak, bottom = x[4], lo
        if x[0] >= t - 2 * S:
            low_mid = min(low_mid, x[4] + x[5])
            if x[5] - x[4] >= 2 and min(x[6:8]) >= 20:
                if last is None:
                    last = x[0]
                first = x[0]
        if i and not _link(q[i - 1], x):
            break
    if last is None or last - first < 50_000 or 100 * (hi - lo) < b:
        return 0
    recovered = peak - bottom >= 2 and 3 * (b - bottom) >= peak - bottom
    return a - b if recovered or b + a - low_mid >= 4 else 0


def _bars(t, bars, bid, prints):
    if len(bars) < 6 or t - bars[-1][0] > 7 * S:
        return ()
    j = len(bars) - 1
    while j >= 0:
        tm, pub, v, sid, c, h, l = bars[j]
        if not (tm <= pub <= t and v > 0 and 0 < l <= c <= h):
            break
        if j + 1 < len(bars) and (
            tm + 5 * S != bars[j + 1][0] or sid != bars[j + 1][3]
        ):
            break
        j -= 1
    seq = bars[j + 1 :]
    if len(seq) < 6:
        return ()
    last = seq[-1][2]
    if prints < 3 and (last <= seq[-2][2] or bid * last < 2_000_000):
        return ()
    swing = floor(max(x[5] for x in seq[-6:])) - ceil(min(x[6] for x in seq[-6:]))
    return seq if 100 * swing >= 2 * bid else ()


def _spread(t, q, n):
    """Measure prior widths on ten equal clock anchors, independent of tick rate."""
    j = len(q) - 1
    while j and q[j][0] > t - 5 * S and _link(q[j - 1], q[j], 2 * S):
        j -= 1
    last = None
    tight = wide = 0
    for now in range(t - 5 * S, t, HALF):
        while j + 1 < len(q) and q[j + 1][0] <= now:
            j += 1
        r = q[j]
        if not 0 <= now - r[0] <= HALF or now - r[1] > 2 * S or min(r[6:8]) < n:
            continue
        if r[5] - r[4] == 1:
            tight += 1
        else:
            wide += 1
            last = r
    if tight > 1 or wide < 2 or t - last[0] > 2 * S:
        return None
    gain = q[-1][4] - last[4]
    relief = last[5] - q[-1][5]
    if min(gain, relief) < 0 or not (relief or gain >= adverse(q[-1][5], 1)):
        return None
    return gain, relief, wide, tight


def _fall(t, q):
    # Retain one predecessor at the ten-second edge for last price change only.
    i = len(q) - 1
    while i:
        if q[i - 1][0] == q[i][0]:
            i += 1
            break
        if q[i][0] <= t - 10 * S or not _link(q[i - 1], q[i]):
            break
        i -= 1
    window = q[i:]
    bids = [r[4] for r in window if r[0] >= t - 10 * S]
    b = bids[-1]
    high = peak = trough = bids[0]
    for price in bids:
        high = max(high, price)
        if high - price >= peak - trough:
            peak, trough = high, price
    recent_low = min((r for r in window if r[0] >= t - S), key=lambda r: r[4])
    lift = b > recent_low[4] and 2 * b + 1 > recent_low[4] + recent_low[5]
    rising = b > next((r[4] for r in reversed(window) if r[4] != b), b)
    drop = peak - trough
    paid = (
        lift
        and rising
        and drop >= 2
        and 2 * (b - trough) >= drop
        and b < 1000
        and net100(1, trough + 3, b - adverse(b, 1)) > 0
    )
    return drop, paid


def _candle(seq, b, depth, low, delta, up, down):
    old = seq[:-2]
    trough = min(low, seq[-2][6], seq[-1][6])
    top = floor(max(x[5] for x in old))
    if not (top > b > trough and 100 * (top - trough) >= 2 * b):
        return False
    settled = min(x[4] for x in old)
    support = min(x[6] for x in old)
    unit = 1 + adverse(b + 1, 1)
    reclaim = trough < settled <= b and up > 0 and b > low and delta >= unit
    sweep = trough < support <= b and up >= down > 0 and delta >= 0 and b - low >= unit
    if not (reclaim or sweep):
        return False
    proj = _plan(
        SimpleNamespace(ask=b + 1, bid_qty=depth, ask_qty=depth, low=low - 1),
        10099,
        2,
        1,
    )
    if not proj:
        return False
    n, cap, stop, _, _ = proj
    goal = 3 * cap - 2 * stop
    return net100(n, cap, goal - adverse(goal, 1)) > 0


def _confirm(t, q, bars, trades):
    latest = q[-1]
    b, a, bs, az = latest[4:8]
    if bs >= az or not _valid(latest):
        return None
    prints = sum(
        1 for x in trades if x[0] > t - 2 * S and x[2] == latest[2] and x[6] and x[7]
    )
    seq = _bars(t, bars, b, prints)
    if not seq:
        return None
    i = len(q) - 1
    while (
        i
        and q[i - 1][0] >= t - 10 * S
        and _link(q[i - 1], q[i])
        and (i < 2 or q[i - 2][0] != q[i - 1][0])
    ):
        i -= 1
    low = min(x[4] for x in q[i:])
    short = [x[4] for x in q[i:] if x[0] >= t - 2 * S]
    up = sum(y > x for x, y in itertools.pairwise(short))
    down = sum(y < x for x, y in itertools.pairwise(short))
    if not up + down:
        return None
    plan = _plan(
        SimpleNamespace(ask=a, bid_qty=bs, ask_qty=bs, low=low - 1), 10099, 1, 0
    )
    if not plan:
        return None
    spread = _spread(t, q, plan[0])
    if not spread:
        return None
    drop, recovery = _fall(t, q)
    candle = _candle(seq, b, bs, low, b - short[0], up, down)
    if not recovery and not candle:
        return None
    return low - 1, drop, *spread, recovery, candle


class Stream:
    """One normalized channel. Deliver same-time observations before each clock tick.

    Each channel must arrive in nondecreasing receipt order. Input received after
    an already evaluated timestamp is rejected. Feed selection replacements and
    rejections as well as valid selections. Keep a separate stream per contract.
    """

    def __init__(
        self,
        segment,
        epoch,
        symbol,
        contract,
        start_us,
        end_us,
        *,
        prior_both_us=None,
        session_ok=None,
    ):
        if not segment or not symbol or contract <= 0 or not 0 < start_us < end_us:
            raise ValueError("Invalid channel")
        if prior_both_us is not None and prior_both_us >= start_us:
            raise ValueError("Invalid prior signal")
        self.segment, self.epoch, self.symbol, self.contract = (
            segment,
            epoch,
            symbol,
            contract,
        )
        self.start, self.end = start_us, end_us
        self._session_ok = session_ok
        self.last_both = prior_both_us
        self._seen = {}
        self._clock = -1
        self._quotes = deque()
        self._bars = deque(maxlen=12)
        self._trades = deque()
        self._selection = deque()
        self.qualified = self.timer = False
        self.observation = None

    def _check(self, channel, t):
        if type(t) is not int or t <= self._clock or t < self._seen.get(channel, -1):
            raise ValueError("Late or invalid input")
        self._seen[channel] = t

    def on_selection(self, event):
        if (event.segment, event.symbol) != (self.segment, self.symbol):
            raise ValueError("Wrong selection channel")
        self._check("selection", event.at)
        qualified = (
            event.contract == self.contract
            and event.selected is True
            and event.scanner is True
            and event.quote is True
        )
        self._selection.append((event.at, qualified))
        while self._selection[0][0] < event.at - 3 * S:
            self._selection.popleft()

    def on_quote(self, row):
        self._check("quote", row[0])
        self._quotes.append(tuple(row))
        while self._quotes[0][0] < row[0] - 12 * S:
            self._quotes.popleft()

    def on_bar(self, row):
        self._check("bar", row[1])
        self._bars.append(tuple(row))

    def on_trade(self, row):
        self._check("trade", row[0])
        self._trades.append(tuple(row))
        while self._trades[0][0] <= row[0] - 2 * S:
            self._trades.popleft()

    def _eligible(self, t):
        if t < self.start:
            return False
        stamp = None
        for at, ok in reversed(self._selection):
            if at > t:
                continue
            if stamp is not None:
                return stamp != at
            if not ok or t - at > 2 * S:
                return False
            stamp = at
        return stamp is not None

    def at(self, t):
        if (
            type(t) is not int
            or not self.start <= t < self.end
            or t <= self._clock
            or t < max(self._seen.values(), default=-1)
            or (t % FAST and t % LEAD)
        ):
            raise ValueError("Invalid, repeated, or out-of-order clock tick")
        self._clock = t
        self.qualified = self._eligible(t)
        self.timer = False
        self.observation = None
        if not self.qualified or not self._quotes:
            return None
        y = self._quotes[-1]
        b, a, bs, az = y[4:8]
        if not (
            y[8]
            and a - b == 1
            and 100 <= b < a <= 2000
            and min(bs, az) >= 20
            and t - y[0] <= HALF
            and 0 <= t - y[1] <= 2 * S
        ):
            return None
        if len(self._quotes) > 1 and self._quotes[-2][0] == y[0]:
            return None
        if self._session_ok is not None and not self._session_ok(t):
            return None
        self.timer = True
        if bs >= az:
            return None
        q = list(self._quotes)
        parts = _confirm(t, q, list(self._bars), self._trades)
        if not parts:
            return None
        prior = t - LEAD
        width = _warning(prior, q) if self._eligible(prior) else 0
        drop = parts[1] >= 1 + adverse(a, 1) + adverse(b, 1)
        if not (drop or width):
            return None
        rules = []
        if not t % HALF:
            if width:
                rules.append("warning")
            if drop:
                rules.append("pullback")
        if drop and width and not t % FAST:
            if self.last_both is None or t - self.last_both > HALF:
                rules.append("fast")
            self.last_both = t
        self.observation = Signal(
            t,
            self.symbol,
            self.contract,
            tuple(rules),
            b,
            bs,
            az,
            y[0],
            *parts,
            width,
            drop,
        )
        return self.observation if rules else None


@dataclass(frozen=True, slots=True)
class Decision:
    signal: object
    prior_quote_us: int | None
    selection_us: int
    selected_before_warning: bool
    no_chase: bool
    first_alert: bool
    first_guarded: bool
    allowance_cents: int
    execution_allowed: bool = False


class Recovery(Stream):
    """One epoch and contract. State includes rejects and competing candidate updates.

    Each receipt channel is chronological. This emits evidence only, never an order.
    Feed all receipts through a tick before calling evaluate. The extra cent is
    reserved for a repeatable scanner selection and an improving or held book.
    """

    def __init__(
        self, *args, phase, prior_alert_us=None, prior_guarded_us=None, **kwargs
    ):
        if phase not in ("RTH", "PRE", "AH"):
            raise ValueError("Missing or closed session")
        super().__init__(
            *args, session_ok=lambda t: self.start <= t < self.end, **kwargs
        )
        for prev in (prior_alert_us, prior_guarded_us):
            if prev is not None and (type(prev) is not int or prev >= self.start):
                raise ValueError("Invalid history")
        self.last_alert = prior_alert_us
        self.last_guarded = prior_guarded_us

    def _anchor(self, t):
        # Do not accept a reset or a tied, invalid or stale timestamp as continuity.
        q = self._quotes
        prior = t - LEAD
        j = len(q) - 1
        while j >= 0 and q[j][0] > prior:
            if not j or not _link(q[j - 1], q[j]):
                return None
            j -= 1
        if j < 0:
            return None
        y = q[j]
        if (
            not _valid(y)
            or (j and q[j - 1][0] == y[0])
            or min(y[6:8]) < 20
            or prior - y[0] > HALF
            or not 0 <= prior - y[1] <= 2 * S
        ):
            return None
        return y

    def _selected_through(self, t):
        # Reject a temporary disqualification between the warning and the alert.
        if not self._eligible(t - LEAD):
            return False
        last = None
        for ts, ok in reversed(self._selection):
            if not ok or last == ts or (last is not None and last - ts > 2 * S):
                return False
            if ts <= t - LEAD:
                return True
            last = ts
        return False

    def at(self, t):
        return self.evaluate(t)

    def evaluate(self, t):
        super().at(t)
        x = self.observation
        if not x or t % FAST:
            return None
        y = self._anchor(t)
        held = self._selected_through(t)
        clean = bool(y and x.bid >= y[4] and x.bid + 1 <= y[5])
        good = held and clean and x.warning and x.pullback
        first = self.last_alert is None or t - self.last_alert > HALF
        guarded = good and (self.last_guarded is None or t - self.last_guarded > HALF)
        self.last_alert = t
        if good:
            self.last_guarded = t
        return Decision(
            x,
            None if not y else y[0],
            self._selection[-1][0],
            held,
            clean,
            first,
            guarded,
            2 if good else 1,
        )


@dataclass(frozen=True, slots=True)
class Watch:
    symbol: str
    contract: int
    time: int
    receipt: int
    bid: int
    ask: int
    execution_allowed: bool = False


class WatchRecovery(Recovery):
    """Clock ticks ending in 50 ms emit early alerts. Whole 100 ms ticks confirm.

    Missing the earlier alert disables the wider limit. This never backdates a
    decision. Each tick must come after any receipts with that timestamp.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.alerts = deque(maxlen=3)
        self.watch = None
        self.confirmed_watch = None

    def _alert(self, t):
        if not self._eligible(t) or not self._quotes:
            return None
        y = self._quotes[-1]
        if len(self._quotes) > 1 and self._quotes[-2][0] == y[0]:
            return None
        if not self._session_ok(t) or not _warning(t, self._quotes):
            return None
        return Watch(self.symbol, self.contract, t, y[0], y[4], y[5])

    def at(self, t):
        if (
            type(t) is not int
            or t % (FAST // 2)
            or not self.start <= t < self.end
            or t <= self._clock
            or t < max(self._seen.values(), default=-1)
        ):
            raise ValueError(
                "Expected an ordered 50 ms clock after all current receipts"
            )
        self.watch = self.confirmed_watch = None
        while self.alerts and self.alerts[0].time < t - LEAD:
            self.alerts.popleft()
        if t % FAST:
            self._clock = t
            self.observation = None
            self.timer = self.qualified = False
            self.watch = self._alert(t)
            if self.watch:
                self.alerts.append(self.watch)
            return None
        prior = self.last_guarded
        d = super().evaluate(t)
        if not d:
            return None
        if self.alerts and self.alerts[0].time == t - LEAD:
            self.confirmed_watch = self.alerts[0]
        if (
            not self.confirmed_watch
            or self.confirmed_watch.receipt != d.prior_quote_us
            or self.confirmed_watch.ask - self.confirmed_watch.bid
            != d.signal.warning_width
        ):
            self.last_guarded = prior
            return replace(d, first_guarded=False, allowance_cents=1)
        return d

    def evaluate(self, t):
        return self.at(t)


def feed(stream, inputs, times):
    offsets = [0] * 4
    callbacks = [stream.on_selection, stream.on_quote, stream.on_bar, stream.on_trade]
    for t in times:
        for k, seq in enumerate(inputs):
            j = offsets[k]
            while j < len(seq) and (seq[j].at if k == 0 else seq[j][int(k == 2)]) <= t:
                callbacks[k](seq[j])
                j += 1
            offsets[k] = j
        signal = stream.at(t)
        yield t, signal, offsets
