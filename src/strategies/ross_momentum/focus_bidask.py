"""Read-only supplemental NBBO observations. Never refresh an old price from size alone."""

from collections import Counter
from copy import copy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json

from src.market_data.ross_book_clock import book_rejection


def instant(value):
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise ValueError("naive receipt")
    return at.astimezone(timezone.utc)


def paired_quote(row, sample, at):
    """Project one atomic BidAsk callback, without altering the original feed."""
    try:
        if (
            row.get("broker_error")
            or row.get("feed_conflict") not in (False, "", None, "False")
            or type(row["market_data_type"]) is not int
            or row["market_data_type"] != 1
            or row["symbol"] != sample["symbol"]
            or row["con_id"] != sample["con_id"]
            or row["connection_epoch"] != sample["epoch"]
            or row["stream_id"] != sample["stream"]
            or type(sample["id"]) is not int
            or sample["id"] <= 0
            or type(sample["second"]) is not int
            or at.utcoffset() is None
        ):
            return None
        sent, received = instant(sample["sent"]), instant(sample["received"])
        market = datetime.fromtimestamp(sample["second"], timezone.utc)
        if (
            not instant(row["requested_utc"]) <= sent <= market <= received <= at
            or not instant(row["requested_utc"])
            <= instant(row["market_data_type_received_utc"])
            <= received
            or book_rejection(market, received, at)
        ):
            return None
        # Never overwrite a newer side or repair a crossed/invalid fresh book.
        sides = [
            instant(row[k + "_received_utc"]) if row.get(k + "_received_utc") else None
            for k in ("bid", "ask")
        ]
        if not book_rejection(*sides, at) or any(t and t >= received for t in sides):
            return None
        bid, ask, bs, size = (Decimal(str(sample[k])) for k in ("bid", "ask", "bid_size", "ask_size"))
        if not all(v.is_finite() and 0 < v < 10**10 for v in (bid, ask, bs, size)) or bid > ask:
            return None
        if any(v * 100 != int(v * 100) for v in (bid, ask)):
            return None
        return dict(
            row,
            bid=float(bid),
            ask=float(ask),
            bid_received_utc=received.isoformat(),
            ask_received_utc=received.isoformat(),
            bid_size_received_utc=received.isoformat(),
            ask_size_received_utc=received.isoformat(),
            primary_bid_size=row.get("bid_size"),
            primary_ask_size=row.get("ask_size"),
            primary_bid_size_received_utc=row.get("bid_size_received_utc"),
            primary_ask_size_received_utc=row.get("ask_size_received_utc"),
            bid_size=str(bs),
            ask_size=str(size),
            book_source="TICK_BID_ASK",
            book_request_id=sample["id"],
            book_market_utc=market.isoformat(),
            primary_bid=row.get("bid"),
            primary_ask=row.get("ask"),
            primary_bid_received_utc=row.get("bid_received_utc"),
            primary_ask_received_utc=row.get("ask_received_utc"),
        )
    except (TypeError, ValueError, OverflowError, OSError, KeyError, InvalidOperation):
        return None


class FocusBidAsk:
    """One owner per connection. All state changes are under the existing feed lock."""

    def __init__(self, api, cooldown, capacity=5):
        self.api = api
        self.cooldown = cooldown  # process lifetime, including reconnects
        self.capacity = max(0, min(capacity, 5))
        self.bindings = {}
        self.latest = {}
        self.watermark = {}
        self.failed = set()
        self.stats = Counter()
        self.seq = 2_000_000
        self.next_action = 0

    def error(self, rid):
        with self.api.lock:
            if rid in self.bindings:
                self.failed.add(rid)
                self.latest.pop(self.bindings[rid][0], None)
                self.stats["errors"] += 1

    def step(self, group, ids, now, at):
        if now < self.next_action:
            return
        api = self.api
        wanted = {
            cid: ids[cid]
            for cid, (rank, _) in group.items()
            if type(rank) is int and 1 <= rank <= 5 and cid in ids
        }
        cancel = None
        with api.lock:
            for rid, (cid, stream, _, _) in list(self.bindings.items()):
                if rid in self.failed or wanted.get(cid) != stream:
                    self.bindings.pop(rid)
                    self.watermark.pop(rid, None)
                    self.latest.pop(cid, None)
                    if rid in self.failed:
                        self.cooldown[cid] = now + 300
                        self.failed.remove(rid)
                    cancel = rid
                    break
            if cancel is None:
                if len(self.bindings) >= self.capacity:
                    return
                assigned = {b[0] for b in self.bindings.values()}
                for cid in sorted(wanted, key=lambda x: group[x][0]):
                    if cid in assigned or self.cooldown.get(cid, 0) > now:
                        continue
                    item = api.active.get(wanted[cid])
                    contract = group[cid][1]
                    if (
                        not item
                        or item.get("market_data_type") != 1
                        or item.get("feed_conflict")
                        or item.get("broker_error")
                        or item["symbol"] != contract.symbol
                        or item["con_id"] != contract.conId
                        or contract.conId != cid
                    ):
                        continue
                    self.seq += 1
                    rid = self.seq
                    self.bindings[rid] = (cid, wanted[cid], contract.symbol, at.isoformat())
                    self.cooldown[cid] = now + 16
                    contract = copy(contract)
                    contract.exchange = "SMART"
                    break
                else:
                    return
            self.next_action = now + 1
        # No SDK calls under the feed lock. A failed optional request never promotes prices.
        if cancel is not None:
            try:
                api.cancelTickByTickData(cancel)
            except Exception:
                self.capacity = 0
                self.stats["cancel_failure"] += 1
        else:
            try:
                api.reqTickByTickData(rid, contract, "BidAsk", 0, False)
            except Exception:
                self.error(rid)
                return
            self.stats["requests"] += 1

    def receive(self, rid, second, bid, ask, bs, size, flags, clock):
        api = self.api
        with api.lock:
            if rid not in self.bindings or rid in self.failed:
                return
            cid, stream, symbol, sent = self.bindings[rid]
            item = api.active.get(stream)
            if not item or item["con_id"] != cid or item["symbol"] != symbol:
                return
            received = clock()
            sample = dict(
                id=rid,
                epoch=api.epoch,
                stream=stream,
                symbol=symbol,
                con_id=cid,
                sent=sent,
                received=received.isoformat(),
                second=second,
                bid=str(bid),
                ask=str(ask),
                bid_size=str(bs),
                ask_size=str(size),
            )
            self.latest.pop(cid, None)
            if (
                type(second) is not int
                or second < self.watermark.get(rid, 0)
                or item.get("market_data_type") != 1
                or item.get("feed_conflict")
                or item.get("broker_error")
                or getattr(flags, "bidPastLow", False)
                or getattr(flags, "askPastHigh", False)
            ):
                self.stats["rejected"] += 1
                return
            self.watermark[rid] = second
            self.latest[cid] = sample
            journal = getattr(api, "quote_journal", None)
            if journal is not None:
                journal.record(item, "paired_book", json.dumps(sample, separators=(",", ":")), received)
            self.stats["callbacks"] += 1

    def project(self, row, at):
        # Called inside Streams.sample with the same lock held.
        sample = self.latest.get(row["con_id"])
        if sample is not None and row.get("connection_epoch", self.api.epoch) == self.api.epoch:
            paired = paired_quote(dict(row, connection_epoch=self.api.epoch), sample, at)
            if paired is not None:
                if "connection_epoch" not in row:
                    paired.pop("connection_epoch")
                self.stats["supplemented_rows"] += 1
                return paired
        return row
