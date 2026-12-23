"""Read-only Ross Engine 2. One five-second TRADES subscription per contract.

The caller owns transport, serialization and connection lifetime. Only push()
belongs on the callback path. Keep the registry in a single replay worker.
"""
from collections import deque
from copy import copy
from datetime import datetime, timezone
from decimal import Decimal
from math import isfinite

UTC = timezone.utc


def _clock(value):
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("naive receipt")
    return at.astimezone(UTC)


def _iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def _valid(prices, volume):
    o, h, l, c = prices
    return (all(type(p) in (int, float) and 0 < p < 10**10 for p in prices)
            and l <= min(o, c) <= max(o, c) <= h
            and type(volume) in (int, float, Decimal) and isfinite(volume)
            and 0 <= volume < 10**15 and int(volume) == volume)


def _combine(rows):
    # The inactive half of a thinly traded interval contributes no prices.
    active = [r for r in rows if r[2]]
    if not active:
        return None
    return (rows[0][0], (active[0][1][0], max(r[1][1] for r in active),
                         min(r[1][2] for r in active), active[-1][1][3]),
            sum(r[2] for r in active))


def _reversal(level, floor, second, received):
    """A first-half high precedes every print in the second half.

    None as second means both extremes came from the first half, so
    high-before-low cannot be assumed. No evidence of short covering.
    """
    if second is None:
        status = "UNRESOLVED_FIRST_HALF_ORDER"
    else:
        _, (opening, high, low, close), volume = second
        if not volume or low >= floor:
            return None
        if close > floor:
            status = "RECLAIMED_ABOVE_HIGH" if close > level else "RECLAIMED_BASE"
        elif opening < floor < high:
            status = "RECLAIM_FAILED"
        elif high > floor:
            status = "BREACH_RECLAIM_UNRESOLVED"
        else:
            status = "BREACH_ONLY"
    return dict(status=status, reference_high=level, pullback_low=floor,
                evaluated_utc=received.isoformat(), execution_allowed=False)


def _retention(structure, micro, size, start, floor, red_high):
    """Freeze structural anchors before the red leg. Never synthesize a pivot.

    A candidate reset needs a confirmed higher low followed by a new high.
    Report the exact half separately because the policy distinguishes
    weakness at the boundary from a strictly deeper break.
    """
    from src.strategies.ross_momentum.policy_models import PivotConfirmationModelV2
    policy = PivotConfirmationModelV2()
    left, right = policy.pivot_left_bars, policy.pivot_right_bars
    end = start // size * size
    bars = [r for r in structure if r[0] < end]
    suffix = [r for r in micro if end <= r[0] < start]
    if (not bars or bars[-1][0] + size != end
            or [r[0] for r in micro if r[0] >= start] != list(range(start, micro[-1][0]+10, 10))
            or [r[0] for r in suffix] != list(range(end, start, 10))):
        return dict(status="MISSING_COVERAGE")
    lows = [b[1][2] for b in bars]
    pivots = []
    for i in range(len(bars) - right - 1, left - 1, -1):
        if all(lows[i] < lows[j] for j in range(i-left, i+right+1) if i != j):
            pivots.append(i)
            if len(pivots) == 2:
                break
    if len(pivots) < 2:
        return dict(status="MISSING_PIVOTS")
    i, prior = pivots
    if any(bars[j][0] - bars[j-1][0] != size for j in range(prior-left+1, len(bars))):
        return dict(status="MISSING_COVERAGE")
    if lows[i] <= lows[prior]:
        return dict(status="NO_HIGHER_LOW")
    confirmed = bars[i+right][0] + size
    previous_high = max(b[1][1] for b in bars[prior:i+right+1])
    expansion = bars[i+right+1:] + suffix
    base = lows[i]
    trace = dict(impulse_low=base, low_utc=_iso(bars[i][0]),
                 confirmed_utc=_iso(confirmed), prior_high=previous_high)
    if any(b[1][2] < base for b in expansion):
        return dict(trace, status="PIVOT_BROKEN")
    if not expansion or max(b[1][1] for b in expansion) <= previous_high:
        return dict(trace, status="NO_FRESH_HIGH")
    when, (_, peak, _, _), _ = max(expansion, key=lambda b: b[1][1])
    if red_high > peak:
        return dict(trace, status="HIGH_DURING_PULLBACK")
    remaining = Decimal(str(floor)) - Decimal(str(base))
    advance = Decimal(str(peak)) - Decimal(str(base))
    status = ("PIVOT_BROKEN" if remaining < 0 else "BELOW_HALF" if 2*remaining < advance
              else "AT_HALF" if 2*remaining == advance else "ABOVE_HALF")
    return dict(trace, impulse_high=peak, high_utc=_iso(when), status=status,
                retained_fraction=float(remaining / advance))


class ClosedTradeStream:
    def __init__(self, symbol, con_id, request_id, connection_epoch):
        if (not isinstance(symbol, str) or not symbol.strip()
                or any(type(i) is not int or i <= 0 for i in (con_id, request_id, connection_epoch))):
            raise ValueError("invalid subscription")
        self.symbol, self.con_id = symbol, con_id
        self.request_id, self.epoch = request_id, connection_epoch
        self._bars = {10: deque(maxlen=180), 60: deque(maxlen=1440), 300: deque(maxlen=288)}
        self._last = self._received = self._close = self._closed_received = self._seed_at = None
        self._conflict = False
        self._minute_slots = deque(maxlen=6)
        # Keep the last twelve accepted halves, including idle intervals.
        self._recent_halves = deque(maxlen=12)

    def snapshot(self):
        """Detach worker queues while sharing immutable bar tuples and timestamps."""
        detached = copy(self)
        detached._bars = {size: bars.copy() for size, bars in self._bars.items()}
        detached._minute_slots = self._minute_slots.copy()
        detached._recent_halves = self._recent_halves.copy()
        return detached

    @property
    def conflicted(self):
        return self._conflict

    def seed(self, records, at):
        """Optional completed TRADES warm-up, before the first stream pair.

        Only supply history with the same volume units as the subscription.
        The first live pair must be contiguous or it starts a new suffix.
        """
        from src.strategies.ross_momentum.observation_replay import chart
        if self._last is not None or self._seed_at is not None:
            raise ValueError("already started")
        when = _clock(at)
        for kind, size in (("minute", "1 min"), ("ten_second", "10 secs")):
            r = records[kind]
            if ((r["symbol"], r["con_id"], r["kind"], r["bar_size"], r["what"]) !=
                    (self.symbol, self.con_id, kind, size, "TRADES")
                    or type(r["con_id"]) is not int or r["use_rth"] != 0
                    or r.get("connection_epoch") != self.epoch):
                raise ValueError("wrong history")
        frames = chart(records, when, historical_gaps=set())
        prepared = {}
        for key, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
            prepared[seconds] = []
            for b in frames[key]:
                prices = (b.open, b.high, b.low, b.close)
                if not _valid(prices, b.volume) or not b.volume:
                    raise ValueError("invalid warm-up bar")
                prepared[seconds].append((int(b.timestamp.timestamp()), prices, int(b.volume)))
        for size, rows in prepared.items():
            self._bars[size].extend(rows)
        self._minute_slots.extend(prepared[10])
        self._seed_at = when

    def _append(self, size, bar):
        series = self._bars[size]
        if series and series[-1][0] + size != bar[0]:
            series.clear()
        series.append(bar)
        if size == 60 and (bar[0] + 60) % 300 == 0 and len(series) >= 5:
            self._append(300, _combine([series[i] for i in range(-5, 0)]))

    def _roll_minute(self, start, merged):
        # A pair of received zero-volume halves proves coverage. A missing
        # callback does not. Only the former may contribute to a traded minute.
        slots = self._minute_slots
        if slots and slots[-1][0] + 10 != start:
            slots.clear()
        slots.append(merged or (start, None, 0))
        if (start + 10) % 60 == 0 and len(slots) == 6:
            minute = _combine(slots)
            if minute:
                self._append(60, minute)

    def _pullback_studies(self, half, available, second, received):
        """Study the first half of a developing 10s candle using only TRADES.

        A local green impulse and contiguous red pullback are a research
        proxy. Neither first-of-session status nor exact tick time is known.
        Only the separate reversal study may inspect the second half.
        """
        start, (opening, high, low, close), volume = half
        bars = self._bars[10]
        if (not volume or not bars or bars[-1][0] + 10 != start
                or available.timestamp() >= start + 10):
            return None, None
        level = bars[-1][1][1]
        # Starting above the level is a gap. A touch is not a break.
        if not opening <= level < high:
            return None, None
        floor, reds, later_high = level, 0, level
        for _, (o, h, l, c), _ in reversed(bars):
            if c >= o:
                if c == o or not reds:
                    return None, None
                if low < floor:
                    return None, _reversal(level, floor, None, received)
                leg = start - 10 * reds
                retention = {name: _retention(self._bars[size], bars, size, leg, floor, later_high)
                             for name, size in (("1m", 60), ("5m", 300))}
                probe = dict(retention=retention, source="TRADES_5S", observed_utc=available.isoformat(),
                            interval_start_utc=_iso(start), interval_end_utc=_iso(start + 5),
                            reference_high=level, pullback_low=floor, red_bars=reds,
                            held_above_at_5s=close > level, execution_allowed=False)
                return probe, _reversal(level, floor, second, received)
            if later_high > h:
                return None, None  # already broke a red high in this same leg
            later_high = h
            reds += 1
            floor = min(floor, l)
        return None, None

    def push(self, req_id, epoch, start, open_, high, low, close, volume, received_utc):
        """Consume a completed bar, returning a JSON receipt only at a traded 10s close."""
        if (self._conflict or type(req_id) is not int or type(epoch) is not int
                or (req_id, epoch) != (self.request_id, self.epoch)):
            raise ValueError("inactive subscription")
        now = _clock(received_utc)
        prices = (open_, high, low, close)
        if (type(start) is not int or start <= 0 or start % 5 or now.timestamp() < start + 5
                or (self._received and now < self._received)
                or (self._seed_at and start < int(self._seed_at.timestamp()) // 10 * 10)
                or not _valid(prices, volume)):
            raise ValueError("invalid five-second receipt")
        row = (start, prices, int(volume))
        prior, prior_at = self._last, self._received
        if prior and start <= prior[0]:
            # A repeated half can arrive after its pair closed. Only an
            # exact match is idempotent. Do not advance clocks, rebuild a
            # candle, or silently fill a previously observed gap.
            if row in self._recent_halves:
                return None
            self._conflict = True
            raise ValueError("conflicting or out-of-order receipt")
        self._recent_halves.append(row)
        self._last, self._received = row, now
        if start % 10 == 0 or not prior or prior[0] != start - 5:
            return None
        merged = _combine([prior, row])
        probe, reversal = self._pullback_studies(prior, prior_at, row, now)
        self._roll_minute(prior[0], merged)
        if not merged:
            return None
        # Do not leak the second half into the earlier crossing observation.
        outcome = None
        if probe:
            outcome = ("BASE_BROKEN" if merged[1][2] < probe["pullback_low"]
                       else "CLOSED_ABOVE" if merged[1][3] > probe["reference_high"]
                       else "REJECTED")
        self._append(10, merged)
        self._close = start + 5
        # An in-flight review uses the last completed pair. The next
        # five-second callback advances transport time but not its frames.
        self._closed_received = now
        return dict(symbol=self.symbol, con_id=self.con_id, request_id=req_id, connection_epoch=epoch,
                    bar_close_utc=_iso(self._close), received_utc=now.isoformat(),
                    lag_seconds=now.timestamp()-self._close, execution_allowed=False,
                    pullback_at_10s=outcome, first_pullback_probe=probe, reversal_study=reversal,
                    ohlc=merged[1], volume=merged[2], source="TRADES_5S",
                    volume_pulse=self.volume_pulse(),
                    components=[dict(date=str(r[0]), ohlc=r[1], volume=r[2], received_utc=t.isoformat())
                                for r, t in ((prior, prior_at), (row, now))],
                    bars={k: len(self._bars[s]) for k, s in (("10s", 10), ("1m", 60), ("5m", 300))})

    def volume_pulse(self):
        """Last closed 10s versus five preceding slots. No daily RVOL substitution."""
        slots = tuple(self._minute_slots)
        if (self._conflict or len(slots) != 6 or not slots[-1][1]
                or any(b[0] != slots[0][0]+10*i for i, b in enumerate(slots))):
            return None
        # Do not compare opening/closing auction activity with a different session.
        from zoneinfo import ZoneInfo
        ny = ZoneInfo("America/New_York")
        first, last = (datetime.fromtimestamp(slots[i][0], ny) for i in (0, -1))
        if first.date() != last.date() or any(first.hour*60+first.minute < cut <= last.hour*60+last.minute
                                              for cut in (240, 570, 780, 960, 1200)):
            return None
        previous = sum(v for _, _, v in slots[:-1])
        if previous <= 0:
            return None
        _, (opening, _, _, close), current = slots[-1]
        green = [v for _, prices, v in slots[:-1] if prices and prices[3] > prices[0]]
        return dict(basis="10S_OVER_PRIOR_FIVE_10S", prior_total=previous, current=current,
                    ratio=current*5/previous, prior_peak_green=max(green, default=None),
                    red_above_peak_green=bool(green and close < opening and current > max(green)),
                    execution_allowed=False)

    def prepare_minute(self, history, at):
        """Warm a detached research snapshot only from an already closed TRADES minute."""
        now = _clock(at)
        if (not self._close or self._conflict or now < self._closed_received
                or not self._close <= now.timestamp() < self._close + 10):
            return False
        end = self._close // 60 * 60
        start = end - 60
        if self._bars[60] and self._bars[60][-1][0] >= start:
            return False
        connected_ms = self.epoch // 10**6
        candidates = set()
        for rec in history:
            if (rec.get("kind") != "minute" or rec.get("symbol") != self.symbol
                    or type(rec.get("con_id")) is not int or rec["con_id"] != self.con_id
                    or rec.get("connection_epoch", self.epoch) != self.epoch
                    or rec.get("state") != "COMPLETE" or rec.get("bar_size") != "1 min"
                    or rec.get("what") != "TRADES" or rec.get("use_rth") != 0
                    or rec.get("format_date") != 2 or rec.get("invalid")):
                continue
            try:
                sent, done = _clock(rec["requested_utc"]), _clock(rec["ended_utc"])
                if not (max(end, connected_ms/1000) <= sent.timestamp() and sent <= done <= now):
                    continue
                items = [b for b in rec["items"] if b["date"] == str(start)]
                if not items:
                    continue
                if len(items) != 1 or not sent <= _clock(items[0]["received_utc"]) <= done:
                    return False
                prices, volume = tuple(items[0]["ohlc"]), Decimal(str(items[0]["volume"]))
                if not _valid(prices, volume) or not volume:
                    return False
                candidates.add((start, prices, int(volume)))
            except (ArithmeticError, KeyError, TypeError, ValueError, AttributeError):
                return False
        if len(candidates) != 1:
            return False
        # Historical and streaming volume units may differ. Keep this frame isolated.
        self._bars[60].clear()
        self._bars[300].clear()
        self._append(60, candidates.pop())
        return True

    def minutes_at(self, at):
        """Closed minute context while a new ten-second candle is in flight."""
        from src.strategies.common.candles.candle_types import Candle
        now = _clock(at)
        if (self._conflict or self._received is None or now < self._received
                or not self._bars[60] or self._bars[60][-1][0]+60 != int(now.timestamp())//60*60):
            return ()
        return tuple(Candle(*p, v, datetime.fromtimestamp(t, UTC)) for t, p, v in self._bars[60])

    def frames_at(self, at):
        """Reconstruct only the current completed bars available at this clock."""
        from src.strategies.common.candles.candle_types import Candle
        now = _clock(at)
        if (self._conflict or not self._close or now < self._closed_received
                or not self._close <= now.timestamp() < self._close + 10):
            raise ValueError("no current close")
        frames = {}
        for key, seconds in (("10s", 10), ("1m", 60), ("5m", 300)):
            bars = self._bars[seconds]
            if not bars or bars[-1][0] + seconds != self._close // seconds * seconds:
                if seconds != 300:
                    raise ValueError("missing current " + key)
                frames[key] = []
                continue
            frames[key] = [Candle(*p, v, datetime.fromtimestamp(t, UTC)) for t, p, v in bars]
        return frames

    def review(self, at):
        """Single-threaded chart study only. Never send a quote or produce a plan."""
        from src.market_data.candidate_identity import CandidateIdentity
        from src.strategies.ross_momentum.observation_replay import review
        now = _clock(at)
        frames = self.frames_at(at)
        stock = CandidateIdentity(self.symbol, con_id=self.con_id, currency="USD")
        report, _ = review(stock, {}, now, replay_bars=frames)
        # A still-current 1m/5m pattern can be rediscovered on each 10s
        # review. Publish its cross once, at its own close only.
        events = {}
        for event in report["triggers"]:
            if event["bar_close_utc"] == _iso(self._close):
                key = event["event_id"]
                if key in events and events[key] != event:
                    raise ValueError("conflicting stream trigger")
                events[key] = event
        # A slower cross can still exist in the full review but is not
        # published again on an intervening ten-second close.
        from .observation_structure import structure_study
        report["structure_study"] = structure_study(stock, frames, list(events.values()), now)
        return dict(report, triggers=list(events.values()), execution_allowed=False, lane="E2_STREAM_STUDY", symbol=self.symbol,
                    con_id=self.con_id, decision_utc=now.isoformat(), bar_close_utc=_iso(self._close))
