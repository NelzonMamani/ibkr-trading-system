"""Read a sealed P01 journal. Never issue orders or update strategy settings."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path

from src.core.ross_research_routes import source as route_source
from tools.ross.paper_receipts import reconcile
from tools.ross.first_touch import FirstTouch, aggregate
from tools.ross.quote_readiness import readiness
from tools.ross.paired_metrics import paired_metrics
from tools.ross.paper_bid_review import review_bid
from src.market_data.candidate_identity import CandidateIdentity
from src.market_data.ross_book_clock import book_rejection
from src.strategies.ross_momentum.observation_management import compare_exits


def clock(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("missing timezone")
    return result


def cents(value):
    n = Decimal(str(value)) * 100
    if not n.is_finite() or n <= 0 or n != n.to_integral_value():
        raise ValueError("unusable cents")
    return int(n)


def supplemental_book(d, seq, now, fields, signal_time):
    """Atomic fallback for research only. A size update never refreshes a price."""
    from src.strategies.ross_momentum.focus_bidask import paired_quote
    sample = d.get("value")
    if (not isinstance(sample, dict) or "market_timestamp" not in fields
            or d.get("continuous") is not True or d.get("confirmed") is not True
            or d.get("tick_type") != "BidAsk" or type(d.get("pair_request")) is not int
            or d["pair_request"] == d["request"] or sample.get("id") != d["pair_request"]
            or sample.get("received") != d.get("received_at")):
        return None
    source = dict(symbol=d["symbol"], con_id=d["con_id"], stream_id=d["request"],
                  connection_epoch=d["epoch"], market_data_type=d["feed"],
                  requested_utc=d["requested_at"], market_data_type_received_utc=d["feed_at"])
    for side in ("bid", "ask"):
        if side in fields:
            source[side+"_received_utc"] = fields[side][0].isoformat()
    book = paired_quote(source, sample, now)
    tt, trade = fields["market_timestamp"]
    if (not book or (now-trade).total_seconds()>2 or clock(d["received_at"]) < tt
            or (signal_time and clock(book["book_market_utc"]) <= signal_time)):
        return None
    # The journal already binds all three fields to the same paper_stream.
    # Avoid mixing the archive-only connection clock with journal identities.
    for k in ("connection_epoch", "stream_id", "requested_utc"):
        book.pop(k)
    book.update(request_id=seq, frozen_utc=now.isoformat(), new_bid=True,
                paper_stream=(d["epoch"],d["request"]), last_trade_epoch=int(trade.timestamp()),
                last_trade_epoch_received_utc=tt.isoformat())
    return now, cents(sample["bid"]), cents(sample["ask"]), book


def books(events, signal_time=None):
    """Never borrow a field from another request, connection or delayed feed."""
    fields = {}
    for seq, now, d in events:
        if d.get("interrupted"):
            break
        name = d.get("field")
        if name == "paired_book":
            try:
                pair = supplemental_book(d, seq, now, fields, signal_time)
                if pair:
                    yield pair
            except (ValueError, KeyError, TypeError, ArithmeticError, OverflowError):
                pass
            continue
        if name not in ("bid", "ask", "market_timestamp"):
            continue
        if not fields and d.get("confirmed") is not True:
            continue
        try:
            received, feed_at = clock(d["received_at"]), clock(d["feed_at"])
            if (d.get("confirmed") is not True or d.get("feed") != 1
                    or d["tick_type"] != {"bid": 1, "ask": 2, "market_timestamp": 45}[name]
                    or not feed_at <= received <= now
                    or (name in fields and fields[name][0] > received)):
                break
            value = clock(d["value"]) if name == "market_timestamp" else cents(d["value"])
            if name == "market_timestamp" and value > received:
                break
            fields[name] = received, value
            if len(fields) < 3:
                continue
            bt, bid = fields["bid"]
            at, ask = fields["ask"]
            tt, trade = fields["market_timestamp"]
            if bid <= 1 or bid > ask or book_rejection(bt, at, now) or (now-trade).total_seconds() > 2:
                continue
            yield (now, bid, ask, dict(symbol=d["symbol"], con_id=d["con_id"], request_id=seq,
                   new_bid=name == "bid",
                   paper_stream=(d["epoch"], d["request"]) if d.get("continuous") is True else None,
                   frozen_utc=now.isoformat(), bid_received_utc=bt.isoformat(), ask_received_utc=at.isoformat(),
                   market_data_type=1, market_data_type_received_utc=feed_at.isoformat(),
                   last_trade_epoch=int(trade.timestamp()), last_trade_epoch_received_utc=tt.isoformat()))
        except (ValueError, ArithmeticError, KeyError, TypeError, OverflowError):
            break


def trial(signal, when, tape, contracts=None, streams=None):
    symbol = signal["symbol"]
    try:
        stop = cents(signal["stop_loss_price"])
    except (KeyError, ValueError, ArithmeticError, TypeError):
        return dict(state="NO_STRUCTURAL_STOP")
    # Only one contemporaneous instrument and subscription may supply the entry.
    if contracts is not None and symbol not in contracts:
        return dict(state="NO_FOCUS_CONTRACT")
    bound = None
    if streams is not None:
        stream = streams.get(symbol)
        if not isinstance(stream, dict):
            return dict(state="NO_FOCUS_STREAM")
        bound = stream.get("con_id"), stream.get("epoch"), stream.get("request")
        if (not all(type(x) is int and x > 0 for x in bound)
                or not contracts or contracts.get(symbol) != bound[0]):
            return dict(state="STREAM_MISMATCH")
    candidates = defaultdict(list)
    for seq, now, d in tape:
        if contracts is not None and d.get("con_id") != contracts[symbol]:
            continue
        if now <= when:
            continue
        key = d.get("con_id"), d.get("epoch"), d.get("request")
        if bound and (key != bound or d.get("continuous") is not True):
            continue
        if all(type(x) is int and x > 0 for x in key):
            candidates[key].append((seq, now, d))
    eligible = []
    # A bound continuous book has precedence over simultaneous scanner snapshots.
    continuous = {key for key, events in candidates.items()
                  if (events[0][1]-when).total_seconds() <= 2 and events[0][2].get("continuous") is True}
    for key, events in candidates.items():
        if continuous and key not in continuous:
            continue
        if (events[0][1]-when).total_seconds() > 2:
            continue
        path = books(events, when)
        first = next(path, None)
        if first and (first[0]-when).total_seconds() <= 2 and all(
                clock(first[3][k]) > when for k in ("bid_received_utc", "ask_received_utc")):
            eligible.append((key, first, path))
    if len(eligible) != 1:
        return dict(state="AMBIGUOUS_BOOK" if eligible else "NO_FRESH_BOOK")
    (cid, epoch, request), first, rest = eligible[0]
    if signal.get("entry_price") is not None:
        try:
            cap = cents(signal["entry_price"])
        except (ValueError, ArithmeticError, TypeError):
            return dict(state="INVALID_ENTRY_PRICE")
        if first[2] > cap:
            return dict(state="ASK_ABOVE_ENTRY")
    stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
    study = compare_exits(stock, [first, *rest], direct_stop_cents=stop,
                          include_liquidity=True, include_3r=True)
    protection = touch = None
    state = study["state"]
    if continuous and state != "ENTRY_BLOCKED":
        protection = review_bid(stock, first, candidates[(cid, epoch, request)],
                                study["outcomes"]["FIXED_2R"], epoch, request, stop)
        # Continue testing the 3R hypothesis even if the fixed 2R comparison closed.
        from tools.ross.adaptive_trail import AdaptiveTrail
        adaptive = AdaptiveTrail(first[0], first[2], stop)
        tracker = FirstTouch(first[0], first[2], stop)
        path = []
        monitor = review_bid(stock, first, candidates[(cid, epoch, request)], {}, epoch, request, stop,
                             tracker=tracker, adaptive=adaptive, path=path)
        touch = dict(tracker.snapshot(), monitor=monitor["state"], adaptive_trail=adaptive.snapshot())
        from tools.ross.protection_study import experiments
        try:
            trigger = cents(signal.get("trigger_level"))
        except (ValueError, TypeError, ArithmeticError):
            trigger = None
        if trigger is not None and not stop < trigger <= first[2]:
            trigger = None
        if monitor["state"] not in ("INTERRUPTED", "INVALID_RECEIPT", "NO_REQUEST_CLOCK"):
            touch["protection"] = experiments(first[0], first[2], stop, trigger, path)
            from tools.ross.setup_exits import bid_grid
            touch["parallel"] = {}
            for horizon in (30, 60, 120):
                grid = bid_grid(first[0], first[2], stop, path, horizon)
                grid.update(experiments(first[0], first[2], stop, trigger, path, horizon))
                if trigger is None:
                    grid["FAILED_BREAK"] = dict(state="NO_TRIGGER", execution_allowed=False)
                touch["parallel"][str(horizon)] = grid
            if trigger is None:
                touch["protection"]["FAILED_BREAK"] = dict(state="NO_TRIGGER", execution_allowed=False)
        # A missed stop invalidates the paired result. Never claim a callback fill.
        if state == "MATCHED" and protection["state"] == "STOP_OBSERVED" and not protection["same_sample"]:
            state = "PROTECTION_DIVERGED"
        elif state == "MATCHED" and protection["state"] in ("INTERRUPTED", "INVALID_RECEIPT"):
            state = "PROTECTION_UNVERIFIED"
    return dict(con_id=cid, epoch=epoch, request=request, state=state, bid_review=protection, first_touch=touch,
                continuous=bool(continuous),
                entry_book_source=first[3].get("book_source","PRIMARY"),
                entry_utc=first[0].isoformat(), policies=study["outcomes"])


def review(path):
    tape = defaultdict(list)
    receipts = []
    admission = []
    funnel = Counter()
    selections, signals, seen = {}, [], set()
    coverage = {}
    interruptions = 0
    disabled_at = None
    retired = defaultdict(list)
    run = last = None
    ended = False
    with Path(path).open(encoding="utf8") as f:
        for seq, line in enumerate(f, 1):
            row = json.loads(line)
            kind, d, now = row["event"], row["data"], clock(row["received"])
            if seq == 1:
                if kind != "START" or d.get("schema") != 1:
                    raise ValueError("missing start")
                run = row["run"]
            if (not run or run != row["run"] or row["mode"] != "PAPER" or ended
                    or (seq > 1 and kind == "START") or (last and now < last)):
                raise ValueError("inconsistent journal")
            last = now
            if kind == "END":
                ended = d.get("incomplete") is False
                if not ended:
                    raise ValueError("incomplete recording")
            elif kind == "SELECTION":
                selections[d["cycle"]] = d
                evaluated = set(d.get("evaluated", []))
                funnel["evaluated"] += len(evaluated)
                funnel["contract_bound"] += len(evaluated.intersection(d.get("contracts", {})))
                funnel["stream_bound"] += len(evaluated.intersection(d.get("streams", {})))
                funnel["setup_detected"] += len(evaluated.intersection(d.get("setups", [])))
            elif kind == "SIGNAL":
                signals.append((now, d, selections.get(d["cycle"])))
            elif kind in ("ENTRY_REVIEW", "RISK_APPROVED", "RISK_REJECTED", "ORDER_SUBMITTED",
                          "EXECUTION_OBSERVED", "ORDER_OBSERVED", "COMMISSION", "RELEASE_RESOLVED"):
                receipts.append((kind, dict(d, journal_time=now)))
            elif kind == "ADMISSION_BLOCK":
                admission.append({k:d.get(k) for k in ("cycle","symbol","code")})
            elif kind == "FOCUS_INTERRUPTED":
                interruptions += 1
                disabled_at = disabled_at or now
            elif kind == "FOCUS_OPENED":
                key = d["symbol"], d["con_id"], d["epoch"], d["request"]
                coverage[key] = dict(d, opened=now.isoformat(), bid_count=0, max_bid_gap_s=None)
            elif kind in ("FOCUS_RETIRED", "FOCUS_STARTUP_TIMEOUT", "FOCUS_INVALIDATED"):
                key = d["symbol"], d["con_id"], d.get("epoch"), d["request"]
                if kind != "FOCUS_STARTUP_TIMEOUT":
                    retired[key].append(now)
                if key in coverage:
                    coverage[key][kind.lower()] = now.isoformat()
            elif kind == "QUOTE_FIELD":
                tape[d["symbol"]].append((seq, now, d))
    if not ended:
        raise ValueError("unsealed recording")
    # Use the same ownership boundaries for replay, timing, and broker receipt review.
    # A startup warning is not retirement. Never extend a dead request with a late callback.
    for symbol, events in tape.items():
        usable = []
        for seq, now, data in events:
            key = symbol, data.get("con_id"), data.get("epoch"), data.get("request")
            if not all(type(i) is int and i>0 for i in key[1:]):
                continue
            if retired.get(key) and now >= retired[key][0]:
                continue
            if disabled_at is not None and now >= disabled_at and (
                    data.get("continuous") is True or key in coverage):
                continue
            usable.append((seq,now,data))
        tape[symbol] = usable
    for key, record in coverage.items():
        symbol, cid, epoch, request = key
        previous = None
        for _, now, q in tape[symbol]:
            if (q.get("con_id"), q.get("epoch"), q.get("request")) != (cid, epoch, request):
                continue
            if q.get("interrupted"):
                record["interrupted"] = True
                break
            if (q.get("field") != "bid" or q.get("tick_type") != 1 or q.get("feed") != 1
                    or q.get("confirmed") is not True or q.get("continuous") is not True):
                continue
            try:
                stamp = clock(q["received_at"])
                if stamp > now or clock(q["feed_at"]) > stamp or cents(q["value"]) <= 1:
                    continue
            except (KeyError, ValueError, ArithmeticError, TypeError):
                continue
            if previous is not None:
                record["max_bid_gap_s"] = max(record["max_bid_gap_s"] or 0, (stamp-previous).total_seconds())
            record.setdefault("first_bid", stamp.isoformat())
            record["last_bid"] = stamp.isoformat()
            record["bid_count"] += 1
            previous = stamp
        end = min(last, disabled_at or last, retired[key][0] if retired.get(key) else last)
        record["monitored_until"] = end.isoformat()
        opened = clock(record["opened"])
        first = clock(record["first_bid"]) if previous else end
        record["first_bid_delay_s"] = max(0, (first-opened).total_seconds()) if previous else None
        record["end_silence_s"] = max(0, (end-(previous or opened)).total_seconds())
        record["longest_silence_s"] = max(record["max_bid_gap_s"] or 0,
                                           record["first_bid_delay_s"] or 0, record["end_silence_s"])
    rows = []
    entries = set()
    latest_close = {}
    for when, signal, selection in signals:
        symbol, family = signal.get("symbol"), signal.get("setup_family_id")
        identity = signal["cycle"], symbol, family, signal.get("trigger_id")
        cid = (selection or {}).get("contracts", {}).get(symbol)
        occurrence = signal.get("occurrence_id")
        tf = signal.get("timeframe")
        close = None
        bad_clock = False
        if signal.get("bar_close_utc") is not None:
            try:
                close = clock(signal["bar_close_utc"])
                bad_clock = close > when
            except (ValueError, TypeError):
                bad_clock = True
        series = (symbol, cid, family, tf)
        if type(cid) is int and cid > 0:
            if isinstance(occurrence, str) and occurrence.strip():
                identity = ("occurrence", symbol, cid, family, occurrence)
            elif close and tf:
                identity = ("bar", series, close, signal.get("trigger_level"))
        if not symbol or not family or not selection or symbol not in selection["evaluated"]:
            outcome = dict(state="UNBOUND_SIGNAL")
        elif bad_clock or (close and close < latest_close.get(series, close)):
            outcome = dict(state="INVALID_SIGNAL_CLOCK")
        elif identity in seen:
            outcome = dict(state="DUPLICATE_SIGNAL")
        elif signal.get("trigger_ready") is False:
            outcome = dict(state="NOT_READY")
        else:
            seen.add(identity)
            if close:
                latest_close[series] = close
            outcome = trial(signal, when, tape[symbol], selection.get("contracts"), selection.get("streams"))
        repeat_entry = False
        if outcome["state"] == "MATCHED":
            entry = (outcome["con_id"], outcome["entry_utc"])
            repeat_entry = entry in entries
            entries.add(entry)
        timing = readiness(signal, when, selection, tape.get(symbol, ()))
        rows.append(dict(signal=signal, selection=selection, signal_utc=when.isoformat(),
                         quote_timing=timing,
                         shared_entry=repeat_entry,
                         focus_source=route_source(selection, symbol), **outcome))
    clean = [r for r in rows if r["state"] == "MATCHED" and not r["shared_entry"]
             and r["signal"]["symbol"] not in ("SPY", "QQQ")]
    deltas = {}
    if clean:
        for mode in clean[0]["policies"]:
            deltas[mode] = sum(r["policies"][mode]["gross_r"] - r["policies"]["FIXED_2R"]["gross_r"]
                               for r in clean) / len(clean)
    groups = defaultdict(list)
    for row in clean:
        groups[row["signal"]["setup_family_id"]].append(row)
    # Early observations remain usable even when a later outage censored a longer policy.
    observations = {}
    for r in rows:
        if r.get("first_touch") and r["signal"]["symbol"] not in ("SPY", "QQQ"):
            observations.setdefault((r["con_id"], r["entry_utc"]), r["first_touch"])
    cohorts = defaultdict(dict)
    for r in rows:
        if not r.get("first_touch") or r["signal"]["symbol"] in ("SPY", "QQQ"):
            continue
        signal = r["signal"]
        cohort = (r["focus_source"], signal.get("setup_family_id"), signal.get("timeframe"))
        cohorts[cohort].setdefault((r["con_id"], r["entry_utc"]), r["first_touch"])
    receipts_report = reconcile(receipts, rows)
    times = receipts_report.pop("_receipt_times", None)
    if times and receipts_report["state"] in ("CLOSED_RECEIPTS", "OPEN_PROTECTED", "MISSING_FEES", "MISSING_STOP_ACK"):
        from tools.ross.paper_bid_review import ReceiptStudy, receipt_coverage
        symbol = receipts_report["symbol"]
        bought, sold, stream = times
        if not isinstance(stream, dict) or stream.get("con_id") != receipts_report["con_id"]:
            stream = None
        through = sold or last
        study = ReceiptStudy(bought, receipts_report["buy"], receipts_report["initial_risk"])
        limit = through
        if stream:
            key = symbol, stream.get("con_id"), stream.get("epoch"), stream.get("request")
            if all(type(k) is int for k in key[1:]) and retired.get(key):
                limit = min(through, retired[key][0])
                study.interrupted = limit < through
        # The focus owner disables the whole run on an uncertain subscription.
        # A later callback cannot restore ownership after that boundary.
        if disabled_at is not None and disabled_at < limit:
            limit = disabled_at
            study.interrupted = True
        if stream and study.interrupted and limit <= bought:
            initial = dict(state="INTERRUPTED")
        else:
            initial = receipt_coverage(stream, tape[symbol], bought, limit, study=study)
        receipts_report["after_buy_receipt"] = initial
        if initial["state"] not in ("INVALID_STREAM", "NO_BOUND_STREAM", "UNRESOLVED_INTERVAL"):
            receipts_report["holding_coverage"] = study.report(through)
    return dict(receipt_review=receipts_report, focus_counts=dict(funnel),
                route_cycles=list(selections.values()), admission_blocks=admission,
                missing_fields=dict(Counter(field for row in rows
                                            for field in row["quote_timing"].get("missing_at_two_s", []))),
                quote_states=dict(Counter(row["quote_timing"]["state"] for row in rows)),
                initial_bid_coverage=dict(Counter(x["initial_coverage"] for x in observations.values())),
                setup_studies=[dict(focus_source=source, family=family, timeframe=tf,
                                    entries=len(group), first_touch=aggregate(list(group.values())))
                               for (source, family, tf), group in cohorts.items()],
                touch_entries=len(observations), first_touch=aggregate(list(observations.values())),
                paired=paired_metrics(clean),
                by_family={name: paired_metrics(group) for name, group in groups.items()},
                lane="PAPER_SIGNAL_SHADOW", run=run, execution_allowed=False, decisions=rows,
                coverage=list(coverage.values()), focus_interruptions=interruptions,
                selection_cycles=len(selections), states=dict(Counter(r["state"] for r in rows)),
                shared_entries=sum(r["shared_entry"] for r in rows),
                matched_stock_signals=len(clean), distinct_matched_stocks=len({r["con_id"] for r in clean}),
                matched_families=dict(Counter(r["signal"]["setup_family_id"] for r in clean)),
                mean_matched_delta_r_vs_2r=deltas)


def publish(path):
    report = review(path)
    target = Path(path).with_suffix(".experiments.json")
    data = json.dumps(report, indent=2, allow_nan=False, default=str)
    with target.open("x", encoding="utf8") as f:
        f.write(data)
    return target
