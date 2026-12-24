"""Replay a journal's original bid receipts against the initial stop, with no orders."""
import json
from datetime import datetime, timedelta

from src.strategies.ross_momentum.observation_management import _open_sim
from src.strategies.ross_momentum.protective_bid import ProtectiveBid
from src.strategies.ross_momentum.three_engine_replay import Plan


def review_bid(stock, first, events, fixed, epoch, request, stop, *, tracker=None, adaptive=None, path=None):
    entered, _, ask, sample = first
    result = dict(execution_allowed=False, fill_inferred=False, state="NO_REQUEST_CLOCK")
    anchor = next(d for i, _, d in events if i == sample["request_id"])
    if not anchor.get("requested_at"):
        return result
    try:
        start = datetime.fromisoformat(anchor["requested_at"])
        live = datetime.fromisoformat(anchor["feed_at"])
        created = int(entered.timestamp())
        plan = Plan(stock, "paper-bid-review", frozenset(), created, created+10,
                    ask, stop, ask, 1, family="MANUAL")
        account, key = _open_sim(stock, plan, created, ask, True)
        if not key:
            return dict(result, state="ENTRY_BLOCKED")
        watch = ProtectiveBid(account, key, entered=entered, epoch=epoch, stream=request,
                              requested=start, live_since=live)
        end = datetime.fromisoformat(fixed["exit_utc"]) if fixed.get("exit_utc") else entered+timedelta(seconds=120)
        result.update(first_post_entry_bid_s=None, paired_updates=0)
        previous = entered
        gap = 0
        for seq, now, d in events:
            if seq <= sample["request_id"]:
                continue
            if now > end and (tracker is None or (now-end).total_seconds() > tracker.silence):
                break
            if (d.get("interrupted") or d.get("continuous") is not True or d.get("feed") != 1
                    or d.get("confirmed") is not True or d.get("requested_at") != anchor["requested_at"]):
                return dict(result, state="INTERRUPTED")
            field = d.get("field")
            paired = field == "paired_book"
            if not paired and field != "bid":
                continue
            at = datetime.fromisoformat(d["received_at"])
            value = d["value"]
            if paired:
                if (not isinstance(value, dict) or type(d.get("pair_request")) is not int
                        or d["pair_request"] == request or value.get("id") != d["pair_request"]):
                    return dict(result, state="INVALID_RECEIPT")
                value = json.dumps(value)
            if d.get("tick_type") != ("BidAsk" if paired else 1) or not live <= datetime.fromisoformat(d["feed_at"]) <= at <= now:
                return dict(result, state="INVALID_RECEIPT")
            count = watch.observed_bids
            signal = watch.on_callback(dict(symbol=stock.symbol, con_id=stock.con_id,
                connection_epoch=epoch, stream_id=request, requested_utc=start.isoformat(),
                market_data_type=1, feed_conflict=False, broker_error=None, sequence=seq,
                received_utc=d["received_at"], field=field, value=value), now=now)
            if watch.observed_bids > count:
                if not count:
                    result["first_post_entry_bid_s"] = (at-entered).total_seconds()
                result["paired_updates"] += int(paired)
                if tracker is not None:
                    tracker.bid(watch.last_bid[0], watch.last_bid[1])
                if path is not None:
                    path.append(watch.last_bid[:2])
                if adaptive is not None:
                    adaptive.bid(*watch.last_bid[:2])
                gap = max(gap, (at-previous).total_seconds())
                previous = at
            if signal:
                return dict(result, state="STOP_OBSERVED", signal=signal,
                            max_bid_gap_s=gap, observed_bids=watch.observed_bids,
                            lead_to_sample_s=(end-now).total_seconds() if fixed.get("exit_utc") else None,
                            same_sample=seq == fixed.get("exit_id") and fixed.get("exit_reason") == "SAMPLED_STOP")
        return dict(result, state="NO_OBSERVED_BREACH" if fixed.get("exit_utc") else "INCOMPLETE",
                    observed_bids=watch.observed_bids, max_bid_gap_s=max(gap, (end-previous).total_seconds())
                    if fixed.get("exit_utc") else None)
    except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
        return dict(result, state="INVALID_RECEIPT")


def receipt_coverage(stream, events, bought, through, *, study=None):
    """Measure callback delay from owned buy receipt to first fresh bid before sale."""
    from decimal import Decimal
    from src.strategies.ross_momentum.focus_bidask import paired_quote
    if not stream:
        return dict(state="NO_BOUND_STREAM")
    if through <= bought:
        return dict(state="UNRESOLVED_INTERVAL")
    identity = tuple(stream.get(k) for k in ("con_id", "epoch", "request"))
    if any(type(x) is not int or x <= 0 for x in identity):
        return dict(state="INVALID_STREAM")
    first = None
    requested = None
    previous = bought
    for _, now, d in events:
        if now <= bought or now >= through:
            continue
        actual = d.get("con_id"), d.get("epoch"), d.get("request")
        if any(type(x) is not int for x in actual) or actual != identity:
            continue
        if (d.get("interrupted") or d.get("continuous") is not True or type(d.get("feed")) is not int
                or d.get("feed") != 1 or d.get("confirmed") is not True):
            if study is not None:
                study.interrupted = True
            return first or dict(state="INTERRUPTED")
        try:
            received = datetime.fromisoformat(d["received_at"])
            start = datetime.fromisoformat(d["requested_at"])
            if requested is not None and start != requested:
                if study is not None:
                    study.interrupted = True
                return first or dict(state="INTERRUPTED")
            if not (start <= bought < received <= now and received > previous
                    and start <= datetime.fromisoformat(d["feed_at"]) <= received
                    and (now-received).total_seconds() <= 2):
                continue
            field = d["field"]
            evidence_at = received
            if field == "paired_book" and d["tick_type"] == "BidAsk":
                v = d["value"]
                source = dict(symbol=d["symbol"], con_id=identity[0], stream_id=identity[2],
                              connection_epoch=identity[1], market_data_type=1,
                              requested_utc=d["requested_at"], market_data_type_received_utc=d["feed_at"])
                if (type(d["pair_request"]) is not int or v["id"] != d["pair_request"] or v["id"] == identity[2]
                        or v["received"] != d["received_at"] or v["second"] <= bought.timestamp()
                        or not paired_quote(source, v, now)):
                    continue
                evidence_at = datetime.fromtimestamp(v["second"], tz=received.tzinfo)
                bid = Decimal(str(v["bid"]))
            elif field == "bid" and type(d["tick_type"]) is int and d["tick_type"] == 1:
                bid = Decimal(str(d["value"]))
                if not bid.is_finite() or not 0 < bid < 10**10 or bid*100 != int(bid*100):
                    continue
            else:
                continue
            delay = (received-bought).total_seconds()
            if first is None:
                first = dict(state="TIMELY" if delay <= 2 else "LATE", first_bid_s=delay, source=field)
            if study is None:
                return first
            requested, previous = start, received
            study.observe(received, bid*100, field, available=now, evidence_at=evidence_at)
        except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError):
            continue
    return first or dict(state="UNOBSERVED" if (through-bought).total_seconds() >= 2 else "CENSORED")


class ReceiptStudy:
    """Research only, bounded by the first owned buy and sale receipt or journal end."""

    def __init__(self, bought, buy, risk):
        from decimal import Decimal
        from tools.ross.first_touch import FirstTouch
        entry, unit = Decimal(buy)*100, Decimal(risk)*100
        from tools.ross.adaptive_trail import AdaptiveTrail
        self.adaptive = AdaptiveTrail(bought, entry, entry-unit)
        self.trackers = [FirstTouch(bought, entry, entry-unit, n) for n in (1, 2)]
        self.bought = self.available = self.evidence_at = bought
        self.first_available = None
        self.max_delivery_age = 0
        self.last = bought
        self.max_gap = 0
        self.counts = {"bid": 0, "paired_book": 0}
        self.interrupted = False

    def observe(self, when, cents, source, *, available=None, evidence_at=None):
        available = available or when
        evidence_at = evidence_at or when
        if evidence_at > when or evidence_at <= self.bought or available < when or available < self.available:
            self.interrupted = True
            return
        self.first_available = self.first_available or available
        # Until a receipt is available, the previous price keeps aging.
        self.max_delivery_age = max(self.max_delivery_age, (available-self.evidence_at).total_seconds())
        self.evidence_at = evidence_at
        self.available = available
        self.counts[source] += 1
        self.max_gap = max(self.max_gap, (when-self.last).total_seconds())
        self.last = when
        self.adaptive.bid(when, cents)
        for tracker in self.trackers:
            tracker.bid(when, cents)

    def report(self, through):
        tail = (through-self.last).total_seconds()
        if tail < 0 or self.available > through:
            return dict(state="INVALID_INTERVAL", execution_allowed=False)
        evidence_tail = (through-self.evidence_at).total_seconds()
        gap = max(self.max_gap, evidence_tail, self.max_delivery_age)
        delay = (self.first_available-self.bought).total_seconds() if self.first_available else None
        return dict(state="INTERRUPTED" if self.interrupted else "GAPPED" if gap > 2
                    else "OBSERVED" if sum(self.counts.values()) else "CENSORED",
                    first_available_bid_s=delay, available_within_1s=delay is not None and delay <= 1,
                    end_evidence_age_s=evidence_tail, receipt_gap_s=max(self.max_gap, tail), sources=self.counts, max_gap_s=gap, end_silence_s=tail,
                    adaptive_trail=self.adaptive.snapshot(),
                    thresholds={str(t.silence): t.snapshot() for t in self.trackers},
                    execution_allowed=False, fill_inferred=False)
