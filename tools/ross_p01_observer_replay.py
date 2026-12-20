"""Offline P01 Observer V3/V3.1/V3.2/V3.3/V3.4 daily review. Never arm or submit an order."""
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
from itertools import groupby
import json
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from src.market_data.candidate_identity import CandidateIdentity
from src.risk.risk_engine import RiskEngine
from src.scanner.scanner_runner import GateThresholds
from src.strategies.common.candles.candle_types import Candle
from src.strategies.ross_momentum.three_engine_replay import (
    RossSimFrame, RossSimSession, first_complete_quote,
)


def timestamp(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("naive observer timestamp")
    return instant.astimezone(timezone.utc)


def phase(clock):
    local = clock.astimezone(ZoneInfo("America/New_York"))
    minute = 60 * local.hour + local.minute
    if minute < 570:
        return "PRE"
    if minute < 600:
        return "RTH_OPEN"
    return "RTH_MID" if minute < 900 else "RTH_LATE"


def history_bars(record, seconds, clock):
    # An IBKR historical response may contain the still-forming last candle.
    # Completion is governed by the request time, even when replayed later.
    cutoff = min(timestamp(record["requested_utc"]), clock).timestamp()
    rows = []
    for bar in record["items"]:
        start = int(bar["date"])
        if start + seconds <= cutoff and timestamp(bar["received_utc"]) <= clock:
            rows.append(Candle(*bar["ohlc"], float(bar["volume"]),
                               datetime.fromtimestamp(start, timezone.utc)))
    return rows


def thresholds():
    return GateThresholds(
        min_price=1, max_price=20, min_pct_change=10, max_pct_change=None,
        watchlist_rvol_min=5, focus_rvol_min=5, focus_volume_min=1000000,
        focus_volume_min_early_rth=1000000, focus_volume_min_early_rth_ratio=1,
        min_volume=1000000, min_premarket_volume=100000, max_float=20000000,
        spread_max_pct=None, min_dollar_volume=None, require_price=True,
        require_bid_ask=True, require_catalyst=True, allow_halts=False,
        allow_ssr=False, allow_unknown_float=False, run_mode="SIM", ross_daily_volume=True)


def display_volume_matches(metadata, row, receipt, item, contexts):
    """Recheck the V3.3/V3.4 comparison and recompute the ratio. Never grant order authority."""
    from decimal import Decimal
    from hashlib import sha256
    from src.ibkr.volume_calibration import validate_paper_volume_calibration

    try:
        frozen = timestamp(receipt["frozen_utc"])
        cal = metadata["calibrations"][str(receipt["con_id"])]
        record = cal["record"]
        digest = sha256(json.dumps(record, sort_keys=True, allow_nan=False).encode()).hexdigest()
        scope = validate_paper_volume_calibration(record, now=frozen)
        dates = metadata["prior_sessions"]
        daily, = [r for r in contexts if r["request_id"] == item["receipt_ids"]["daily"]]
        if (not (digest == item["calibration_id"] == cal["id"])
                or not (timestamp(metadata["capture_start_utc"]) <= timestamp(cal["available_utc"]) <= frozen)
                or not (scope["connection_epoch"] == metadata["connection_epoch"] == item["connection_epoch"])
                or scope["client_id"] != 71 or scope["server_version"] != metadata["server_version"]
                or scope["primary_exchange"] != row["primary_exchange"]
                or not (daily["con_id"] == scope["con_id"] == receipt["con_id"])
                or not (daily["symbol"] == scope["symbol"] == receipt["symbol"])
                or daily["state"] != "COMPLETE" or daily["kind"] != "daily"
                or daily["duration"] != "35 D" or daily["use_rth"] != 1 or daily["format_date"] != 1
                or daily["what"] != "TRADES" or daily["bar_size"] != "1 day"
                or timestamp(daily["ended_utc"]) > frozen
                or dates != item["selected_dates"] or len(set(dates)) != 20 or len(dates) != 20
                or row.get("feed_conflict") or row.get("broker_error")
                or receipt["market_data_type"] != 1 or item.get("quote_valid") is not True
                or not 0 <= frozen.timestamp() - int(receipt["last_trade_epoch"]) <= 2):
            return False
        if metadata["observer_version"] == "3.4":
            volume_time = timestamp(receipt["raw_volume_received_utc"])
            if (not int(receipt["last_trade_epoch"]) <= volume_time.timestamp() <= frozen.timestamp()
                    or not timestamp(receipt["requested_utc"]) <= volume_time
                    or row["security_type"] != "STK" or row["currency"] != "USD"
                    or not timestamp(metadata["capture_start_utc"]) <= timestamp(daily["requested_utc"]) <= timestamp(daily["ended_utc"])
                    or any(not timestamp(daily["requested_utc"]) <= timestamp(b["received_utc"]) <= timestamp(daily["ended_utc"])
                           for b in daily["items"])):
                return False
        bars = {bar["date"]: Decimal(bar["volume"]) for bar in daily["items"]}
        shares = Decimal(receipt["raw_volume"])
        if (len(bars) != len(daily["items"]) or any(not (0 < v < 10**18 and v == int(v))
                for v in [shares, *(bars[d] for d in dates)])):
            return False
        total = sum(bars[d] for d in dates)
        return (shares == item["volume"] and total == item["total_shares"]
                and float(shares * 20 / total) == item["rvol_20d"])
    except (KeyError, ValueError, RuntimeError, TypeError, ArithmeticError, OverflowError):
        return False


def corroborated_context(metadata, receipt, item, contexts):
    """Recheck archived issuer, article and share estimates at the frozen quote."""
    import hashlib
    import re
    from decimal import Decimal
    from html import unescape

    try:
        at = timestamp(receipt["frozen_utc"])
        start = timestamp(metadata["capture_start_utc"])
        key = receipt["symbol"], receipt["con_id"]

        def same(row):
            return (row["symbol"], row["con_id"]) == key

        def records(kind):
            record, = [r for r in contexts if r["request_id"] == item["receipt_ids"][kind]]
            a, b = timestamp(record["requested_utc"]), timestamp(record["ended_utc"])
            if (not same(record) or record["kind"] != kind or record["state"] != "COMPLETE"
                    or not start <= a <= b <= at
                    or any(not a <= timestamp(x["received_utc"]) <= b for x in record["items"])):
                raise ValueError("unbound context")
            return record["items"]

        floats = [r for r in metadata["float_receipts"] if same(r) and r.get("shares")
                  and timestamp(r["received_utc"]) <= at]
        if len(floats) != 2 or {x["provider"] for x in floats} != {"FINVIZ", "STOCKANALYSIS"}:
            return False
        shares = []
        for row in floats:
            match = re.fullmatch(r"([0-9]+(?:[.][0-9]+)?)\s*([KMB]?)", row["display"].replace(",", ""))
            if (not match or not re.fullmatch("[0-9a-f]{64}", row["page_sha256"])
                    or not start <= timestamp(row["requested_utc"]) <= timestamp(row["received_utc"])):
                return False
            value = Decimal(match[1]) * {"": 1, "K": 1000, "M": 1000000, "B": 1000000000}[match[2]]
            if not 0 < value == row["shares"] or type(row["shares"]) is not int:
                return False
            shares.append(row["shares"])
        if (max(shares) * 100 > min(shares) * 102 or max(shares) != item["float_shares"]
                or min(shares) <= 20000000 < max(shares)):
            return False

        issuer, = records("issuer")
        def normalize(value):
            return " ".join(re.findall("[A-Z0-9]+", unescape(value).upper()))

        name = normalize(re.sub(r"\b(incorporated|inc|corp|corporation|limited|ltd|plc|class [ab]|common stock)\b",
                                " ", issuer["name"], flags=re.I))
        if len(name) < 4 or issuer["name"] != item["catalyst"]["issuer"]:
            return False
        articles = set()
        for news in records("news"):
            title = normalize(news["headline"])
            if " " + name + " " not in " " + title + " ":
                continue
            pub = datetime.fromisoformat(news["published_raw"])
            times = [pub] if pub.utcoffset() is not None else [
                pub.replace(tzinfo=z) for z in (timezone.utc, ZoneInfo("America/New_York"))]
            if any(p > timestamp(news["received_utc"]) or (at-p).total_seconds() > 86400 for p in times):
                continue
            if (not news["provider"] or not re.fullmatch("[0-9a-f]{64}", news["article_sha256"])
                    or hashlib.sha256(news["headline"].encode()).hexdigest() != news["headline_sha256"]
                    or re.search(r"\b(OFFERING|DILUTION|WARRANTS?|BANKRUPTCY|RESALE|AT THE MARKET|CONVERTIBLE|REVERSE SPLIT)\b", title)):
                return False
            if re.search(r"\b(FDA APPROVES|FDA APPROVAL|AWARDED|WINS CONTRACT|RECEIVES APPROVAL|REPORTS .*RESULTS|ANNOUNCES .*AGREEMENT|POSITIVE .*RESULTS)\b", title):
                articles.add(news["article_sha256"])
        ids = item["catalyst"]["article_ids"]
        return bool(ids) and set(ids) <= articles
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        return False


def replay_window(archive, stats):
    metadata = json.loads(archive.read("observation.json"))
    status = metadata["status"]
    stats["windows"][status] += 1
    if status != "SAMPLED":
        return
    events = []
    contexts = json.loads(archive.read("context.json"))
    for context in contexts:
        if (context.get("state") == "COMPLETE" and context.get("what") == "TRADES"
                and context["kind"] in ("minute", "ten_second")):
            events.append((timestamp(context["ended_utc"]), context["kind"], context))
    # V3.2 classifications are diagnostic observations only. Bind each to
    # exactly one frozen callback, never to a subsequent tick or another symbol.
    evidence = {}
    reviewed = set()
    seen_requests = set()
    counts = stats.setdefault("observer_evidence", Counter())
    if "p01_evidence.jsonl" in archive.namelist():
        for item in map(json.loads, archive.read("p01_evidence.jsonl").splitlines()):
            key = tuple(item[k] for k in ("symbol", "con_id", "request_id", "frozen_utc"))
            if key in evidence or item.get("execution_allowed") is not False:
                raise ValueError("duplicate or unsafe observer evidence")
            evidence[key] = item
    for row in map(json.loads, archive.read("snapshots.jsonl").splitlines()):
        receipt = row.get("first_complete")
        if not receipt:
            stats["quotes"]["NO_FIRST_COMPLETE"] += 1
            continue
        if any(row[k] != receipt[k] for k in ("symbol", "con_id", "request_id")):
            stats["quotes"]["SCOPE_MISMATCH"] += 1
            continue
        key = tuple(receipt[k] for k in ("symbol", "con_id", "request_id", "frozen_utc"))
        if metadata.get("observer_version") == "3.4":
            if receipt["request_id"] in seen_requests:
                raise ValueError("duplicate observer quote request")
            seen_requests.add(receipt["request_id"])
        item = evidence.pop(key, None)
        if item is not None:
            counts["MATCHED"] += 1
            counts["FLOAT_" + item["float_status"]] += 1
            counts["CATALYST_" + item["catalyst"]["status"]] += 1
            if (metadata.get("observer_version") in ("3.3", "3.4") and item["rvol_status"] == "VERIFIED"
                    and not display_volume_matches(metadata, row, receipt, item, contexts)):
                item["rvol_status"] = "COMPARISON_REJECTED"
            counts["RVOL_" + item["rvol_status"]] += 1
            if (item.get("quote_valid") is True and item["float_status"] == "CORROBORATED"
                    and item["catalyst"]["status"] == "ISSUER_EVENT" and item["rvol_status"] == "VERIFIED"):
                if metadata.get("observer_version") == "3.4":
                    if (item.get("volume_status") == "TWS_CALIBRATED" and item.get("review_ready") is True
                            and corroborated_context(metadata, receipt, item, contexts)):
                        reviewed.add(key)
                    else:
                        counts["CONTEXT_REJECTED"] += 1
                elif "observer_version" not in metadata or metadata["observer_version"] in ("3.2", "3.3"):
                    counts["REVIEW_CANDIDATE"] += 1
        events.append((timestamp(receipt["frozen_utc"]), "quote", receipt))
    if evidence:
        counts["UNMATCHED"] += len(evidence)

    records = {}
    gates = thresholds()

    def history(stock, frames):
        source = records[stock]
        bars = {name: history_bars(source[k], width, clock)
                for name, k, width in (("1m", "minute", 60), ("10s", "ten_second", 10))}
        return stock, phase(clock), clock, bars

    session = RossSimSession(cash=40000, history=history, risk=RiskEngine(),
                             entry_guard=lambda *_: "OBSERVER_DIAGNOSTIC_ONLY")
    ordered = sorted(events, key=lambda e: e[0])
    for clock, group in groupby(ordered, key=lambda e: e[0]):
        batch = {}
        for _, kind, event in group:
            stock = CandidateIdentity(event["symbol"], con_id=event["con_id"], currency="USD")
            source = records.setdefault(stock, {})
            source[kind] = event
            receipt = source.get("quote")
            if kind == "minute" and not receipt:
                continue
            if receipt:
                row = dict(symbol=stock.symbol, con_id=stock.con_id, session=phase(clock),
                           bid=receipt["bid"], ask=receipt["ask"], last_price=receipt["last"],
                           quote_request_id=receipt["request_id"], execution_eligible=False)
                quote, reason = first_complete_quote(stock, row, receipt, decision_at=clock)
                if kind == "quote":
                    stats["quotes"][reason or "VALID_AT_FREEZE"] += 1
                if quote:
                    row.update(quote_timestamp_utc=quote.market_timestamp, quote_timestamp_source=quote.source)
            else:
                quote = None
            verified = bool(quote and (stock.symbol, stock.con_id, receipt["request_id"],
                                       receipt["frozen_utc"]) in reviewed)
            if verified:
                # Bind the volume callback for the SIM receipt check, without granting Focus.
                row["volume_evidence"] = dict(request_id=receipt["request_id"], raw_value=receipt["raw_volume"],
                    received_at_utc=receipt["raw_volume_received_utc"], market_timestamp_utc=quote.market_timestamp)
            if kind == "quote":
                if verified:
                    counts["REVIEW_CANDIDATE"] += 1
                result = session.selection.scan(((stock, row),), gates, sim_clock=clock)
                stats["scanner"][result.get(stock.key, "WATCH")] += 1
                if session.selection.focus or session.selection.risk_facts:
                    raise AssertionError("uncalibrated archive acquired selection authority")
            if not {"minute", "ten_second"} <= source.keys():
                continue
            # A minute callback can complete the pair after the quote and
            # ten-second history. Recheck freshness at that later instant.
            if kind in ("quote", "minute") and not quote:
                continue
            batch[stock] = (row if receipt else None, receipt, quote, verified)
        if not batch:
            continue
        # Simultaneous callbacks share one decision clock and one account.
        for stock in batch:
            session.selection.pin(stock.symbol, lambda _: [stock], stock.con_id)
        ranked = tuple((stock, row) for stock, (row, _, _, _) in batch.items() if row)
        frozen = {stock: receipt for stock, (_, receipt, _, _) in batch.items() if receipt}
        frame = RossSimFrame(int(clock.timestamp()), ranked, gates, {}, {}, decision_at=clock,
                             family_terms=dict.fromkeys(batch), first_complete=frozen)
        accepted = session.advance(frame)
        if accepted or session.account.trades or session.account.entry_asks:
            raise AssertionError("diagnostic data reached entry")
        for stock, (_, _, quote, verified) in batch.items():
            block = session.account.entry_block(stock, frame.now, quote.ask if quote else None)
            if not block:
                raise AssertionError("missing active trading guard")
            stats["entry_blocks"][block] += 1
            if stock in session.observations:
                stats["history"]["REGISTRY_EVALUATED"] += 1
                stats["joined"]["CURRENT_QUOTE" if quote else "NO_CURRENT_QUOTE"] += 1
                if verified:
                    stats["joined"]["REVIEWED_REGISTRY_ENTRY_BLOCKED"] += 1
                for signal in session.observations[stock]:
                    if signal.detected:
                        if verified:
                            stats["joined"]["REVIEWED_SIGNAL_ENTRY_BLOCKED"] += 1
                        stats["signals"][signal.setup_family_id or signal.setup_id] += 1
            else:
                bars = history(stock, ())[3]
                gaps = [name for name, width in (("1m", 60), ("10s", 10))
                        if not bars[name] or bars[name][-1].timestamp.timestamp() != frame.now // width * width - width]
                reason = "MISSING_CURRENT_" + "_".join(gaps) if gaps else session.rejected.get(stock.key, "UNAVAILABLE")
                if not gaps and any(c.volume <= 0 for stream in bars.values() for c in stream):
                    reason = "NONPOSITIVE_BAR_VOLUME"
                stats["history"][reason] += 1


def replay(path):
    stats = {name: Counter() for name in ("windows", "quotes", "scanner", "history", "joined", "signals", "entry_blocks")}
    with ZipFile(path) as daily:
        for info in daily.infolist():
            if info.filename.endswith(".zip"):
                with ZipFile(BytesIO(daily.read(info))) as window:
                    replay_window(window, stats)
    return stats


if __name__ == "__main__":
    import sys
    print(json.dumps(replay(sys.argv[1]), sort_keys=True))
