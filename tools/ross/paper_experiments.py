"""Read a sealed P01 journal. Never issue orders or update strategy settings."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path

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


def books(events):
    """Never borrow a field from another request, connection or delayed feed."""
    fields = {}
    for seq, now, d in events:
        name = d.get("field")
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
                   frozen_utc=now.isoformat(), bid_received_utc=bt.isoformat(), ask_received_utc=at.isoformat(),
                   market_data_type=1, market_data_type_received_utc=feed_at.isoformat(),
                   last_trade_epoch=int(trade.timestamp()), last_trade_epoch_received_utc=tt.isoformat()))
        except (ValueError, ArithmeticError, KeyError, TypeError, OverflowError):
            break


def trial(signal, when, tape):
    symbol = signal["symbol"]
    try:
        stop = cents(signal["stop_loss_price"])
    except (KeyError, ValueError, ArithmeticError, TypeError):
        return dict(state="NO_STRUCTURAL_STOP")
    # Only one contemporaneous instrument and subscription may supply the entry.
    candidates = defaultdict(list)
    for seq, now, d in tape:
        if now <= when:
            continue
        key = d.get("con_id"), d.get("epoch"), d.get("request")
        if all(type(x) is int and x > 0 for x in key):
            candidates[key].append((seq, now, d))
    eligible = []
    for key, events in candidates.items():
        if (events[0][1]-when).total_seconds() > 2:
            continue
        path = books(events)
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
    return dict(con_id=cid, epoch=epoch, request=request, state=study["state"],
                entry_utc=first[0].isoformat(), policies=study["outcomes"])


def review(path):
    tape = defaultdict(list)
    selections, signals, seen = {}, [], set()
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
            elif kind == "SIGNAL":
                signals.append((now, d, selections.get(d["cycle"])))
            elif kind == "QUOTE_FIELD":
                tape[d["symbol"]].append((seq, now, d))
    if not ended:
        raise ValueError("unsealed recording")
    rows = []
    for when, signal, selection in signals:
        symbol, family = signal.get("symbol"), signal.get("setup_family_id")
        identity = signal["cycle"], symbol, family, signal.get("trigger_id")
        if not symbol or not family or not selection or symbol not in selection["evaluated"]:
            outcome = dict(state="UNBOUND_SIGNAL")
        elif identity in seen:
            outcome = dict(state="DUPLICATE_SIGNAL")
        elif signal.get("trigger_ready") is False:
            outcome = dict(state="NOT_READY")
        else:
            seen.add(identity)
            outcome = trial(signal, when, tape[symbol])
        rows.append(dict(signal=signal, selection=selection, signal_utc=when.isoformat(),
                         focus_source=("MANUAL" if selection and symbol in selection.get("manual", [])
                                       else "AUTOMATIC" if selection and symbol in selection.get("automatic", [])
                                       else "OTHER"), **outcome))
    clean = [r for r in rows if r["state"] == "MATCHED" and r["signal"]["symbol"] not in ("SPY", "QQQ")]
    deltas = {}
    if clean:
        for mode in clean[0]["policies"]:
            deltas[mode] = sum(r["policies"][mode]["gross_r"] - r["policies"]["FIXED_2R"]["gross_r"]
                               for r in clean) / len(clean)
    return dict(lane="PAPER_SIGNAL_SHADOW", run=run, execution_allowed=False, decisions=rows,
                selection_cycles=len(selections), states=dict(Counter(r["state"] for r in rows)),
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
