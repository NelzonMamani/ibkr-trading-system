"""Top-of-book proxies, never proof of hidden orders. Use only prior receipts."""

import json
from collections import deque, Counter
from decimal import Decimal
from .focus_bidask import instant, paired_quote
from src.market_data.ross_book_clock import MAX_SIDE_AGE


def number(raw):
    x = Decimal(str(raw))
    if not x.is_finite() or not 0 < x < 10**10:
        raise ValueError("invalid quote")
    return x


class Pressure:
    def __init__(self, trial):
        self.trial = trial
        self.events = iter(trial.get("tape", ()))
        self.next = next(self.events, None)
        self.counts = Counter(instant(r["received_utc"]) for r in trial.get("tape", ()))
        self.sequence = 0
        self.last = None
        self.reset()

    def reset(self):
        self.book = {}
        self.levels = {k: deque() for k in ("bid", "ask")}
        self.trades = deque()
        self.prints = deque(maxlen=2)
        self.history = deque()
        self.pair_id = None

    def apply(self, row, t):
        x = self.trial
        if (
            row["symbol"] != x["symbol"]
            or int(row["con_id"]) != x["con_id"]
            or int(row["connection_epoch"]) != x["epoch"]
            or int(row["stream_id"]) != x["stream"]
            or instant(row["requested_utc"]) != instant(x["requested"])
            or instant(x["requested"]) > t
            or row["broker_error"]
            or row["feed_conflict"] not in ("", "False")
            or row["market_data_type"] != "1"
        ):
            raise ValueError("unbound")
        if self.last and (t - self.last).total_seconds() > MAX_SIDE_AGE:
            self.reset()
        self.last = t
        for q in (*self.levels.values(), self.trades, self.history):
            while q and (t - q[0][0]).total_seconds() > 10:
                q.popleft()
        field = row["field"]
        if field == "paired_book":
            pair = json.loads(row["value"])
            source = dict(
                symbol=x["symbol"],
                con_id=x["con_id"],
                connection_epoch=x["epoch"],
                stream_id=x["stream"],
                requested_utc=x["requested"],
                market_data_type=1,
                market_data_type_received_utc=x["requested"],
            )
            if instant(pair["received"]) != t or paired_quote(source, pair, t) is None:
                raise ValueError("pair")
            identity = pair["id"], pair["sent"]
            if self.pair_id and self.pair_id != identity:
                self.reset()
            self.pair_id = identity
            # Keep paired samples independent of asynchronous primary size updates.
            for k in ("bid", "ask", "bid_size", "ask_size"):
                self.book[k] = (number(pair[k]), t, pair["second"])
        elif field in ("bid", "ask", "bid_size", "ask_size"):
            v = number(row["value"])
            if field in ("bid", "ask"):
                self.book.pop(field + "_size", None)
            elif field[:-5] not in self.book or self.book[field[:-5]][2] is not None:
                return
            self.book[field] = (v, t, None)
        elif field == "rt_rejected":
            self.prints.clear()
        elif field == "rt_volume":
            from .observation_pulse import validated_print

            data = validated_print(row["value"], t)
            if (
                not data["fresh"]
                or not data["single"]
                or Decimal(data["size_raw"]) <= 0
            ):
                self.prints.clear()
                return
            ms = data["market_ms"]
            total = Decimal(data["volume_raw"])
            if self.prints:
                prior_ms, _, prior_total = self.prints[-1]
                if ms <= prior_ms or total - prior_total != Decimal(data["size_raw"]):
                    self.prints.clear()
                    return
            self.prints.append((ms, Decimal(data["price"]), total))
            return
        elif field == "last":
            snap = self.snapshot(t)
            if snap:
                price = number(row["value"])
                if price in snap[:2]:
                    self.trades.append((t, price, "bid" if price == snap[0] else "ask"))
            return
        else:
            return
        for side in ("bid", "ask"):
            if field not in ("paired_book", side, side + "_size"):
                continue
            if side not in self.book:
                continue
            price, when, market = self.book[side]
            q = self.levels[side]
            if q and (
                q[-1][1] != price
                or (t - q[-1][0]).total_seconds() > 2
                or q[-1][3] != (market is None)
            ):
                q.clear()
            if side + "_size" not in self.book or (t - when).total_seconds() > 2:
                continue
            size = self.book[side + "_size"][0]
            if not q or q[-1][2] != size:
                q.append((t, price, size, market is None))
        snap = self.snapshot(t)
        if snap:
            imbalance = float((snap[2] - snap[3]) / (snap[2] + snap[3]))
            key = (
                self.book["bid"][0],
                self.book["ask"][0],
                self.book["bid"][2] is None,
            )
            if getattr(self, "last_key", None) != key:
                self.history.clear()
            self.last_key = key
            self.history.append((t, imbalance))

    def snapshot(self, t):
        if any(k not in self.book for k in ("bid", "ask", "bid_size", "ask_size")):
            return None
        items = [self.book[k] for k in ("bid", "ask", "bid_size", "ask_size")]
        if len({x[2] is None for x in items}) > 1:
            return None
        if any(
            not 0 <= (t - at).total_seconds() <= MAX_SIDE_AGE
            or (market is not None and not 0 <= t.timestamp() - market <= MAX_SIDE_AGE)
            for _, at, market in items
        ):
            return None
        if items[0][0] >= items[1][0]:
            return None
        return [v for v, _, _ in items]

    def at(self, t, bid_cents):
        while self.next is not None:
            r = self.next
            received = instant(r["received_utc"])
            # Only a unique atomic callback can supply sizes on the decision tick.
            if received > t or (
                received == t and (self.counts[t] != 1 or r["field"] != "paired_book")
            ):
                break
            self.next = next(self.events, None)
            try:
                seq = int(r["sequence"])
                if seq <= self.sequence or (self.last and received < self.last):
                    raise ValueError("clock")
                self.sequence = seq
                self.apply(r, received)
            except (
                ValueError,
                TypeError,
                KeyError,
                ArithmeticError,
                OverflowError,
                AttributeError,
            ):
                self.reset()
        snap = self.snapshot(t)
        if not snap or snap[0] * 100 != Decimal(str(bid_cents)):
            return {}
        bid, ask, bs, az = snap
        imbalance = float((bs - az) / (bs + az))
        now = self.history[-1][0]
        prior = [
            v
            for a, v in self.history
            if 0.25 <= (now - a).total_seconds() and (t - a).total_seconds() <= 2
        ]
        # Price changes only. Never infer trade direction or depth from these ticks.
        falling = False
        if len(self.prints) == 2:
            (first, high, _), (_, low, _) = self.prints
            falling = (
                0 <= t.timestamp() - first / 1000 <= 2 and high > low and low <= bid
            )
        result = dict(
            falling_prints=falling,
            imbalance=imbalance,
            microprice_cents=float(100 * (ask * bs + bid * az) / (bs + az)),
            bid_pressure=imbalance >= 0.5 and bool(prior) and prior[-1] >= 0.5,
            ask_pressure=imbalance <= -0.5 and bool(prior) and prior[-1] <= -0.5,
        )
        for side, px in (("bid", bid), ("ask", ask)):
            q = [
                a
                for a in self.levels[side]
                if (t - a[0]).total_seconds() <= 10 and a[1] == px
            ]
            # A retreat in displayed size is a warning only at the same price and source.
            result[side + "_depleted"] = bool(
                len(q) >= 2
                and q[-2][0] < q[-1][0]
                and (t - q[-2][0]).total_seconds() <= 2
                and q[-1][2] * 2 <= q[-2][2]
            )
            cycles = 0
            for a, b, c in zip(q, q[1:], q[2:]):
                if a[0] < b[0] < c[0] and b[2] * 2 <= a[2] and c[2] * 5 >= a[2] * 4:
                    cycles += 1
            hits = len(
                {
                    a
                    for a, p, k in self.trades
                    if k == side and p == px and q and a >= q[0][0]
                }
            )
            result[side + "_reloads"] = cycles
            result[side + "_absorption"] = cycles >= 2 and hits >= 2
        return result
