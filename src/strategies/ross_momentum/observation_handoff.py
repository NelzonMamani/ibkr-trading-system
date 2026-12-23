"""Replay one archived focus stream. No order transport, cash authority or live admission."""
from decimal import Decimal

from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import _bound, _manage, compare_exits, minute_macd
from src.strategies.ross_momentum.observation_replay import review, stamp, usable
from src.strategies.ross_momentum.observation_selection import select
from src.strategies.ross_momentum.observation_stream import ClosedTradeStream


def _entry_context(bars):
    """Only closed, consecutive 10s candles preceding the simulated entry."""
    from src.strategies.ross_momentum.patterns.pattern_inputs import _macd, _vwap
    start = len(bars) - 1
    while start > 0 and (bars[start].timestamp - bars[start-1].timestamp).total_seconds() == 10:
        start -= 1
    window = bars[start:]
    last = window[-1]
    volumes = {"green": 0, "red": 0, "flat": 0}
    for bar in window[-6:]:
        direction = "green" if bar.close > bar.open else "red" if bar.close < bar.open else "flat"
        volumes[direction] += int(bar.volume)
    # 26 slow periods plus 8 more observations for the 9-period signal.
    macd = _macd([float(b.close) for b in window]) if len(window) >= 34 else None
    return dict(timeframe="10s", consecutive_bars=len(window), last_open_utc=last.timestamp.isoformat(),
                close=float(last.close), window_vwap=_vwap(window), macd=macd,
                volume_bars=min(6, len(window)), directional_raw_volume=volumes)


def _focus_quote(stock, sample, *, direct):
    """Require a timed live subscription for V5, including direct exit receipts."""
    try:
        tick = usable(sample, direct=direct)
        if not tick:
            return None
        q = tick[3]
        if (q.get("broker_error") or q.get("feed_conflict") not in (None, "", False, "False")
                or not all(k in q for k in ("connection_epoch", "stream_id", "market_data_type_received_utc"))
                or not _bound(stock, tick)):
            return None
        return tick
    except (KeyError, TypeError, ValueError, ArithmeticError, OSError):
        return None


def stream_outcomes(symbol, cid, journal, quotes, context, evidence, previous_day, *, include_probes=False):
    """Consume replay_windows' scoped rows. Rebuild candles instead of trusting saved levels."""
    stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
    direct, complete, facts = [], {}, {}
    for fact in evidence:
        key = fact["request_id"]
        facts[key] = fact if key not in facts else {}
    for sample in quotes:
        # A damaged direct receipt cannot hide a separately valid complete
        # stop observation. Only the complete receipt can qualify entry.
        book = _focus_quote(stock, sample, direct=False)
        tick = _focus_quote(stock, sample, direct=True) if sample.get("direct_quote") else None
        if tick and (not book or tick[0] != book[0]):
            # A subscription can freeze its direct quote before volume.
            # Keep the later complete bid eligible for protection on the same ID.
            direct.append((*tick[:3], dict(tick[3], receipt_kind="direct")))
        if book:
            direct.append(book)
            q = book[3]
            key = (q["connection_epoch"], book[0], str(q["stream_id"]))
            complete[key] = book if key not in complete else None

    direct.sort(key=lambda tick: tick[0])
    active, pending, consumed = {}, {}, set()
    admitted = set()
    journal = tuple(journal)
    for index, row in enumerate(journal):
        epoch, rid = row["connection_epoch"], row["request_id"]
        ident = epoch, rid
        if (type(epoch) is not int or type(rid) is not int or type(row["con_id"]) is not int
                or (row["symbol"], row["con_id"]) != (symbol, cid)
                or row.get("execution_allowed") is not False):
            raise ValueError("invalid focus identity")
        kind = row["kind"]
        if kind == "REQUEST":
            if ident in active:
                raise ValueError("reused stream ID")
            active[ident] = ClosedTradeStream(symbol, cid, rid, epoch)
            continue
        stream = active.get(ident)
        if not stream:
            continue  # Capture started mid-subscription. No joined provenance.
        if kind in ("CANCEL", "IB_ERROR"):
            active[ident] = None
        elif kind == "TRADES_5S":
            try:
                receipt = stream.push(rid, epoch, int(row["start"]), *map(float, row["ohlc"]),
                                      Decimal(row["volume"]), row["received_utc"])
                if include_probes and receipt and receipt.get("first_pullback_probe"):
                    yield dict(lane="E2_PULLBACK_STUDY", symbol=symbol, con_id=cid,
                               connection_epoch=epoch, request_id=rid, execution_allowed=False,
                               probe=receipt["first_pullback_probe"], state=receipt["pullback_at_10s"],
                               reversal_study=receipt.get("reversal_study"),
                               evaluated_utc=receipt["received_utc"])
                elif include_probes and receipt and receipt.get("reversal_study"):
                    yield dict(lane="E2_REVERSAL_STUDY", symbol=symbol, con_id=cid,
                               connection_epoch=epoch, request_id=rid, execution_allowed=False,
                               state=receipt["reversal_study"]["status"],
                               reversal_study=receipt["reversal_study"],
                               evaluated_utc=receipt["received_utc"])
            except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
                # Capture journals raw callbacks before validation. Only a conflict
                # poisons the subscription. A rejected bar still leaves a gap.
                if stream.conflicted:
                    active[ident] = None
        elif kind == "CHART_REVIEW" and not row["risk_off"]:
            # Ignore a review whose raw close was never available at decision time.
            try:
                stream.frames_at(row["decision_utc"])
            except (ValueError, TypeError, KeyError):
                continue
            for event in row["triggers"]:
                key = (ident, event["event_id"])
                pending[key] = (event, row) if key not in pending else None
        elif kind in ("STOP_ALREADY_BREACHED", "NO_FRESH_BOOK", "SESSION_ENDED"):
            pending.pop((ident, row["event_id"]), None)
        elif kind == "FRESH_BOOK_STUDY":
            key = (ident, row["event_id"])
            match = pending.pop(key, None)
            if not match or key in consumed or row["event_id"] in admitted:
                continue
            consumed.add(key)
            event, chart = match
            audit = dict(lane="FOCUS_STREAM_SIM", symbol=symbol, con_id=cid,
                         event_id=event["event_id"], execution_allowed=False, decision_utc=row["frozen_utc"],
                         risk_service="FIXED_ONE_SHARE_FIXTURE", connection_epoch=epoch)
            book = complete.get((epoch, stamp(row["frozen_utc"]), str(row["quote_id"])))
            if not book:
                yield dict(audit, state="NO_BOUND_COMPLETE_QUOTE")
                continue
            at, bid, ask, q = book
            close, finished = stamp(event["bar_close_utc"]), stamp(chart["finished_utc"])
            if (not close <= stamp(chart["decision_utc"]) <= finished <= at
                    or (at-close).total_seconds() >= 10 or chart["bar_close_utc"] != event["bar_close_utc"]
                    or (bid, ask) != (row["bid_cents"], row["ask_cents"])
                    or min(stamp(q[k+"_received_utc"]) for k in ("ask", "bid", "last_trade_epoch")) < finished
                    or not stamp(q["requested_utc"]) <= stamp(q["market_data_type_received_utc"]) <= at):
                yield dict(audit, state="BOOK_MISMATCH")
                continue
            # Measure only a bound book. Selection may still reject the symbol.
            review_at = stamp(chart["decision_utc"])
            complete_at = max(stamp(q[k+"_received_utc"]) for k in ("ask", "bid", "last_trade_epoch"))
            audit["entry_timing"] = dict(
                close_to_review_s=(review_at-close).total_seconds(),
                review_s=(finished-review_at).total_seconds(),
                review_to_book_s=(complete_at-finished).total_seconds(),
                book_to_snapshot_s=(at-complete_at).total_seconds(),
                close_to_snapshot_s=(at-close).total_seconds())
            decision = select(q, facts.get(q["request_id"], {}), context, previous_day, at)
            audit["ross_preferences"] = decision.get("ross_preferences")
            if decision["state"] != "SELECTED":
                yield dict(audit, state=decision["state"], reasons=decision["reasons"])
                continue
            try:
                frames = stream.frames_at(at.isoformat())
                report, plans = review(stock, {}, at, ask,
                    (decision["gain_pct"], decision["rvol"], decision["float_shares"]/1e6),
                    replay_bars=frames, quote=q)
            except (ValueError, TypeError, ArithmeticError, KeyError):
                yield dict(audit, state="STREAM_HISTORY_BLOCKED")
                continue
            matches = [p for p in plans if p.family == event["family"] and p.trigger == event["trigger_cents"]
                       and p.stop == event["stop_cents"] and ask > p.trigger and bid > p.stop]
            keys = ("event_id", "family", "setup_id", "timeframe", "bar_close_utc", "trigger_cents", "stop_cents")
            if (report["risk_off"] or len(matches) != 1
                    or not any(all(e[k] == event[k] for k in keys) for e in report["triggers"])):
                yield dict(audit, state="SIGNAL_NOT_RECONFIRMED")
                continue
            path = [book] + [tick for tick in direct if tick[0] > at]
            comparison = compare_exits(stock, path, matches[0], include_3r=True)
            outcome = dict(comparison["outcomes"]["TRAIL_1R"])
            outcome["exit_comparison"] = comparison
            outcome["entry_context"] = _entry_context(frames["10s"])
            outcome["structure_study"] = report["structure_study"]
            outcome["entry_context"]["minute_macd"] = minute_macd(frames.get("1m", ()), at)
            # A trigger identifies the contract, family, timeframe and close.
            # Changing subscriptions or reconnecting does not create a new cross.
            if outcome.get("entry_id") is not None:
                admitted.add(event["event_id"])
                from itertools import islice
                for field, volume_mode in (("candle_exit_study", False), ("red_volume_study", True)):
                    outcome[field] = _candle_study(
                        stock, path, matches[0], stream.snapshot(), islice(journal, index + 1, None),
                        volume_mode=volume_mode)
                outcome["tutorial_exits"] = {
                    mode: _candle_study(stock, path, matches[0], stream.snapshot(),
                                        islice(journal, index + 1, None), tutorial=mode)
                    for mode in ("FAILED_BREAK", "LOWER_LOW", "PREVIOUS_GREEN", "DEVELOPING_TAIL",
                                 "GREEN_SLOWDOWN")}
                studies = [outcome[k] for k in ("candle_exit_study", "red_volume_study")]
                outcome["candle_pair_complete"] = all(
                    r["state"] == "FLAT" and not r["missing_observation_seconds"]
                    and not r["reconnect_count"] and r["coverage"] == "OBSERVED"
                    and not r.get("no_reference") for r in studies)
                outcome["exit_review"] = _paired_review(outcome)
            yield dict(audit, **outcome)


def _candle_study(stock, path, plan, stream, rows, *, volume_mode=False, tutorial=None):
    """Independent 5s/10s replay hypothesis. No inferred depth, timed exit or 2R cap."""
    from collections import deque
    from .strategy_policy import POLICY_V2
    policy = POLICY_V2.momentum_weakness_and_exit.volume_dominance
    threshold = Decimal(str(policy.red_vs_impulse_green_volume_bail_ratio))
    # Use the largest green of the previous six complete post-entry slots.
    # Never extrapolate the first five seconds to a full candle.
    greens = deque(maxlen=6)
    entry = path[0][0]
    info = dict(execution_allowed=False, depth="UNAVAILABLE", wick_threshold=0.5,
                timeframe="10s", evaluated=0, coverage="NO_COMPLETE_BAR")
    if volume_mode:
        info.update(policy="RED_VOLUME_OR_TAIL", ratio_threshold=float(threshold),
                    no_reference=0, light_red_held=0)
    green_run = deque(maxlen=3)
    previous_low = None
    if tutorial:
        info.update(policy=tutorial, no_reference=0)
    pending = None
    expected = ((int(entry.timestamp()) + 9) // 10) * 10
    if expected < entry.timestamp():
        expected += 10

    if tutorial == "FAILED_BREAK":
        # The first complete 5s interval can start before the first full 10s.
        from math import ceil
        expected = ceil(entry.timestamp()/5)*5

    first_start = expected
    accepted = {}

    def check(later, sample):
        nonlocal pending, expected, previous_low
        if info["coverage"] in ("INTERRUPTED", "GAP"):
            return
        if sample["connection_epoch"] != stream.epoch:
            info["coverage"] = "INTERRUPTED"
            return
        bid_at = stamp(sample["bid_received_utc"])
        candidate = None
        while True:
            if pending is None:
                pending = next(rows, None)
            if pending is None:
                if candidate:
                    return candidate
                if later.timestamp() >= expected + 10:
                    info["coverage"] = "GAP"
                return
            row = pending
            if (row["connection_epoch"], row["request_id"]) != (stream.epoch, stream.request_id):
                pending = None
                continue
            if row["kind"] not in ("TRADES_5S", "CANCEL", "IB_ERROR"):
                pending = None
                continue
            try:
                received = stamp(row["received_utc"])
                if received > bid_at or (received == bid_at and row["kind"] == "TRADES_5S"):
                    return candidate
                pending = None
                if row["kind"] != "TRADES_5S":
                    info["coverage"] = "INTERRUPTED"
                    return
                start = int(row["start"])
                if start < first_start:
                    continue
                signature = (tuple(Decimal(str(v)) for v in row["ohlc"]), Decimal(row["volume"]))
                if start < expected:
                    if accepted.get(start) != signature:
                        info["coverage"] = "INTERRUPTED"
                        return
                    continue
                if start != expected:
                    info["coverage"] = "GAP"
                    return
                bar = stream.push(stream.request_id, stream.epoch, start, *map(float, row["ohlc"]),
                                  Decimal(row["volume"]), row["received_utc"])
                accepted[start] = signature
                expected += 5
            except (KeyError, TypeError, ArithmeticError, ValueError, OverflowError):
                info["coverage"] = "INTERRUPTED"
                return
            if candidate:
                continue
            early = start % 10 == 0 or tutorial == "FAILED_BREAK"
            if early and not (volume_mode or tutorial):
                continue
            if not early and not bar:
                greens.append(0)
                green_run.clear()
                previous_low = None
                continue
            volume = int(Decimal(row["volume"])) if early else bar["volume"]
            if not volume:
                continue
            prices = row["ohlc"] if early else bar["ohlc"]
            o, h, l, c = (Decimal(str(value)) for value in prices)
            wick = (h - max(o, c)) / (h - l) if h > l else Decimal(0)
            reference = max(greens, default=0)
            prior_low = previous_low
            if tutorial == "PREVIOUS_GREEN":
                reference = next((v for v in reversed(greens) if v), 0)
            if not early:
                previous_low = l
                greens.append(volume if c > o else 0)
                info["evaluated"] += 1
                info["coverage"] = "OBSERVED"
            reason = None
            if tutorial:
                info["coverage"] = "OBSERVED"
                info["samples"] = info.get("samples", 0) + 1
                if tutorial == "FAILED_BREAK":
                    # A confirmed entry ask already exceeded the trigger. Require
                    # an actual traded push before calling a rejection.
                    level = Decimal(plan.trigger) / 100
                    if start + 5 - entry.timestamp() <= 15:
                        if h > level:
                            info["traded_above"] = True
                        if info.get("traded_above") and c <= level:
                            reason = "FAILED_BREAK"
                elif tutorial == "LOWER_LOW":
                    if prior_low is not None and l < prior_low:
                        reason = "LOWER_LOW"
                elif tutorial == "PREVIOUS_GREEN" and c < o:
                    if reference and volume > reference:
                        reason = "PREVIOUS_GREEN"
                    elif not reference and not early:
                        info["no_reference"] += 1
                elif tutorial == "GREEN_SLOWDOWN" and not early:
                    # Study only. Shrinking bodies during rising closes.
                    if c > o:
                        green_run.append((c-o, c))
                    else:
                        green_run.clear()
                    if len(green_run) == 3:
                        a, b, d = green_run
                        if a[0] > b[0] > d[0] and a[1] < b[1] < d[1]:
                            reason = "GREEN_SLOWDOWN"
                            info["green_bodies"] = [float(body) for body, _ in green_run]
                elif tutorial == "DEVELOPING_TAIL" and wick >= Decimal("0.5"):
                    reason = "DEVELOPING_TAIL"
            elif c < o and not volume_mode:
                reason = "RED_CLOSE"
            elif c < o and reference and volume >= threshold * reference:
                reason = "HEAVY_RED_5S" if early else "HEAVY_RED_10S"
            elif not early and wick >= Decimal("0.5"):
                reason = "TOPPING_TAIL"
            elif c < o and not early:
                info["light_red_held" if reference else "no_reference"] += 1
            if reason:
                if later.timestamp() - (start + 5) >= 10:
                    info["coverage"] = "GAP"
                    return
                info["coverage"] = "OBSERVED"
                details = {}
                if tutorial:
                    # Snapshot at signal receipt, before examining any later journal row.
                    minutes = stream.minutes_at(received.isoformat())
                    details["signal_minute_macd"] = minute_macd(minutes, received)
                    details["bar_delivery_s"] = received.timestamp() - (start + 5)
                    details["signal_to_bid_s"] = (bid_at - received).total_seconds()
                    details["bid_to_snapshot_s"] = (later - bid_at).total_seconds()
                candidate = dict(**details, candle_reason=reason, upper_wick_ratio=float(wick),
                                 prior_low=float(prior_low) if prior_low is not None else None,
                                 trigger_cents=plan.trigger,
                                 signal_received_utc=received.isoformat(),
                                 signal_volume=volume, reference_green_volume=reference or None,
                                 red_close=c < o, signal_interval_seconds=5 if early else 10,
                                 bar_close_utc=None if early else bar["bar_close_utc"])

    result = _manage(stock, path, plan, None, "CANDLE", explain=True, candle_exit=check)
    if tutorial:
        info["observed_exit"] = bool(result.get("exit_reason") == tutorial)
        info["comparison_ready"] = bool(result["state"] == "FLAT"
            and info["coverage"] == "OBSERVED" and not info["no_reference"]
            and not result["missing_observation_seconds"] and not result["reconnect_count"])
    if result["state"] == "FLAT":
        result["gross_r"] = result["gross_cents"] / result["initial_risk_cents"]
        result["hold_seconds"] = (stamp(result["exit_utc"]) - entry).total_seconds()
    return dict(result, **info)


def _paired_review(outcome):
    """Only compare exits from one complete protected entry. No policy election."""
    result = dict(execution_allowed=False, status="INCOMPLETE", policies={})
    if not outcome["candle_pair_complete"] or outcome["exit_comparison"]["state"] != "MATCHED":
        return result
    paths = dict(outcome["exit_comparison"]["outcomes"],
                 RED_CLOSE_OR_TAIL=outcome["candle_exit_study"],
                 RED_VOLUME_OR_TAIL=outcome["red_volume_study"])
    keys = ("entry_id", "entry_utc", "entry_connection_epoch", "ask_cents", "stop_cents",
            "initial_risk_cents", "shares")
    if any(any(r.get(k) != outcome.get(k) for k in keys) for r in paths.values()):
        return dict(result, status="DIFFERENT_ENTRY")
    risk = outcome["initial_risk_cents"]
    for mode, row in paths.items():
        peak = row["highest_bid_cents"]
        gross = row["bid_cents"] - row["ask_cents"]
        result["policies"][mode] = dict(
            exit_reason=row["exit_reason"],
            hold_seconds=(stamp(row["exit_utc"]) - stamp(row["entry_utc"])).total_seconds(),
            gross_r=gross/risk, giveback_r=(peak-row["bid_cents"])/risk,
            adverse_r=max(0, row["ask_cents"]-row["lowest_bid_cents"])/risk,
            one_cent_worse_r=(gross-1)/risk)
    left, right = paths["RED_CLOSE_OR_TAIL"], paths["RED_VOLUME_OR_TAIL"]
    return dict(result, status="MATCHED",
                volume_minus_close_r=(right["bid_cents"]-left["bid_cents"])/risk,
                extra_hold_seconds=(stamp(right["exit_utc"])-stamp(left["exit_utc"])).total_seconds())
