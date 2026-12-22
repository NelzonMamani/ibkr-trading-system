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

    def snapshot(self):
        """Detach worker queues while sharing immutable bar tuples and timestamps."""
        detached = copy(self)
        detached._bars = {size: bars.copy() for size, bars in self._bars.items()}
        detached._minute_slots = self._minute_slots.copy()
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

    def _first_pullback_probe(self, half, available):
        """Study the first half of a developing 10s candle using only TRADES.

        A local green impulse and contiguous red pullback are a research
        proxy. Neither first-of-session status nor exact tick time is known.
        The second half must never influence this observation.
        """
        start, (opening, high, low, close), volume = half
        bars = self._bars[10]
        if (not volume or not bars or bars[-1][0] + 10 != start
                or available.timestamp() >= start + 10):
            return None
        level = bars[-1][1][1]
        # Starting above the level is a gap. A touch is not a break.
        if not opening <= level < high:
            return None
        floor, reds, later_high = level, 0, level
        for _, (o, h, l, c), _ in reversed(bars):
            if c >= o:
                if c == o or not reds or low < floor:
                    return None  # ambiguous ordering if support also broke
                return dict(source="TRADES_5S", observed_utc=available.isoformat(),
                            interval_start_utc=_iso(start), interval_end_utc=_iso(start + 5),
                            reference_high=level, pullback_low=floor, red_bars=reds,
                            held_above_at_5s=close > level, execution_allowed=False)
            if later_high > h:
                return None  # already broke a red high in this same leg
            later_high = h
            reds += 1
            floor = min(floor, l)
        return None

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
            if row == prior:
                return None
            self._conflict = True
            raise ValueError("conflicting or out-of-order receipt")
        self._last, self._received = row, now
        if start % 10 == 0 or not prior or prior[0] != start - 5:
            return None
        merged = _combine([prior, row])
        self._roll_minute(prior[0], merged)
        if not merged:
            return None
        probe = self._first_pullback_probe(prior, prior_at)
        self._append(10, merged)
        self._close = start + 5
        # An in-flight review uses the last completed pair. The next
        # five-second callback advances transport time but not its frames.
        self._closed_received = now
        return dict(symbol=self.symbol, con_id=self.con_id, request_id=req_id, connection_epoch=epoch,
                    bar_close_utc=_iso(self._close), received_utc=now.isoformat(),
                    lag_seconds=now.timestamp()-self._close, execution_allowed=False,
                    first_pullback_probe=probe, ohlc=merged[1], volume=merged[2], source="TRADES_5S",
                    components=[dict(date=str(r[0]), ohlc=r[1], volume=r[2], received_utc=t.isoformat())
                                for r, t in ((prior, prior_at), (row, now))],
                    bars={k: len(self._bars[s]) for k, s in (("10s", 10), ("1m", 60), ("5m", 300))})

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
        return dict(report, triggers=list(events.values()), execution_allowed=False, lane="E2_STREAM_STUDY", symbol=self.symbol,
                    con_id=self.con_id, decision_utc=now.isoformat(), bar_close_utc=_iso(self._close))
