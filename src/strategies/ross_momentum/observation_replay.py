"""Observer post-processing only. No broker, orders, account or runtime risk authority."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.three_engine_replay import (
    Plan, Selection, SetupMonitor,
)

from src.strategies.ross_momentum.observation_management import manage as simulate
from src.strategies.ross_momentum.observation_selection import RotationStudy, select
from src.strategies.ross_momentum.observation_structure import structure_study

UTC = timezone.utc


def stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("naive clock")
    return t.astimezone(UTC)


def chart(records, at, cutoff=None, *, historical_gaps=None):
    """Never use unfinished bars, incomplete responses or fill a gap synthetically."""
    frames = {}
    for kind, name, seconds in (("minute", "1m", 60), ("ten_second", "10s", 10)):
        rec = records[kind]
        start, end = stamp(rec["requested_utc"]), stamp(rec["ended_utc"])
        if rec["state"] != "COMPLETE" or not start <= end <= at:
            raise ValueError("history unavailable at decision")
        bars = {}
        for row in rec["items"]:
            t = int(row["date"])
            if t + seconds > start.timestamp():
                continue
            if t % seconds or t in bars or not start <= stamp(row["received_utc"]) <= end:
                raise ValueError("ambiguous history")
            bars[t] = Candle(*row["ohlc"], float(row["volume"]), datetime.fromtimestamp(t, UTC))
        cursor = int((cutoff or at).timestamp()) // seconds * seconds - seconds
        tail = []
        while cursor in bars:
            # Only retrospective sweeps may restart at an idle interval.
            # Never join candles across it or substitute a prior closing bar.
            if historical_gaps is not None and bars[cursor].volume == 0:
                if not tail:
                    raise ValueError("zero volume at " + name + " close")
                historical_gaps.add(name)
                break
            tail.append(bars[cursor])
            cursor -= seconds
        if not tail:
            raise ValueError("no synchronized closed bars")
        frames[name] = tail[::-1]
    five = []
    for bar in frames["1m"]:
        t = int(bar.timestamp.timestamp())
        if t % 300 == 0 and t + 300 <= (cutoff or at).timestamp():
            # The one-minute suffix is contiguous and ends at the current boundary.
            five.append([])
        if five and len(five[-1]) < 5:
            five[-1].append(bar)
    frames["5m"] = [Candle(g[0].open, max(b.high for b in g), min(b.low for b in g),
                           g[-1].close, sum(b.volume for b in g), g[0].timestamp)
                    for g in five if len(g) == 5]
    return frames


def micro_signal(stock, frames, phase, at):
    """Reconstruct prior readiness and the next closed 10s continuation, without a quote."""
    from src.setup_engine.setup_families.micro_pullback import MicroPullbackPattern

    if at.utcoffset() is None or len(frames.get("10s", ())) < 6:
        return None
    anchor = frames["10s"][-1].timestamp
    if anchor is None or anchor.utcoffset() is None:
        return None
    ny = anchor.astimezone(ZoneInfo("America/New_York"))
    minute = ny.hour * 60 + ny.minute
    previous_phase = ("PRE" if minute < 570 else "RTH_OPEN" if minute < 630 else
                      "RTH_MID" if minute < 870 else "RTH_LATE" if minute < 960 else "AH")
    if previous_phase != phase:
        return None
    # The trigger may have closed a slower bar. Exclude it from the earlier EMA.
    previous = {name: [b for b in frames.get(name, ())
                       if b.timestamp.timestamp() + seconds <= anchor.timestamp()]
                for name, seconds in (("10s", 10), ("1m", 60), ("5m", 300))}

    def inputs_at(clock, history):
        monitor = SetupMonitor.from_history(Selection(), lambda *_: (stock, phase, clock, history))
        return monitor._inputs(stock, int(clock.timestamp()), clock)

    earlier = inputs_at(anchor, previous)
    if earlier is None:
        return None
    pattern = MicroPullbackPattern()
    ready = pattern.evaluate_readiness(earlier)
    if not ready.detected:
        return None
    trigger, stop = (Decimal(str(v)) * 100 for v in (ready.trigger_level, ready.stop_level))
    if not (trigger.is_finite() and stop.is_finite() and 0 < stop < trigger
            and trigger == int(trigger) and stop == int(stop)):
        return None
    current = inputs_at(at, frames)
    if current is None or Decimal(str(current.candles[-1].low)) * 100 <= stop:
        return None
    result = pattern.evaluate(current)
    if (result.detected and result.session_valid and not result.non_entry_signal
            and result.setup_family_id == "MICRO_PULLBACK"
            and {"continuation_confirmed", "volume_confirmed"} <= set(result.setup_quality_tags)
            and Decimal(str(result.trigger_level)) * 100 == trigger
            and Decimal(str(result.stop_level)) * 100 == stop):
        return int(trigger), int(stop), anchor
    return None


def trigger_event(stock, family, setup_id, timeframe, anchor, trigger, stop):
    close = anchor.astimezone(UTC) + timedelta(seconds={"10s": 10, "1m": 60, "5m": 300}[timeframe])
    return dict(event_id=f"{stock.con_id}:{family}:{timeframe}:{int(close.timestamp())}",
                family=family, setup_id=setup_id, timeframe=timeframe,
                bar_close_utc=close.isoformat(), trigger_cents=trigger, stop_cents=stop)


def trigger_rows(audit, report, emitted=None):
    for event in report["triggers"]:
        if emitted is not None:
            if event["event_id"] in emitted:
                continue
            emitted.add(event["event_id"])
        lag = (stamp(audit["decision_utc"]) - stamp(event["bar_close_utc"])).total_seconds()
        yield dict(audit, source=audit["lane"], lane="E2_TRIGGER", state="TRIGGERED",
                   close_to_decision_seconds=lag, **event)


def review(stock, records, at, ask=None, facts=None, replay_bars=None, quote=None, windows=None):
    if any((r["symbol"], r["con_id"]) != (stock.symbol, stock.con_id) for r in records.values()):
        raise ValueError("contract mismatch")
    frames = replay_bars or chart(records, at)
    ny = at.astimezone(ZoneInfo("America/New_York"))
    minute = ny.hour * 60 + ny.minute
    phase = ("PRE" if minute < 570 else "RTH_OPEN" if minute < 630 else
             "RTH_MID" if minute < 870 else "RTH_LATE" if minute < 960 else "AH")
    selection = Selection()
    if facts is None:
        selection.pin(stock.symbol, lambda _: [stock], stock.con_id)
    else:
        selection.refresh([stock])
        selection.risk_facts[stock] = facts
    monitor = SetupMonitor.from_history(selection, lambda *_: (stock, phase, at, frames))
    # Run only in the isolated, single-threaded replay process. A later
    # retrospective chart must never seed an earlier decision's ORB cache.
    from src.strategies.common.patterns import pattern_orb
    saved = pattern_orb._ORB_RANGE_LOCK
    try:
        pattern_orb._ORB_RANGE_LOCK = {}
        observation = monitor.recognize(stock, at, quote)
    finally:
        pattern_orb._ORB_RANGE_LOCK = saved
    if not observation:
        raise ValueError("registry input rejected")
    def captured(event):
        if windows is None:
            return True
        close = stamp(event["bar_close_utc"])
        return any(start < close <= end for start, end in windows)

    rows, plans, events = [], [], []
    risk_off = sorted({r.setup_id for r in observation[1] if r.detected and
                       (r.signal_class == "RISK_OFF" or "RISK_OFF" in r.risk_flags)})
    epoch = int(at.timestamp())
    for r in observation[1]:
        rows.append(dict(id=r.setup_id, family=r.setup_family_id, detected=r.detected,
                         session_valid=r.session_valid, reason=r.rejection_reason,
                         flags=r.risk_flags, non_entry=r.non_entry_signal))
        if not r.detected or not r.setup_family_id:
            continue
        try:
            signal = monitor.confirmed_signal(observation, r.setup_family_id)
            if signal is None:
                continue
            family, tf, anchor, trigger, stop, result = signal
            event = trigger_event(stock, family, result.setup_id, tf, anchor, trigger, stop)
            if not captured(event):
                continue
            events.append(event)
            rows[-1]["event_id"] = event["event_id"]
            if ask:
                plan = monitor.confirmed_family(stock, observation, (family, epoch+10, ask, 1), epoch)
                if plan and ask > plan.trigger:
                    plans.append(plan)
        except (TypeError, ArithmeticError, KeyError, ValueError, IndexError) as error:
            rows[-1]["trigger_error"] = type(error).__name__
    try:
        micro = micro_signal(stock, frames, phase, at)
        if micro:
            trigger, stop, anchor = micro
            event = trigger_event(stock, "MICRO_PULLBACK", "P_MICRO_PULLBACK", "10s",
                                  anchor, trigger, stop)
        if micro and captured(event):
            events.append(event)
            # Prior readiness is reconstructed only from bars already closed
            # before the continuation. No historical-only route supplies an ask.
            veto = bool(risk_off)
            events[-1]["handoff"] = ("RISK_OFF" if veto else "CHART_ONLY" if not (facts and quote and ask)
                                      else "ASK_NOT_ABOVE_TRIGGER" if ask <= trigger else "SIM_CANDIDATE")
            if events[-1]["handoff"] == "SIM_CANDIDATE":
                prior = frames["10s"][-2].timestamp.astimezone(UTC)
                plans.append(Plan(stock, f"MICRO_PULLBACK:{prior}", selection.sources(stock),
                                  int(anchor.timestamp()), int(anchor.timestamp())+20,
                                  trigger, stop, ask, 1, family="MICRO_PULLBACK"))
    except (TypeError, ArithmeticError, KeyError, ValueError, IndexError) as error:
        rows.append(dict(id="P_MICRO_PULLBACK", trigger_error=type(error).__name__))
    context = observation[0].liquidity_context
    liquidity = dict(spread=context.spread, rvol=context.rvol, float_millions=context.float_millions)
    return dict(phase=phase, triggers=events, risk_off=risk_off, liquidity=liquidity,
                structure_study=structure_study(stock, frames, events, at), bars={k: len(v) for k, v in frames.items()}, patterns=rows), plans


def usable(row, direct=False, *, decision_at=None):
    q = (row.get("direct_quote") if direct else None) or row.get("first_complete")
    if (not isinstance(q, dict) or row.get("broker_error") or row.get("feed_conflict")
            or type(q.get("market_data_type")) is not int or q["market_data_type"] != 1):
        return None
    tick_raw = q.get("last_trade_epoch")
    if (type(tick_raw) not in (int, str) or not str(tick_raw).isascii()
            or not str(tick_raw).isdigit() or not 1 <= len(str(tick_raw)) <= 12):
        return None
    if any(type(item.get(k)) is not int or item[k] <= 0
           for item in (q, row) for k in ("request_id", "con_id")):
        return None
    if any(q[k] != row[k] for k in ("symbol", "con_id", "request_id")):
        return None
    at = stamp(q["frozen_utc"])
    tick = int(tick_raw)
    if not tick <= stamp(q["last_trade_epoch_received_utc"]).timestamp() <= at.timestamp() <= tick + 2:
        return None
    from src.market_data.ross_book_clock import book_rejection
    if q.get("book_source") == "TICK_BID_ASK" and book_rejection(q.get("book_market_utc"), at, at):
        return None
    if book_rejection(q.get("bid_received_utc"), q.get("ask_received_utc"), at):
        return None
    if decision_at is not None:
        # Queue time counts against both sides and the exchange clocks.
        if (book_rejection(at, at, decision_at)
                or book_rejection(q["bid_received_utc"], q["ask_received_utc"], decision_at)
                or decision_at.timestamp() > tick + 2
                or (q.get("book_source") == "TICK_BID_ASK"
                    and book_rejection(q["book_market_utc"], at, decision_at))):
            return None
    bid, ask = [Decimal(str(q[k])) * 100 for k in ("bid", "ask")]
    if not bid.is_finite() or not ask.is_finite() or not 1 < bid <= ask or any(x != int(x) for x in (bid, ask)):
        return None
    return at, int(bid), int(ask), dict(q, rank=row.get("rank"), receipt_kind="complete")


def historical_sweep(stock, pairs, base, start, finish=None):
    """Study every available 10s close in this slot. Never forward retrospective signals."""
    finish = finish or start + timedelta(seconds=900)
    tested = set()
    emitted = set()
    failures = 0
    causes = {}
    recovered = 0
    for pair in pairs:  # Earliest available response pair first.
        available = max(stamp(r["ended_utc"]) for r in pair.values())
        # The 1m request can predate a 10s close in the same minute.
        # chart() independently checks the last closed bar in each response.
        cutoff = stamp(pair["ten_second"]["requested_utc"])
        audit = dict(base, lane="E2_HISTORICAL_ONLY", decision_utc=available.isoformat(),
                     history_ids=[r["request_id"] for r in pair.values()])
        for item in pair["ten_second"]["items"]:
            try:
                end = int(item["date"]) + 10
                if (end in tested or end % 10 or not start.timestamp() < end <= finish.timestamp()
                        or end > cutoff.timestamp()):
                    continue
                clock = datetime.fromtimestamp(end, UTC)
                gaps = set()
                frames = chart(pair, available, cutoff=clock, historical_gaps=gaps)
                report, _ = review(stock, pair, clock, replay_bars=frames)
                tested.add(end)
                recovered += bool(gaps)
                evidence = dict(audit, idle_boundaries=sorted(gaps),
                                retained_bars={tf: len(bars) for tf, bars in frames.items()})
                detected = [r for r in report["patterns"] if r.get("detected") or r.get("trigger_error")]
                if detected:
                    yield dict(evidence, state="BAR_REVIEW", chart_utc=clock.isoformat(),
                               patterns=detected)
                for event in trigger_rows(dict(evidence, chart_utc=clock.isoformat()), report):
                    if event["event_id"] not in emitted and start < stamp(event["bar_close_utc"]) <= finish:
                        emitted.add(event["event_id"])
                        yield event
            except (ValueError, KeyError, ArithmeticError, TypeError, IndexError, OSError) as error:
                failures += 1
                reason = str(error)
                if reason not in {"no synchronized closed bars", "history unavailable at decision",
                                  "ambiguous history", "registry input rejected",
                                  "zero volume at 10s close", "zero volume at 1m close"}:
                    reason = type(error).__name__
                causes[reason] = causes.get(reason, 0) + 1
    yield dict(base, lane="E2_COVERAGE", state="MEASURED", evaluated_closes=len(tested),
               failure_reasons=causes, evaluated_after_idle_boundary=recovered,
               failed_attempts=failures, slot_start_utc=start.isoformat(), slot_end_utc=finish.isoformat())


def _abcd_closes(history, entry):
    """Retain completed ten-second closes for the opening ABCD comparison."""
    ny = ZoneInfo("America/New_York")
    day = entry.astimezone(ny)
    expire = day.replace(hour=10, minute=30, second=0, microsecond=0)
    records = {}
    for record in history:
        if record.get("kind") != "ten_second" or record.get("state") != "COMPLETE":
            continue
        try:
            requested, ended = (stamp(record[k]) for k in ("requested_utc", "ended_utc"))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not entry < requested <= ended < expire:
            continue
        for item in record.get("items") or ():
            try:
                raw = item["date"]
                if type(raw) not in (str, int) or not str(raw).isascii() or not str(raw).isdecimal():
                    continue
                opened = datetime.fromtimestamp(int(raw), UTC)
                if (opened < entry or opened.timestamp() % 10
                        or opened + timedelta(seconds=10) > requested):
                    continue
            except (KeyError, TypeError, ArithmeticError, ValueError, OSError):
                continue
            key = (record.get("connection_epoch"), opened)
            # Keep invalid or contradictory witnesses scoped to this close.
            # A later correction must never change an earlier decision.
            witness = None
            try:
                o, high, low, close = (Decimal(str(n)) for n in item["ohlc"])
                volume = Decimal(str(item["volume"]))
                values = (o, high, low, close, volume)
                if (all(n.is_finite() for n in values) and volume >= 0
                        and 0 < low <= min(o, close) <= max(o, close) <= high
                        and requested <= stamp(item["received_utc"]) <= ended):
                    witness = values
            except (KeyError, TypeError, ArithmeticError, ValueError):
                pass
            records.setdefault(key, []).append((ended, witness))

    def lookup(at, sample):
        if at >= expire:
            return None
        opened = datetime.fromtimestamp(int(at.timestamp()) // 10 * 10 - 10, UTC)
        rows = records.get((sample.get("connection_epoch"), opened), ())
        if not rows:
            return None
        bid_time = stamp(sample["bid_received_utc"])
        if (int(sample["last_trade_epoch"]) < opened.timestamp() + 10
                or ("connection_start_utc" in sample and opened < stamp(sample["connection_start_utc"]))):
            return None
        # The bid cannot precede the first completed report. Any conflicting
        # report known by the decision time invalidates the comparison.
        known = {bar for ended, bar in rows if ended <= at}
        if len(known) == 1 and None not in known and any(ended <= bid_time <= at for ended, _ in rows):
            return opened, known.pop()[3] * 100
        return None
    return lookup


def _latest_history(pairs, quote, at):
    ready = (p for p in pairs
             if p["ten_second"].get("connection_epoch") == quote.get("connection_epoch")
             and all(stamp(r["ended_utc"]) <= at for r in p.values()))
    return max(ready, key=lambda p: stamp(p["ten_second"]["requested_utc"]), default=None)


def experiments(quotes, context, evidence, previous_day, pins=(), capture_start=None, capture_windows=None, *, compare_direct=False):
    """Emit independent tests plus the explicitly conditional shadow chain."""
    windows = None
    if capture_windows is not None:
        windows = tuple((stamp(a), stamp(b)) for a, b in capture_windows)
        if (not windows or any(a >= b for a, b in windows)
                or any(prev[1] > nxt[0] for prev, nxt in zip(windows, windows[1:]))):
            raise ValueError("empty, overlapping or unordered capture windows")
    contracts = {}
    for r in [*context, *quotes]:
        contracts.setdefault((r["symbol"], r["con_id"]), ([], []))
    for r in context:
        if r["kind"] in ("minute", "ten_second") and r["state"] == "COMPLETE":
            contracts[r["symbol"], r["con_id"]][0].append(r)
    for row in quotes:
        contracts[row["symbol"], row["con_id"]][1].append(row)
    facts = {}
    for e in evidence:
        key = e["symbol"], e["con_id"], e["request_id"]
        # Never promote an ambiguous evidence join by last-write-wins.
        facts[key] = e if key not in facts else {}
    for (symbol, cid), (history, samples) in contracts.items():
        stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
        base = dict(symbol=symbol, con_id=cid, manual_symbol=symbol in pins,
                    execution_allowed=False, risk_service="FIXED_ONE_SHARE_FIXTURE")
        good, direct = [], []
        for row in samples:
            # Validate independently. A malformed direct receipt must not hide a
            # complete stop observation, nor can a direct tick qualify selection.
            try:
                value = usable(row)
            except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
                value = None
            if value:
                good.append(value)
            try:
                first = usable(row, direct=True) if row.get("direct_quote") else None
            except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
                first = None
            # A subscription request can freeze a direct tick before the
            # complete volume receipt. A later price can independently hit a stop.
            if first and (not value or first[0] != value[0]):
                first[3]["receipt_kind"] = "direct"
                direct.append(first)
            if value:
                direct.append(value)
        good.sort(key=lambda x: x[0])
        rotation = RotationStudy()
        direct.sort(key=lambda x: x[0])
        if not (history or symbol in pins or any(
                type(x.get("rank")) is int and 1 <= x["rank"] <= 5 for x in samples)):
            # E1 still accounts for ranked contracts outside the chart sample.
            for at, _, _, q in good:
                entry = facts.get((symbol, cid, q["request_id"]), {})
                yield dict(base, lane="E1_SELECTION", decision_utc=at.isoformat(),
                           request_id=q["request_id"], rank=q.get("rank"), **select(q, entry, context, previous_day, at, rotation=rotation))
            continue
        try:
            if compare_direct and direct:
                from src.strategies.ross_momentum.observation_management import compare_exits
                comparison = compare_exits(stock, direct)
                baseline = comparison["outcomes"]["TRAIL_1R"]
                yield dict(base, lane="E3_DIRECT_SIM", exit_comparison=comparison, **baseline)
            else:
                yield dict(base, lane="E3_DIRECT_SIM", **(simulate(stock, direct) if direct else
                                                          dict(state="NO_FRESH_CENT_QUOTE")))
        except Exception as exc:
            yield dict(base, lane="E3_DIRECT_SIM", state="ERROR", issue=type(exc).__name__)
        pairs = []
        valid = []
        for record in history:
            try:
                start = stamp(record["requested_utc"])
                end = stamp(record["ended_utc"])
                if end < start:
                    raise ValueError("response before request")
            except (KeyError, ValueError, TypeError, OverflowError):
                yield dict(base, lane="E2_SYMBOL", state="INVALID_HISTORY_CLOCK",
                           request_id=record.get("request_id"))
                continue
            valid.append((start, end, record))
        for requested, _, fast in valid:
            if fast["kind"] != "ten_second":
                continue
            slow = [(start, end, rec) for start, end, rec in valid
                    if rec["kind"] == "minute" and start <= requested
                    and rec.get("connection_epoch") == fast.get("connection_epoch")]
            if slow:
                # Compare actual instants, not ISO text with differing offsets.
                latest = max(start for start, _, _ in slow)
                minute = min((x for x in slow if x[0] == latest), key=lambda x: x[1])[2]
                pairs.append(dict(minute=minute, ten_second=fast))
        # Overlapping requests can complete out of order. Attribute the first
        # trigger to the first usable pair, regardless of input file ordering.
        pairs.sort(key=lambda pair: (max(stamp(r["ended_utc"]) for r in pair.values()),
                                     tuple(str(r.get("request_id")) for r in pair.values())))
        # Overlapping history requests can see the same closed bar. Retain all
        # review receipts, but report one independent trigger per source and bar.
        historical_events, symbol_events = set(), set()
        if windows or (pairs and capture_start):
            try:
                for lower, upper in windows or ((stamp(capture_start), None),):
                    for result in historical_sweep(stock, pairs, base, lower, upper):
                        if result["lane"] == "E2_TRIGGER":
                            historical_events.add(result["event_id"])
                        yield result
            except Exception as error:
                yield dict(base, lane="E2_COVERAGE", state="INCOMPLETE", issue=type(error).__name__)
        if not pairs:
            yield dict(base, lane="E2_SYMBOL", state="NO_COMPLETE_HISTORY_PAIR")
        for pair in pairs:
            at = max(stamp(r["ended_utc"]) for r in pair.values())
            audit = dict(base, lane="E2_SYMBOL", decision_utc=at.isoformat(),
                         history_ids=[r["request_id"] for r in pair.values()])
            try:
                report, _ = review(stock, pair, at, windows=windows)
                yield dict(audit, state="EVALUATED", **report)
                yield from trigger_rows(audit, report, symbol_events)
            except Exception as exc:
                yield dict(audit, state="HISTORY_OR_REGISTRY_BLOCK", issue=str(exc)[:140])
                # Retrospective pattern study only. Never feed it to sequential decisions.
                try:
                    anchor = min(stamp(r["requested_utc"]) for r in pair.values())
                    for r in pair.values():
                        if stamp(r["requested_utc"]) > stamp(r["ended_utc"]):
                            raise ValueError("invalid request time")
                    bars = chart(pair, at, cutoff=anchor)
                    report, _ = review(stock, pair, anchor, replay_bars=bars, windows=windows)
                    yield dict(audit, lane="E2_HISTORICAL_ONLY", state="EVALUATED",
                               chart_utc=anchor.isoformat(), **report)
                    yield from trigger_rows(dict(audit, lane="E2_HISTORICAL_ONLY",
                                                 chart_utc=anchor.isoformat()), report, historical_events)
                except Exception as error:
                    yield dict(audit, lane="E2_HISTORICAL_ONLY", state="BLOCKED", issue=str(error)[:140])
        if not good:
            yield dict(base, lane="E1_E2_E3_SHADOW", state="NO_FRESH_COMPLETE_QUOTE")
        # An observed chart trigger can precede a tradable ask. Deduplicate
        # the observation separately from the SIM admission or risk veto.
        sequential_events, seen = set(), set()
        for i, (at, bid, ask, q) in enumerate(good):
            audit = dict(base, lane="E1_E2_E3_SHADOW", decision_utc=at.isoformat(),
                         request_id=q["request_id"])
            e = facts.get((symbol, cid, q["request_id"]), {})
            try:
                decision = select(q, e, context, previous_day, at, rotation=rotation)
                yield dict(audit, lane="E1_SELECTION", rank=q.get("rank"), **decision)
                if decision["state"] != "SELECTED":
                    yield dict(audit, **decision)
                    # A single unknown catalyst is useful chart research. It
                    # cannot create an entry or supply a price to the planner.
                    pillars = decision["pillars"]
                    if (e.get("catalyst", {}) and isinstance(e["catalyst"], dict)
                            and e["catalyst"].get("status") == "UNKNOWN"
                            and set(decision["reasons"]) <= {"REVIEW_NOT_READY", "CATALYST_UNKNOWN"}
                            and all(v["status"] == "PASS" for k, v in pillars.items() if k != "catalyst")):
                        prior = _latest_history(pairs, q, at)
                        if prior:
                            try:
                                chart_review, _ = review(stock, prior, at, windows=windows)
                            except (KeyError, ValueError, TypeError, ArithmeticError):
                                continue
                            yield dict(audit, lane="CATALYST_UNKNOWN_STUDY", state="CHART_ONLY",
                                       history_ids=[r["request_id"] for r in prior.values()],
                                       **chart_review)
                    continue
                audit.update({k: decision[k] for k in ("gain_pct","volume","rvol","float_shares")})
                pair = _latest_history(pairs, q, at)
                if not pair:
                    yield dict(audit, state="NO_PRIOR_HISTORY")
                    continue
                audit["history_ids"] = [r["request_id"] for r in pair.values()]
                report, plans = review(stock, pair, at, ask,
                                       (decision["gain_pct"], decision["rvol"], decision["float_shares"]/1e6), quote=q, windows=windows)
                vetoed = {e["event_id"] for e in report["triggers"] if e.get("handoff") == "RISK_OFF"}
                seen.update(vetoed)
                # Preserve the veto even when the registry suppresses a
                # canonical trigger entirely. Never treat this as no pattern.
                if report["risk_off"]:
                    plans = []
                    state = "RISK_OFF"
                else:
                    # Volume can freeze a complete receipt after the candle
                    # closes even though either side of the book predates it.
                    book_at = min(stamp(q[k + "_received_utc"]) for k in ("bid", "ask"))
                    waiting = set()
                    for event in report["triggers"]:
                        if book_at < stamp(event["bar_close_utc"]):
                            waiting.add(event["family"])
                            event["handoff"] = "WAIT_POST_CLOSE_QUOTE"
                    plans = [plan for plan in plans if plan.family not in waiting]
                    state = ("CONFIRMED" if plans else "WAIT_POST_CLOSE_QUOTE" if waiting
                             else "NO_CONFIRMED_TRIGGER")
                yield dict(audit, state=state, **report)
                yield from trigger_rows(audit, report, sequential_events)
                ids = {e["family"]: e["event_id"] for e in report["triggers"]}
                for plan in plans:
                    if ids[plan.family] not in seen:
                        seen.add(ids[plan.family])
                        # Once admitted, protection does not wait for another
                        # volume receipt or a second pass through selection.
                        path = [good[i]] + [x for x in direct if x[0] > at]
                        outcome = simulate(stock, path, plan)
                        if (plan.family == "ABCD" and report["phase"] == "RTH_OPEN"
                                and outcome.get("entry_id") is not None
                                and any(e["family"] == "ABCD" and e["timeframe"] == "10s"
                                        for e in report["triggers"])):
                            try:
                                outcome["abcd_comparison"] = simulate(
                                    stock, path, plan, abcd_closes=_abcd_closes(history, at))
                            except (ValueError, ArithmeticError, RuntimeError, KeyError, TypeError) as exc:
                                outcome["abcd_comparison"] = dict(state="BLOCKED", issue=type(exc).__name__)
                        yield dict(audit, lane="SEQUENTIAL_SIM", event_id=ids[plan.family], **outcome)
            except Exception as exc:
                yield dict(audit, state="BLOCKED", issue=str(exc)[:140])
