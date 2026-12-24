"""Callback protection for an existing Ross SIM position. Never creates a fill."""

from decimal import Decimal
import json
from src.market_data.ross_book_clock import MAX_SIDE_AGE
from .focus_bidask import paired_quote, instant


def _number(value):
    if (
        type(value) not in (str, int)
        or not str(value).isascii()
        or not str(value).isdigit()
        or str(value).startswith("0")
    ):
        raise ValueError("invalid stream identity")
    return int(value)


class ProtectiveBid:
    """One binding per owned occurrence. Replace after verified recovery or subscription change."""

    def __init__(self, account, key, *, entered, epoch, stream, requested, live_since):
        with account.lock:
            trade = account.trades[key]
            if (
                account.disconnected
                or trade.closed
                or trade.exiting
                or trade.owned <= 0
                or any(t.utcoffset() is None for t in (entered, requested, live_since))
                or not requested <= live_since <= entered
                or entered.timestamp() < trade.plan.created
                or (account.decision_at is not None and entered < account.decision_at)
            ):
                raise ValueError("unverified position or subscription")
            self.account, self.key, self.trade = account, key, trade
            self.stock = trade.plan.stock
            self.epoch, self.stream = _number(epoch), _number(stream)
            self.requested, self.live_since = requested, live_since
            self.entered = self.watermark = self.armed_at = entered
            self.stop = trade.callback_stop if trade.callback_stop is not None else trade.plan.stop
            self.sequence = 0
            self.observed_bids = 0
            self.ask_receipt = None
            self.last_bid = None
            self.signal = None
            self.retired = False
            self.retirement_reason = None
            self.replacement = None
            old = account.callback_watches.get(key)
            if old is not None:
                if (entered < old.watermark or (self.epoch, self.stream) <= (old.epoch, old.stream)):
                    raise ValueError("stale SIM quote binding")
                old.retired, old.retirement_reason = True, "WATCH_REPLACED"
            account.callback_watches[key] = self

    def resume_sim_stream(self, row, *, now):
        """Rearm only from the retiring event itself, never across an account reconnect."""
        with self.account.lock:
            trade = self.trade
            if (not self.retired or self.retirement_reason != "STREAM_REPLACED"
                    or not self.replacement or self.signal or self.account.disconnected
                    or self.account.callback_watches.get(self.key) is not self
                    or self.account.trades.get(self.key) is not trade
                    or trade.frozen or trade.closed or trade.exiting or trade.exit_phase
                    or trade.pending or trade.owned <= 0 or trade.covered != trade.owned):
                return None
            try:
                epoch, stream, request, live, seq = self.replacement
                if (epoch != self.epoch or stream <= self.stream or seq <= self.sequence
                        or request < self.watermark or live != now or live <= self.armed_at
                        or row["symbol"] != self.stock.symbol or _number(row["con_id"]) != self.stock.con_id
                        or row["field"] != "market_data_type" or row["broker_error"]
                        or (row["feed_conflict"] is not False and row["feed_conflict"] not in ("", "False"))
                        or _number(row["value"]) != 1 or _number(row["market_data_type"]) != 1
                        or (_number(row["connection_epoch"]), _number(row["stream_id"]),
                            instant(row["requested_utc"]), instant(row["received_utc"]),
                            _number(row["sequence"])) != self.replacement):
                    return None
                successor = ProtectiveBid(self.account, self.key, entered=live, epoch=epoch,
                                          stream=stream, requested=request, live_since=live)
                successor.sequence = seq
                return successor
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
                return None

    def supervision(self, now):
        """Read-only SIM clock check. No fresh trade, bar or quote event is required."""
        with self.account.lock:
            if now.utcoffset() is None or now < self.watermark:
                raise ValueError("invalid supervision clock")
            t = self.trade
            elapsed = (now - (self.last_bid[0] if self.last_bid else self.entered)).total_seconds()
            pending = self.signal is not None and not t.closed
            if self.account.trades.get(self.key) is not t:
                state = "UNBOUND"
            elif t.closed:
                state = "CLOSED"
            elif self.account.disconnected or t.exit_phase in {"CONFLICT", "RACE"}:
                state = "RECONCILE"
            elif pending or t.exiting or t.exit_phase:
                state = "AWAITING_VERIFIED_RECEIPT"
            elif self.retired or self.account.callback_watches.get(self.key) is not self:
                state = "RETIRED"
            elif t.frozen or t.pending or not t.owned or t.covered != t.owned:
                state = "RECONCILE"
            elif elapsed > MAX_SIDE_AGE:
                state = "BID_SILENCE"
            elif not self.last_bid:
                state = "AWAITING_FIRST_BID"
            else:
                state = "MONITORING"
            return dict(state=state, silence_s=elapsed, receipt_pending=pending,
                        stop_cents=self.stop, execution_allowed=False, fill_inferred=False)

    def raise_stop(self, cents, at):
        with self.account.lock:
            if (
                self.retired
                or self.account.callback_watches.get(self.key) is not self
                or self.account.trades.get(self.key) is not self.trade
                or self.trade.frozen or self.trade.pending or self.trade.exit_phase
                or not self.trade.owned or self.trade.covered != self.trade.owned
                or self.signal
                or self.account.disconnected
                or self.trade.closed
                or self.trade.exiting
                or type(cents) is not int
                or cents <= self.stop
                or at.utcoffset() is None
                or at < self.watermark
            ):
                return False
            self.stop = self.trade.callback_stop = cents
            self.account.decision_at = max(at, self.account.decision_at or at)
            self.watermark = self.armed_at = at
            return True

    def on_callback(self, row, *, now):
        """Dispatch a validated bid immediately under the account lock, including on stale prints."""
        with self.account.lock:
            trade = self.trade
            if self.account.disconnected:
                self.retired, self.retirement_reason = True, "DISCONNECTED"
            if (
                self.retired
                or self.signal
                or self.account.trades.get(self.key) is not trade
                or trade.closed
                or trade.exiting
                or trade.owned <= 0
            ):
                return None
            try:
                if row["symbol"] != self.stock.symbol or _number(row["con_id"]) != self.stock.con_id:
                    return None
                received = instant(row["received_utc"])
                epoch, stream = _number(row["connection_epoch"]), _number(row["stream_id"])
                if (epoch, stream) != (self.epoch, self.stream):
                    if (
                        (epoch, stream) > (self.epoch, self.stream)
                        and self.watermark <= received <= now
                        and self.entered <= instant(row["requested_utc"]) <= received
                    ):
                        self.retired, self.retirement_reason = True, "STREAM_REPLACED"
                        if (epoch == self.epoch and row["field"] == "market_data_type"
                                and _number(row["value"]) == _number(row["market_data_type"]) == 1
                                and not row["broker_error"]
                                and (row["feed_conflict"] is False or row["feed_conflict"] in ("", "False"))):
                            self.replacement = (epoch, stream, instant(row["requested_utc"]), received,
                                                _number(row["sequence"]))
                    return None
                seq = _number(row["sequence"])
                if (
                    now.utcoffset() is None
                    or received <= self.entered
                    or received < self.watermark
                    or received > now
                    or seq <= self.sequence
                ):
                    return None
                if (
                    instant(row["requested_utc"]) != self.requested
                    or row["broker_error"]
                    or (row["feed_conflict"] is not False and row["feed_conflict"] not in ("", "False"))
                    or type(row["market_data_type"]) not in (str, int)
                    or str(row["market_data_type"]) != "1"
                ):
                    self.retired, self.retirement_reason = True, "FEED_INVALIDATED"
                    return None
                if row["field"] in ("ask", "paired_book"):
                    # A replacement or invalidation supersedes the cached primary offer.
                    self.ask_receipt = None
                self.watermark, self.sequence = received, seq
                if (now - received).total_seconds() > MAX_SIDE_AGE or received <= self.armed_at:
                    return None
                field = row["field"]
                if field == "ask":
                    offer = Decimal(str(row["value"]))
                    if offer.is_finite() and 0 < offer < 10**10:
                        self.ask_receipt = (received, offer * 100)
                    return None
                if field == "bid":
                    value = row["value"]
                elif field == "paired_book":
                    sample = json.loads(row["value"])
                    if (
                        instant(sample["received"]) != received
                        or sample["second"] <= self.armed_at.timestamp()
                        or type(sample["con_id"]) is not int
                        or type(sample["stream"]) is not int
                    ):
                        return None
                    source = dict(
                        symbol=self.stock.symbol,
                        con_id=self.stock.con_id,
                        connection_epoch=self.epoch,
                        stream_id=self.stream,
                        requested_utc=self.requested.isoformat(),
                        market_data_type=1,
                        market_data_type_received_utc=self.live_since.isoformat(),
                    )
                    if paired_quote(source, sample, now) is None:
                        return None
                    value = sample["bid"]
                else:
                    return None
                bid = Decimal(str(value))
                if not bid.is_finite() or not 0 < bid < 10**10:
                    return None
                offer_cents = None
                if field == "paired_book":
                    offer_cents = Decimal(str(sample["ask"])) * 100
                elif (
                    self.ask_receipt and 0 <= (now - self.ask_receipt[0]).total_seconds() <= MAX_SIDE_AGE
                ):
                    offer_cents = self.ask_receipt[1]
                self.last_bid = (
                    received,
                    bid * 100,
                    offer_cents if offer_cents is not None and offer_cents >= bid * 100 else None,
                )
                self.observed_bids += 1
                if bid > Decimal(self.stop) / 100:
                    return None
            except (
                ArithmeticError,
                KeyError,
                TypeError,
                ValueError,
                AttributeError,
                OverflowError,
                OSError,
            ):
                return None
            if not self.account.request_exit(self.key, "ADVERSE_BID"):
                return None
            # A checkpoint made between frames must not accept evidence older
            # than the callback that initiated cancellation.
            self.account.decision_at = max(now, self.account.decision_at or now)
            self.signal = dict(
                recovery_state="AWAITING_VERIFIED_RECEIPT",
                shortfall_cents=str(Decimal(self.stop) - bid * 100),
                received_utc=received.isoformat(),
                decision_utc=now.isoformat(),
                source=field,
                sequence=seq,
                bid_cents=str(bid * 100),
                stop_cents=self.stop,
                phase=trade.exit_phase,
                owned=trade.owned,
                covered=trade.covered,
                execution_allowed=False,
                fill_inferred=False,
            )
            return dict(self.signal)


def sampled_stop_comparison(anchor, signal):
    """Compare observations of the same armed stop. No price is a fill."""
    events = [e for e in anchor["stop_events"]
              if e.get("kind") in ("SAMPLED_STOP", "TRAILING_STOP")]
    if len(events) != 1 or not anchor.get("exit_utc"):
        return None
    event = events[0]
    at = instant(anchor["exit_utc"])
    if (event.get("utc") != anchor["exit_utc"]
            or event["kind"] != anchor.get("exit_reason")
            or at < instant(signal["received_utc"])
            or event.get("stop_cents") != signal["stop_cents"]
            or type(event.get("bid_cents")) is not int
            or not 0 < event["bid_cents"] <= signal["stop_cents"]):
        return None
    difference = Decimal(signal["bid_cents"]) - event["bid_cents"]
    return dict(sampled_bid_cents=event["bid_cents"],
                callback_minus_sampled_cents=str(difference),
                lead_seconds=(at - instant(signal["received_utc"])).total_seconds(),
                execution_allowed=False, fill_inferred=False)


def stream_coverage(meta, row, start, through):
    """Cancellation intent invalidates continuity even if no replacement bid ever arrives."""
    ledger = meta.get("stream_audit")
    if ledger is None and meta.get("collector_release") not in ("7.6.1", "7.6.2"):
        return "LEGACY_NO_LEDGER"
    try:
        if (type(ledger["dropped"]) is not int or ledger["dropped"] != 0
                or type(meta.get("connection_epoch")) is not int or meta["connection_epoch"] <= 0
                or type(ledger["epoch"]) is not int
                or ledger["epoch"] != meta["connection_epoch"] or not isinstance(ledger["events"], list)):
            return "UNVERIFIED"
        initial = _number(row["initial_stream_id"])
        contract = _number(row["con_id"])
        bound = False
        last = None
        for event in ledger["events"]:
            when = instant(event["utc"])
            if when > through:
                continue
            if _number(event["con_id"]) != contract:
                continue
            if last is not None and when < last:
                return "UNVERIFIED"
            last = when
            stream = _number(event["stream_id"])
            if when < start and stream != initial:
                continue
            if event["symbol"] != row["symbol"]:
                return "UNVERIFIED"
            kind = event["action"]
            if kind in ("PROMOTE_RT", "RT_FALLBACK", "ERROR_CANCEL", "LEFT_GROUP"):
                return kind
            if kind in ("REQUEST", "CARRIED_IN"):
                if stream != initial:
                    return "CHANGED_STREAM"
                if bound or when > start:
                    return "UNVERIFIED"
                bound = True
            else:
                return "UNVERIFIED"
        return "NO_REPLACEMENT_RECORDED" if bound else "UNVERIFIED"
    except (KeyError, TypeError, ValueError, OverflowError):
        return "UNVERIFIED"


def protection_audit(row, entry, meta):
    """Compare callback protection with sampling. Never infer execution or a missing exit."""
    start = instant(entry["entry_utc"])
    signal = row.get("protective_signal")
    end = instant(entry.get("exit_utc") or meta["capture_end_utc"])
    comparison = row.get("stop_comparison")
    valid = row.get("valid_bid_callbacks", 0)
    last = instant(row.pop("_last_valid_bid", entry["entry_utc"]))
    through = instant(signal["received_utc"]) if signal else end
    if not start <= last <= through <= end:
        raise ValueError("invalid protection chronology")
    gap = max(row.pop("_max_bid_gap", 0), (through - last).total_seconds())
    coverage = stream_coverage(meta, row, start, through)
    interrupted = bool(coverage not in ("LEGACY_NO_LEDGER", "NO_REPLACEMENT_RECORDED")
                       or row.get("sim_rebindings") or row.get("reconciliation")
                       or type(meta.get("quote_events_dropped")) is not int
                       or meta.get("quote_events_dropped") != 0)
    audit = dict(execution_allowed=False, fill_inferred=False, through_utc=through.isoformat(),
                 sampled_state=entry["state"], sampled_reason=entry.get("exit_reason"),
                 max_bid_silence_s=gap, interrupted=interrupted, stream_coverage=coverage,
                 continuous=bool(valid and not interrupted and gap <= 2))
    # Legacy tapes can show dense bids without certifying the subscription lifecycle.
    audit["ledger_backed_continuity"] = audit["continuous"] and coverage == "NO_REPLACEMENT_RECORDED"
    if comparison:
        delta = Decimal(comparison["callback_minus_sampled_cents"])
        status = "HIGHER_BID" if delta > 0 else "LOWER_BID" if delta < 0 else "SAME_BID"
    elif signal:
        status = "NO_SAMPLED_EXIT" if not entry.get("exit_utc") else "DIFFERENT_EXIT"
    elif not entry.get("exit_utc"):
        status = "UNRESOLVED"
    else:
        status = "NO_COMPARABLE_SIGNAL"
    audit["comparison"] = status
    if signal:
        audit["receipt_pending"] = signal["recovery_state"] == "AWAITING_VERIFIED_RECEIPT"
    return audit


def _timeout_bid(tick, window):
    """Diagnostic only, independent of the protective signal and sampled fill model."""
    due, end, stream, requested, epoch, report = window
    if tick["field"] != "bid":
        return
    try:
        at = instant(tick["received_utc"])
        if (not due <= at <= end or _number(tick["stream_id"]) != stream
                or _number(tick["connection_epoch"]) != epoch
                or instant(tick["requested_utc"]) != requested or requested > at
                or tick["market_data_type"] != "1" or tick["broker_error"]
                or tick["feed_conflict"] not in ("", "False")):
            return
        bid = Decimal(tick["value"])
        if not bid.is_finite() or bid <= 0:
            return
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return
    report["bid_callbacks"] += 1
    delay = (at - due).total_seconds()
    if delay < report.get("first_bid_after_due_s", float("inf")):
        report.update(first_bid_after_due_s=delay, first_bid_utc=at.isoformat(),
                      first_bid_cents=str(bid * 100))


def _timeout_windows(rows, anchors, paths, meta):
    windows = {}
    for row in rows:
        key = row["symbol"], row["con_id"]
        entry = anchors[key]
        if entry.get("exit_reason") != "TEST_TIMEOUT" or not entry.get("timeout_due_utc"):
            continue
        due, end = instant(entry["timeout_due_utc"]), instant(entry["exit_utc"])
        quotes = [q for t, _, _, q in paths[key] if t == end and q["request_id"] == entry.get("exit_id")]
        if len(quotes) != 1 or end < due:
            continue
        quote = quotes[0]
        report = dict(execution_allowed=False, fill_inferred=False, bid_callbacks=0,
                      sampled_delay_s=(end-due).total_seconds(),
                      journal_drops=meta.get("quote_events_dropped"), scope="EXIT_STREAM_ONLY")
        row["timeout_bid_review"] = report
        windows[key] = due, end, _number(quote["stream_id"]), instant(quote["requested_utc"]), meta["connection_epoch"], report
    return windows


def replay_callbacks(archive, meta, rows, paths, anchors, open_sim, *, observe=None):
    """Drive a separate SIM experiment in recorded callback order, without repricing the baseline."""
    from csv import DictReader
    from io import TextIOWrapper
    from src.market_data.candidate_identity import CandidateIdentity
    from .three_engine_replay import Plan
    from .observation_management import _bound

    pending = {}
    for row in rows:
        key = row["symbol"], row["con_id"]
        entry = anchors[key]
        at, bid, ask, q = paths[key][0]
        stock = CandidateIdentity(key[0], con_id=key[1], currency="USD")
        if (
            row["state"] == "ENTRY_BLOCKED"
            or bid <= entry["stop_cents"]
            or not _bound(stock, paths[key][0])
        ):
            continue
        start = int(at.timestamp())
        plan = Plan(
            stock,
            "observer-manual",
            frozenset(),
            start,
            start + 10,
            ask,
            entry["stop_cents"],
            ask,
            1,
            family="MANUAL",
        )
        account, root = open_sim(stock, plan, start, ask, True)
        if not root:
            continue
        try:
            watch = ProtectiveBid(
                account,
                root,
                entered=at,
                epoch=meta["connection_epoch"],
                stream=q["stream_id"],
                requested=instant(q["requested_utc"]),
                live_since=instant(q["market_data_type_received_utc"]),
            )
        except (KeyError, ValueError, TypeError):
            row["protection_review"] = "UNBOUND"
            continue
        end = instant(entry.get("exit_utc") or meta["capture_end_utc"])
        raises = [
            (instant(e["utc"]), e["stop_cents"])
            for e in entry["stop_events"]
            if e["kind"] in ("TRAIL_RAISED", "BREAKEVEN_RAISED")
        ]
        row["initial_stream_id"] = watch.stream
        pending[key] = (watch, row, end, raises)
        row["protection_review"] = "NO_VALID_BID"
    windows = _timeout_windows(rows, anchors, paths, meta)
    if not pending and not windows:
        return
    with TextIOWrapper(archive.open("quote_events.csv")) as source:
        for tick in DictReader(source):
            key = tick["symbol"], int(tick["con_id"])
            if key in windows:
                _timeout_bid(tick, windows[key])
            if key not in pending:
                continue
            watch, row, end, raises = pending[key]
            at = instant(tick["received_utc"])
            if at <= watch.entered or at > end:
                continue
            # Check silence before an incoming tick can mask the gap, including ask-only bursts.
            if at >= watch.watermark and (watch.last_bid is None or
                    (at - watch.last_bid[0]).total_seconds() > MAX_SIDE_AGE):
                if watch.supervision(at)["state"] == "BID_SILENCE":
                    row.setdefault("silence_detected_utc", at.isoformat())
            while raises and raises[0][0] < at:
                when, cents = raises.pop(0)
                if not watch.raise_stop(cents, when):
                    watch.retired, watch.retirement_reason = True, "STOP_UPDATE_REJECTED"
            previous_count = watch.observed_bids
            signal = watch.on_callback(tick, now=at)
            if watch.observed_bids > previous_count:
                # Preserve the original clock across replacements and include entry-to-first-bid.
                previous = instant(row.get("_last_valid_bid", anchors[key]["entry_utc"]))
                row["_max_bid_gap"] = max(row.get("_max_bid_gap", 0), (at - previous).total_seconds())
                row["_last_valid_bid"] = at.isoformat()
            if watch.observed_bids > previous_count and row.get("sim_rebindings"):
                binding = row["sim_rebindings"][-1]
                binding.setdefault("first_bid_utc", at.isoformat())
                binding.setdefault("first_bid_delay_s", (at - watch.entered).total_seconds())
            if observe is not None and not row.get("sim_rebindings") and watch.observed_bids > previous_count:
                observe(key, paths[key][0], anchors[key]["stop_cents"], watch.last_bid)
            if watch.observed_bids:
                row["protection_review"] = "NO_OBSERVED_BREACH"
                row["valid_bid_callbacks"] = row.get("valid_bid_callbacks", 0) + watch.observed_bids - previous_count
            if watch.retired:
                row["protection_review"] = "NEEDS_RECONCILIATION"
                row["reconciliation"] = dict(reason=watch.retirement_reason, observed_utc=at.isoformat(),
                                             armed_stream=watch.stream, observed_stream=tick["stream_id"],
                                             execution_allowed=False)
                resumed = watch.resume_sim_stream(tick, now=at) if meta.get("quote_events_dropped") == 0 else None
                if resumed is None:
                    del pending[key]
                else:
                    row.setdefault("sim_rebindings", []).append(dict(
                        row["reconciliation"], stop_cents=resumed.stop, coverage_gap=True))
                    row["protection_review"] = "AWAITING_REPLACEMENT_BID"
                    pending[key] = resumed, row, end, raises
            elif signal:
                row["protection_review"] = "EXIT_REQUESTED"
                row["supervision_at_signal"] = watch.supervision(at)
                row["protective_signal"] = dict(
                    signal,
                    seconds_after_entry=(at - paths[key][0][0]).total_seconds(),
                    seconds_to_archive_end=(instant(meta["capture_end_utc"]) - at).total_seconds(),
                    seconds_before_sampled_exit=(end - at).total_seconds()
                    if anchors[key].get("exit_utc")
                    else None,
                )
                comparison = sampled_stop_comparison(anchors[key], signal)
                if comparison is not None:
                    row["stop_comparison"] = comparison
                del pending[key]
    for watch, row, end, _ in pending.values():
        row["supervision_at_end"] = watch.supervision(end)
    for row in rows:
        if "protection_review" in row:
            anchor = anchors[row["symbol"], row["con_id"]]
            row["protection_audit"] = protection_audit(row, anchor, meta)
