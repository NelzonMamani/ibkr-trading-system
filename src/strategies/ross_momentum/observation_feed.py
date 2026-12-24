"""P01 read-only capture. One registry worker per observer connection."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from datetime import datetime, timezone
from threading import RLock, Timer
from time import monotonic

from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


def utc():
    return datetime.now(timezone.utc).isoformat()


class FocusBars:
    def __init__(self, api, starts, *, prepare=False):
        self.prepare = prepare
        self.focus = None
        self.generation = {}
        self.promoted = {}
        self.api, self.starts = api, starts
        self.active, self.retry, self.progress = {}, {}, {}
        self.last_timely = {}
        self.seq, self.next_send = 800000, 0
        self.events, self.pending, self.waiting = [], {}, {}
        self.book_checks = {}
        self.lock = RLock()
        self.held = {}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="RossChart")

    def record(self, kind, stream, **fields):
        self.events.append(dict(kind=kind, symbol=stream.symbol, con_id=stream.con_id,
                                request_id=stream.request_id, connection_epoch=stream.epoch,
                                execution_allowed=False, **fields))

    def step(self, group, now, *, observed_utc=None):
        cancel = False
        ranked = [(rank, cid, c) for cid, (rank, c) in group.items()
                  if type(rank) is int and 1 <= rank <= (7 if self.prepare else 5) and cid == c.conId]
        desired = {cid: c for rank, cid, c in sorted(ranked, key=lambda item: item[0])}
        with self.lock:
            focus = {(cid, c.symbol) for rank, cid, c in ranked if rank <= 5}
            if self.focus is not None:
                for identity in self.focus - focus:
                    self.promoted.pop(identity, None)
                for identity in focus - self.focus:
                    if any((s.con_id, s.symbol) == identity for s in self.active.values()):
                        self.promoted[identity] = datetime.fromisoformat(observed_utc or utc())
                for identity in self.focus ^ focus:
                    self.generation[identity] = self.generation.get(identity, 0) + 1
                for event, (stream, _, _) in list(self.waiting.items()):
                    if (stream.con_id, stream.symbol) not in focus:
                        self.record("SESSION_ENDED", stream, event_id=event, received_utc=utc(),
                                    terminal_reason="LEFT_FOCUS")
                        self.book_checks.pop(event, None)
                        del self.waiting[event]
            self.focus = focus
            if now < self.next_send:
                return
            # Use a free slot for the next focus symbol before spending more
            # polling cycles retiring the outgoing group. Errors take precedence.
            while self.starts and now - self.starts[0] >= 601:
                self.starts.popleft()
            occupied = {s.con_id for s in self.active.values()}
            incoming = next(((cid, c) for cid, c in desired.items()
                             if (cid, c.symbol) in focus and cid not in occupied
                             and self.retry.get(("contract", cid), 0) <= now), None)
            can_start = (self.prepare and incoming is not None and len(self.active) < 7
                         and len(self.starts) < 20
                         and all(s.symbol != incoming[1].symbol for s in self.active.values()))
            for rid, stream in list(self.active.items()):
                c = desired.get(stream.con_id)
                if can_start and c is None and rid not in self.retry:
                    continue
                # Six consecutive missing five-second callbacks can leave a
                # silent subscription occupying a focus slot indefinitely.
                last, advanced = self.progress[rid]
                silent = now - advanced
                untimely = now - self.last_timely[rid]
                if (c is not None and c.symbol == stream.symbol and rid not in self.retry
                        and (silent >= 30 or untimely >= 30)):
                    self.record("STREAM_STALLED", stream, received_utc=utc(),
                                last_start=last, silent_seconds=silent,
                                seconds_without_timely_bar=untimely,
                                reason="SILENT" if silent >= 30 else "DELAYED")
                    self.retry[("contract", stream.con_id)] = now + 5
                elif c is not None and c.symbol == stream.symbol and rid not in self.retry:
                    continue
                if rid in self.held:
                    self.held.pop(rid)[0].cancel()
                del self.progress[rid]
                del self.last_timely[rid]
                del self.active[rid]
                future = self.pending.pop(rid, None)
                if future is not None:
                    future.cancel()
                cancel = True
                self.record("CANCEL", stream, received_utc=utc())
                if rid in self.retry:
                    self.retry.pop(rid)
                    self.retry[("contract", stream.con_id)] = now + 300
                self.next_send = now + 1
                break
            else:
                if len(self.starts) >= 20 or len(self.active) >= (7 if self.prepare else 5):
                    return
                for cid, c in desired.items():
                    if (self.retry.get(("contract", cid), 0) > now
                            or any(s.con_id == cid for s in self.active.values())):
                        continue
                    standby = (cid, c.symbol) not in focus
                    # Reserve the last five starts for focus and recovery.
                    if standby and len(self.starts) >= 15:
                        continue
                    self.seq += 1
                    rid = self.seq
                    stream = ClosedTradeStream(c.symbol, cid, rid, self.api.epoch)
                    self.active[rid] = stream
                    self.progress[rid] = (None, now)
                    self.last_timely[rid] = now
                    self.record("REQUEST", stream, received_utc=utc(), preparation_only=standby)
                    self.starts.append(now)
                    # The parent polls once per second. Allow small tick
                    # jitter without skipping a whole poll. The process-wide
                    # 20 starts per 601 seconds cap still applies.
                    self.next_send = now + 0.9
                    contract = copy(c)
                    contract.exchange = "SMART"
                    break
                else:
                    return
                # Do not hold a callback lock while sending a socket request.

        if cancel:
            self.api.cancelRealTimeBars(rid)
        else:
            self.api.reqRealTimeBars(rid, contract, 5, "TRADES", False, [])

    def error(self, rid, code):
        with self.lock:
            if rid in self.active:
                self.retry[rid] = code
                if self.prepare and self.focus is not None and (self.active[rid].con_id, self.active[rid].symbol) not in self.focus:
                    self.prepare = False
                self.record("IB_ERROR", self.active[rid], code=code, received_utc=utc())

    def _release(self, rid, payload):
        with self.lock:
            if rid not in self.held or self.held[rid][1] is not payload:
                return
            del self.held[rid]
            # Preserve transport time separately. Never synthesize a close clock.
            start, o, h, l, c, volume, original = payload
            self.bar(rid, start, o, h, l, c, volume, utc(), original=original)

    def bar(self, rid, start, o, h, l, c, volume, received, *, original=None):
        with self.lock:
            stream = self.active.get(rid)
            if not stream or rid in self.retry:
                return
            if original is None and type(start) is int and start > 0 and start % 5 == 0:
                try:
                    lead = start + 5 - datetime.fromisoformat(received).timestamp()
                except (TypeError, ValueError, OverflowError, OSError):
                    lead = 0
                if rid in self.held:
                    timer, prior = self.held[rid]
                    if prior[:-1] == (start, o, h, l, c, volume):
                        return
                    timer.cancel()
                    del self.held[rid]
                    self.record("HOLD_CONFLICT", stream, received_utc=received)
                    self.retry[rid] = "CONFLICT"
                    return
                if 0 < lead <= 0.150 and datetime.fromisoformat(received).utcoffset() is not None:
                    payload = (start, o, h, l, c, volume, received)
                    timer = Timer(lead + 0.002, self._release, args=(rid, payload))
                    timer.daemon = True
                    self.held[rid] = timer, payload
                    self.record("EARLY_5S", stream, start=str(start), received_utc=received,
                                ohlc=list(map(str, (o, h, l, c))), volume=str(volume))
                    timer.start()
                    return
            self.record("TRADES_5S", stream, start=str(start), received_utc=received,
                        **({"transport_utc": original, "held_for_close": True} if original else {}),
                        ohlc=list(map(str, (o, h, l, c))), volume=str(volume))
            try:
                row = stream.push(rid, self.api.epoch, start, o, h, l, c, volume, received)
            except (TypeError, ValueError, ArithmeticError, OverflowError):
                self.record("INVALID_BAR", stream, received_utc=received)
                if stream.conflicted:
                    self.retry[rid] = "CONFLICT"
                return
            # Idle bars prove transport progress. Duplicate or malformed
            # callbacks do not reset the deadline.
            last, _ = self.progress[rid]
            if last is None or start > last:
                now = monotonic()
                self.progress[rid] = (start, now)
                # A moving backlog can keep transport alive indefinitely.
                # Use the same expiry as chart review, including idle bars.
                if datetime.fromisoformat(received).timestamp() - (start + 5) < 10:
                    self.last_timely[rid] = now
            if row:
                identity = stream.con_id, stream.symbol
                if ((self.focus is not None and identity not in self.focus)
                        or (identity in self.promoted and
                            datetime.fromisoformat(row["bar_close_utc"]) <= self.promoted[identity])):
                    self.record("PREPARED_10S", stream, received_utc=received,
                                bar_close_utc=row["bar_close_utc"], bars=row["bars"])
                    return
                self.events.append(dict(row, kind="CLOSE_10S"))
                if row["lag_seconds"] >= 10:
                    self.record("STALE_CLOSE", stream, received_utc=received)
                else:
                    # A newer close expires the old one. Keep the freshest
                    # queued review even if the previous one is still running.
                    old = self.pending.get(rid)
                    if old is not None and old.cancel():
                        self.record("REVIEW_SUPERSEDED", stream, received_utc=received,
                                    replacing_close_utc=row["bar_close_utc"])
                    self.pending[rid] = self.worker.submit(self.evaluate, stream.snapshot(), row, self.generation.get(identity, 0))

    def evaluate(self, stream, row, generation=0):
        try:
            at = utc()
            warmed = False
            if (not row.get("bars", {}).get("1m") or not stream.minutes_at(at)):
                # Obtain completed references outside the callback lock.
                if isinstance(getattr(self.api, "context", None), dict) and hasattr(self.api, "lock"):
                    with self.api.lock:
                        history = tuple(r for r in self.api.context.values()
                                        if r.get("state") == "COMPLETE" and r.get("kind") == "minute")
                    warmed = stream.prepare_minute(history, at)
            report = stream.review(at)
            fields = dict(triggers=report["triggers"], risk_off=report["risk_off"],
                          decision_utc=report["decision_utc"])
            # A historical warm-up cannot arm a streaming handoff.
            kind = "HISTORY_CONTEXT_REVIEW" if warmed else "CHART_REVIEW"
        except Exception as exc:
            fields = dict(issue=type(exc).__name__, detail=str(exc)[:120])
            kind = "REVIEW_BLOCKED"
        with self.lock:
            finished = utc()
            identity = stream.con_id, stream.symbol
            if (stream.request_id not in self.active or stream.request_id in self.retry
                    or (self.focus is not None and identity not in self.focus)
                    or self.generation.get(identity, 0) != generation):
                kind = "RETIRED_REVIEW"
            elif kind in ("CHART_REVIEW", "HISTORY_CONTEXT_REVIEW"):
                close = datetime.fromisoformat(row["bar_close_utc"])
                decision = datetime.fromisoformat(fields["decision_utc"])
                end = datetime.fromisoformat(finished)
                if not close <= decision <= end or (end - close).total_seconds() >= 10:
                    kind = "STALE_REVIEW"
            self.record(kind, stream, bar_close_utc=row["bar_close_utc"], finished_utc=finished, **fields)
            if kind == "CHART_REVIEW" and not fields["risk_off"]:
                for trigger in fields["triggers"]:
                    if trigger["bar_close_utc"] == row["bar_close_utc"]:
                        self.waiting[trigger["event_id"]] = (stream, trigger, finished)

    def quotes(self, rows, at, *, complete_sample=None, timing_source=None):
        """Record post-decision book evidence only. No selection or risk bypass."""
        with self.lock:
            if not self.waiting:
                return
            from src.strategies.ross_momentum.observation_replay import usable, stamp
            # A single callback batch may serve multiple simultaneous setups.
            rows = tuple(rows)
            for event_id, (stream, trigger, finished) in list(self.waiting.items()):
                checks = self.book_checks.setdefault(event_id, {})

                def count(issue, checks=checks):
                    checks[issue] = checks.get(issue, 0) + 1

                close = stamp(trigger["bar_close_utc"])
                if (stream.request_id not in self.active or stream.request_id in self.retry
                        or (at - close).total_seconds() >= 10):
                    self.record("NO_FRESH_BOOK", stream, event_id=event_id, received_utc=at.isoformat(),
                                book_checks=self.book_checks.pop(event_id),
                                admission_block=_admission_block(checks),
                                terminal_reason=("STREAM_LOST" if stream.request_id not in self.active
                                                 or stream.request_id in self.retry else "WINDOW_EXPIRED"))
                    del self.waiting[event_id]
                    continue
                books, prices, conflicts = [], {}, set()
                for row in rows:
                    if (row.get("symbol"), row.get("con_id")) != (stream.symbol, stream.con_id):
                        continue
                    try:
                        # A late callback from an earlier connection cannot
                        # consume this trigger, even on a protective breach.
                        epoch = row.get("connection_epoch", stream.epoch)
                        if type(epoch) is not int or epoch != stream.epoch:
                            count("WRONG_CONNECTION")
                            continue
                        q = dict(row, request_id=row["stream_id"], frozen_utc=row["time_utc"])
                        quote = usable(dict(q, direct_quote=q), direct=True)
                        if not quote:
                            count(_book_issue(q))
                            continue
                        if not usable(dict(q, direct_quote=q), direct=True, decision_at=at):
                            count("STALE_AT_DECISION")
                            continue
                        frozen, bid, ask, _ = quote
                        requested = stamp(q["requested_utc"])
                        connected = datetime.fromtimestamp(stream.epoch / 1e9, timezone.utc)
                        if "connection_start_utc" in q:
                            connected = max(connected, stamp(q["connection_start_utc"]))
                        # A new callback can carry a cached pre-connection trade.
                        # Keep waiting for a usable sample, including on stop vetoes.
                        if (frozen < stamp(finished) or frozen > at
                                or (q.get("book_source") == "TICK_BID_ASK"
                                    and stamp(q["book_market_utc"]) < stamp(finished)) or (at-frozen).total_seconds() > 1
                                or not requested <= stamp(q["market_data_type_received_utc"]) <= frozen
                                or requested < connected or int(q["last_trade_epoch"]) < connected.timestamp()
                                or any(stamp(q[k+"_received_utc"]) < max(close, requested, stamp(finished))
                                       for k in ("bid", "ask", "last_trade_epoch"))):
                            count("OUTSIDE_DECISION_OR_CONNECTION")
                            continue
                    except (AttributeError, TypeError, KeyError, ValueError, ArithmeticError, OSError):
                        count("INVALID_RECEIPT")
                        continue
                    if prices.setdefault(frozen, (bid, ask)) != (bid, ask):
                        conflicts.add(frozen)
                    books.append((frozen, bid, ask, q["stream_id"], row))
                # Replay in receipt order even if the caller grouped by source.
                # A stop at the same instant takes precedence over a breakout.
                books.sort(key=lambda book: (book[0], book[1]))
                for frozen, bid, ask, stream_id, row in books:
                    source = timing_issue = None
                    if bid <= trigger["stop_cents"]:
                        kind = "STOP_ALREADY_BREACHED"
                    elif frozen in conflicts:
                        count("CONFLICTING_BOOK")
                        # No reliable ordering for disagreeing prices. Wait
                        # for the next distinct snapshot before promotion.
                        continue
                    elif ask <= trigger["trigger_cents"]:
                        kind = "ASK_NOT_ABOVE_TRIGGER"
                    elif timing_source is not None:
                        source, timing_issue = timing_source(row, stamp(finished))
                        kind = "FRESH_BOOK_STUDY" if source else "BOOK_WAIT_SAMPLE"
                    elif complete_sample is not None and not complete_sample(row):
                        # The book is useful timing evidence even if the last
                        # price or volume needed for selection has not arrived.
                        kind = "BOOK_WAIT_SAMPLE"
                    else:
                        kind = "FRESH_BOOK_STUDY"
                    sample_issue = _sample_issue(row) if kind == "BOOK_WAIT_SAMPLE" else None
                    count(timing_issue or sample_issue or kind)
                    self.record(kind, stream, event_id=event_id, quote_id=stream_id,
                                book_checks=dict(checks), sample_issue=sample_issue,
                                **({"volume_source": source} if isinstance(source, str) else {}),
                                sample_clocks=_sample_clocks(row) if sample_issue else None,
                                bid_cents=bid, ask_cents=ask, ask_above_trigger=ask > trigger["trigger_cents"],
                                frozen_utc=frozen.isoformat(), lag_seconds=(frozen-close).total_seconds())
                    # An ask below the breakout can improve before expiry.
                    # A breached protective level retires this occurrence.
                    if kind not in ("ASK_NOT_ABOVE_TRIGGER", "BOOK_WAIT_SAMPLE"):
                        self.book_checks.pop(event_id, None)
                        del self.waiting[event_id]
                        break

    def drain(self):
        with self.lock:
            rows, self.events = self.events, []
        return rows

    def close(self):
        with self.lock:
            for timer, _ in self.held.values():
                timer.cancel()
            self.held.clear()
            ids = list(self.active)
            self.active.clear()
            self.progress.clear()
            self.last_timely.clear()
            for future in self.pending.values():
                future.cancel()
            self.pending.clear()
            for key, (stream, _, _) in self.waiting.items():
                self.record("SESSION_ENDED", stream, event_id=key, received_utc=utc())
            self.waiting.clear()
            self.book_checks.clear()
        for rid in ids:
            try:
                self.api.cancelRealTimeBars(rid)
            except Exception:
                pass  # Parent closes the entire socket in its finally block.
        self.worker.shutdown(wait=True)


def _book_issue(q):
    """Diagnostic only. usable() remains the sole book validator."""
    from src.strategies.ross_momentum.observation_replay import stamp
    if q.get("broker_error") or q.get("feed_conflict") or q.get("market_data_type") != 1:
        return "FEED_UNAVAILABLE"
    frozen = stamp(q["frozen_utc"])
    for field in ("bid", "ask", "last_trade_epoch"):
        receipt = q.get(field + "_received_utc")
        if not receipt or q.get(field) is None:
            return "MISSING_" + field.upper()
        if not 0 <= (frozen - stamp(receipt)).total_seconds() <= 2:
            return "OUTDATED_OR_FUTURE_" + field.upper()
    if not 0 <= frozen.timestamp() - int(q["last_trade_epoch"]) <= 2:
        return "TRADE_CLOCK"
    return "INVALID_PRICE_OR_IDENTITY"


def _sample_issue(row):
    """Distinguish incomplete selection evidence from an absent book."""
    from src.strategies.ross_momentum.observation_replay import stamp
    try:
        trade = int(row["last_trade_epoch"])
        frozen = stamp(row["time_utc"])
        for field in ("raw_volume", "last"):
            if not row.get(field) or not row.get(field + "_received_utc"):
                return "MISSING_" + field.upper()
            when = stamp(row[field + "_received_utc"])
            if not trade <= when.timestamp() <= frozen.timestamp():
                return "UNALIGNED_" + field.upper()
    except (TypeError, ValueError, KeyError, ArithmeticError, AttributeError, OSError):
        return "INVALID_SAMPLE"
    return "INCOMPLETE_SAMPLE"


def _admission_block(checks):
    """Most advanced phase reached before expiry, never a new approval path."""
    if any(k in checks for k in ("UNALIGNED_RAW_VOLUME", "MISSING_RAW_VOLUME",
                                 "UNALIGNED_LAST", "MISSING_LAST", "INVALID_SAMPLE", "INCOMPLETE_SAMPLE")):
        return "PRICE_READY_SAMPLE_INCOMPLETE"
    if "ASK_NOT_ABOVE_TRIGGER" in checks:
        return "BREAKOUT_NOT_CONFIRMED"
    return "NO_USABLE_BOOK" if checks else "NO_MATCHING_SNAPSHOT"


def _sample_clocks(row):
    """Signed offsets diagnose alignment without accepting a stale numerator."""
    from src.strategies.ross_momentum.observation_replay import stamp
    try:
        at = stamp(row["time_utc"])
        tick = int(row["last_trade_epoch"])
        result = {}
        for field in ("last", "raw_volume"):
            received = row.get(field + "_received_utc")
            if received:
                when = stamp(received)
                result[field + "_age_ms"] = round((at-when).total_seconds()*1000, 3)
                result[field + "_minus_trade_second_ms"] = round((when.timestamp()-tick)*1000, 3)
        return result
    except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError, OSError):
        return {}
