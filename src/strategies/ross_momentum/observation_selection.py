"""Point-in-time Ross observer selection. Diagnostic only, with no order authority."""
from datetime import date, datetime, timezone
from hashlib import sha256
from html import unescape
import re
from decimal import Decimal, localcontext
from math import isfinite
from zoneinfo import ZoneInfo


def _number(value):
    if type(value) is int or type(value) is float and isfinite(value):
        return value
    return None


def _time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.utcoffset() is not None else None
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None


def fresh_last(q, at):
    """Verify LAST independently of the volume tick, never as an order quote."""
    if (q.get("broker_error") or q.get("feed_conflict") not in (None, "", False, "False")
            or type(q.get("market_data_type")) is not int or q["market_data_type"] != 1
            or not (_number(q.get("last")) or 0) > 0):
        return False
    tick = q.get("last_trade_epoch")
    if type(tick) not in (int, str) or not re.fullmatch(r"[0-9]{1,12}", str(tick)):
        return False
    try:
        trade = datetime.fromtimestamp(int(tick), timezone.utc)
        request, feed, last, stamp = (_time(q.get(k)) for k in
            ("requested_utc", "market_data_type_received_utc", "last_received_utc", "last_trade_epoch_received_utc"))
        return (_time(q.get("frozen_utc")) == at and request <= feed <= at
                and 0 <= (at - trade).total_seconds() <= 2
                and max(request, trade) <= min(last, stamp) <= max(last, stamp) <= at)
    except (ValueError, TypeError, OverflowError, OSError):
        return False


def _rth_daily(row):
    return (row.get("bar_size") == "1 day" and row.get("what") == "TRADES"
            and all(type(row.get(k)) is int and row[k] == 1 for k in ("use_rth", "format_date")))


def remember_closes(cache, history, previous_day, at, epoch):
    """Keep one price-only witness per contract for the same connection and session."""
    session = at.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    if type(epoch) is not int or epoch <= 0:
        cache.clear()
        return
    for key in list(cache):
        if key[:3] != (epoch, session, previous_day):
            del cache[key]
    connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
        microsecond=epoch % 10**9 // 10**6 * 1000)
    for row in history:
        if (row.get("kind") != "daily" or row.get("state") != "COMPLETE"
                or row.get("connection_epoch", epoch) != epoch or not _rth_daily(row)):
            continue
        identity = row.get("symbol"), row.get("con_id")
        key = (epoch, session, previous_day, *identity)
        if not _daily_reference([dict(row, connection_epoch=epoch)], identity,
                                row.get("request_id"), previous_day, at, epoch, connected):
            cache.pop(key, None)
            continue
        bar = next(b for b in row["items"] if b["date"] == previous_day)
        cache[key] = dict(row, kind="previous_close", source_epoch=epoch, session_date=session,
                          items=[{k: bar[k] for k in ("date", "ohlc", "received_utc")}])
        cache[key].pop("connection_epoch", None)


def _cached_close(context, identity, rid, previous_day, at, epoch):
    if type(epoch) is not int or epoch <= 0 or type(rid) is not int or rid <= 0:
        return None
    matches = [r for r in context if isinstance(r, dict) and r.get("request_id") == rid]
    if len(matches) != 1:
        return None
    row = matches[0]
    if (row.get("kind") != "previous_close" or type(row.get("source_epoch")) is not int
            or row["source_epoch"] != epoch or not _rth_daily(row)
            or row.get("session_date") != at.astimezone(ZoneInfo("America/New_York")).date().isoformat()):
        return None
    try:
        connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
            microsecond=epoch % 10**9 // 10**6 * 1000)
    except (ValueError, OverflowError, OSError):
        return None
    pair = _daily_reference([dict(row, kind="daily", connection_epoch=epoch)], identity,
                            rid, previous_day, at, epoch, connected)
    return pair[0] if pair else None


def _volume_matches_sample(q, shares, at):
    """When V5 supplies raw fields, recheck the numerator and its observation clock."""
    if type(shares) is not int or not 0 < shares < 10**18:
        return False
    if "raw_volume" not in q and "raw_volume_received_utc" not in q:
        return True  # Legacy ratio-only observer records.
    raw = q.get("raw_volume")
    if (type(raw) not in (int, str) or not re.fullmatch(r"[0-9]{1,20}(?:[.]0+)?", str(raw))
            or Decimal(str(raw)) != shares):
        return False
    if "raw_volume_received_utc" not in q:
        return True  # Untimed legacy samples still require matching shares.
    tick = q.get("last_trade_epoch")
    if type(tick) not in (int, str) or not re.fullmatch(r"[0-9]{1,12}", str(tick)):
        return False
    try:
        market = datetime.fromtimestamp(int(tick), timezone.utc)
    except (ValueError, OSError, OverflowError):
        return False
    requested = _time(q.get("requested_utc"))
    volume_at = _time(q.get("raw_volume_received_utc"))
    tick_at = _time(q.get("last_trade_epoch_received_utc"))
    return (requested is not None and volume_at is not None and tick_at is not None
            and 0 <= (at - market).total_seconds() <= 2
            and max(requested, market) <= volume_at <= at
            and max(requested, market) <= tick_at <= at)


def _daily_reference(context, identity, daily_id, previous_day, at, epoch, connected):
    if type(daily_id) is not int or daily_id <= 0:
        return None
    try:
        day = datetime.strptime(previous_day, "%Y%m%d").date()
    except (ValueError, TypeError):
        return None
    ny = ZoneInfo("America/New_York")
    today = at.astimezone(ny).date()
    if day.strftime("%Y%m%d") != previous_day or day.weekday() >= 5 or day >= today:
        return None
    matches = [r for r in context if isinstance(r, dict) and r.get("request_id") == daily_id]
    # History request IDs restart on reconnect. Only the current connection
    # can supply a close, even when the old ID, ticker and contract all match.
    if epoch is not None:
        matches = [r for r in matches if type(r.get("connection_epoch")) is int
                   and r["connection_epoch"] == epoch]
    elif any("connection_epoch" in r for r in matches):
        return None
    if len(matches) != 1:
        return None
    receipt = matches[0]
    if (receipt.get("kind") != "daily" or receipt.get("state") != "COMPLETE"
            or type(receipt.get("request_id")) is not int or type(receipt.get("con_id")) is not int
            or (receipt.get("symbol"), receipt.get("con_id")) != identity):
        return None
    end = _time(receipt.get("ended_utc"))
    start = _time(receipt.get("requested_utc")) if "requested_utc" in receipt else None
    if connected is not None and (start is None or start < connected):
        return None
    if end is None or end > at or ("requested_utc" in receipt and (start is None or start > end)):
        return None
    items = receipt.get("items")
    if not isinstance(items, list):
        return None
    # The caller supplies the exchange calendar. A newer completed bar in
    # this same receipt contradicts its chosen prior session. Never use a
    # stale close or silently substitute a different baseline for the gain.
    today_key = today.strftime("%Y%m%d")
    bars = []
    for item in items:
        key = item.get("date") if isinstance(item, dict) else None
        if not isinstance(key, str) or len(key) != 8 or not key.isascii() or not key.isdigit():
            return None
        try:
            bar_day = date(int(key[:4]), int(key[4:6]), int(key[6:]))
            # V5 records each callback. A timed history must be internally
            # coherent even if the malformed row is outside the gain baseline.
            # Older untimed rows can only be bounded by the receipt end.
            received = (_time(item.get("received_utc"))
                        if start is not None or "received_utc" in item else end)
            if (received is None or received > end or (start is not None and received < start)
                    or bar_day > received.astimezone(ny).date()):
                return None
        except (ValueError, OverflowError):
            return None
        if previous_day < key < today_key or key > today_key:
            return None
        if key == previous_day:
            bars.append(item)
    if len(bars) != 1:
        return None
    bar = bars[0]
    values = bar.get("ohlc")
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        return None
    if any(_number(v) is None or v <= 0 for v in values):
        return None
    opening, high, low, close = values
    return (close, receipt) if low <= min(opening, close) <= max(opening, close) <= high else None


def _daily_volumes(receipt, previous_day, count, *, research=False):
    """Newest completed RTH bars from an already time-bound daily reference."""
    if (not receipt or receipt.get("bar_size") != "1 day" or receipt.get("what") != "TRADES"
            or any(type(receipt.get(k)) is not int or receipt[k] != 1 for k in ("use_rth", "format_date"))):
        return None
    completed = [item for item in receipt["items"] if item["date"] <= previous_day]
    completed.sort(key=lambda row: row["date"], reverse=True)
    if len(completed) < count or len({item["date"] for item in completed}) != len(completed):
        return None
    rows = []
    for item in completed[:count]:
        key = item["date"]
        if date(int(key[:4]), int(key[4:6]), int(key[6:])).weekday() >= 5:
            return None
        raw = item.get("volume")
        syntax = r"[0-9]{1,20}(?:[.][0-9]{1,12})?" if research else r"[0-9]{1,20}(?:[.]0+)?"
        if type(raw) not in (int, str) or not re.fullmatch(syntax, str(raw)):
            return None
        shares = Decimal(str(raw)) if research else int(Decimal(str(raw)))
        if not 0 < shares < 10**18:
            return None
        rows.append((key, shares))
    return rows


def _raw_rvol_study(q, evidence, receipt, previous_day, at):
    """Reconcile V5 raw units without asserting live and historical share equivalence."""
    if (not receipt or receipt.get("duration") != "35 D" or q.get("broker_error")
            or q.get("feed_conflict") not in (None, "", False, "False")
            or type(q.get("market_data_type")) is not int or q["market_data_type"] != 1
            or "raw_volume_received_utc" not in q or evidence.get("quote_valid") is not True):
        return None
    raw, claimed = q.get("raw_volume"), evidence.get("raw_total")
    if (type(raw) not in (int, str) or not re.fullmatch(r"[0-9]{1,18}(?:[.]0+)?", str(raw))
            or not isinstance(claimed, str) or not re.fullmatch(r"[0-9]{1,20}(?:[.][0-9]{1,12})?", claimed)):
        return None
    current = int(Decimal(str(raw)))
    if not _volume_matches_sample(q, current, at):
        return None
    rows = _daily_volumes(receipt, previous_day, 20, research=True)
    if not rows or [day for day, _ in rows] != evidence.get("selected_dates"):
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        total = sum(value for _, value in rows)
        if total != Decimal(claimed):
            return None
        return dict(raw_volume=current, raw_total=str(total), ratio=float(current*20/total),
                    fractional_days=sum(v != int(v) for _, v in rows),
                    at_least_5x=current*20 >= 5*total, execution_allowed=False,
                    basis="RAW_UNITS_REVIEW_ONLY")


def _daily_total_matches(e, receipt, previous_day):
    """Reconcile V5's denominator with the exact receipt used for the price gap."""
    if not receipt or receipt.get("duration") != "35 D":
        return False
    rows = _daily_volumes(receipt, previous_day, 20)
    if not rows or e.get("selected_dates") != [key for key, _ in rows]:
        return False
    total = sum(shares for _, shares in rows)
    raw_total = e.get("raw_total")
    return (type(raw_total) is str and bool(re.fullmatch(r"[0-9]{1,20}(?:[.]0+)?", raw_total))
            and Decimal(raw_total) == total == e.get("total_shares"))


def _fresh_publication(item, at):
    """V5 gives no zone for some headlines. Require every plausible clock to pass."""
    raw = item.get("published_raw")
    if not isinstance(raw, str) or not re.fullmatch(
            r"[0-9]{4}-?[0-9]{2}-?[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?(Z|[+-][0-9]{2}:?[0-9]{2})?", raw):
        return False
    try:
        if raw[:8].isdigit():
            raw = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        published = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        choices = [published]
        if published.tzinfo is None:
            zone = ZoneInfo("America/New_York")
            choices = [published.replace(tzinfo=timezone.utc)]
            for fold in (0, 1):
                local = published.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
                if local.astimezone(zone).replace(tzinfo=None) != published:
                    return False  # nonexistent local clock during spring transition
                choices.append(local)
        received = _time(item.get("received_utc"))
        return received is not None and all(
            stamp <= received <= at and 0 <= (at - stamp).total_seconds() <= 86400
            for stamp in choices)
    except (ValueError, OverflowError):
        return False


def _issuer_articles(context, refs, identity, at, epoch, connected, issuer, *, require_fresh=False):
    """Bind headline IDs to issuer receipts, excluding conflicting versions."""
    if not isinstance(refs, dict) or not isinstance(issuer, str) or not issuer.strip():
        return {}
    records = {}
    for kind in ("issuer", "news"):
        rid = refs.get(kind)
        if type(rid) is not int or rid <= 0:
            return {}
        matches = [row for row in context if isinstance(row, dict) and row.get("request_id") == rid
                   and (epoch is None or (type(row.get("connection_epoch")) is int
                                          and row["connection_epoch"] == epoch))]
        if len(matches) != 1:
            return {}
        row = matches[0]
        start, end = _time(row.get("requested_utc")), _time(row.get("ended_utc"))
        items = row.get("items")
        if (row.get("kind") != kind or row.get("state") != "COMPLETE"
                or type(row.get("request_id")) is not int or type(row.get("con_id")) is not int
                or (row.get("symbol"), row.get("con_id")) != identity
                or (epoch is None and "connection_epoch" in row)
                or not start or not end or not start <= end <= at
                or (connected is not None and start < connected)
                or not isinstance(items, list)
                or not all(isinstance(x, dict) and (t := _time(x.get("received_utc")))
                           and start <= t <= end for x in items)):
            return {}
        records[kind] = items
    if len(records["issuer"]) != 1 or records["issuer"][0].get("name") != issuer:
        return {}
    name = re.sub(r"(?i)\b(incorporated|inc|corp|corporation|limited|ltd|plc|class [ab]|common stock)\b",
                  " ", issuer)
    key = " ".join(re.findall("[A-Z0-9]+", unescape(name).upper()))
    if len(key) < 4:
        return {}
    found = {}
    signatures = {}
    conflicts = set()
    for item in records["news"]:
        title, article, provider = (item.get(k) for k in ("headline", "article_sha256", "provider"))
        if not isinstance(article, str):
            continue
        signature = (provider, title, item.get("headline_sha256"), item.get("published_raw"))
        if signatures.setdefault(article, signature) != signature:
            conflicts.add(article)
        if (isinstance(title, str) and isinstance(provider, str) and provider.strip()
                and (not require_fresh or _fresh_publication(item, at))
                and re.fullmatch("[a-f0-9]{64}", article)
                and sha256(title.encode("utf-8", errors="replace")).hexdigest() == item.get("headline_sha256")
                and f" {key} " in " " + " ".join(re.findall("[A-Z0-9]+", unescape(title).upper())) + " "):
            # A corporate-action halt notice cannot substantiate positive news.
            # The headline alone also cannot establish current trading status.
            if not re.search(r"\bhalted\s+due\s+to\s+(?:a\s+)?corporate\s+action\b", title, re.I):
                found[article] = " ".join(re.findall("[A-Z0-9]+", unescape(title).upper()))
    return {key: title for key, title in found.items() if key not in conflicts}


# Recheck V5 headline rules against the whole bound receipt. A stored label
# or a subset of positive IDs must never conceal a conflicting capital raise.
_REVERSE_SPLIT = r"REVERSE (?:STOCK |SHARE )?SPLITS?"
_VETO = re.compile(r"\b(?:OFFERINGS?|PRIVATE PLACEMENTS?|DILUTION|WARRANTS?|BANKRUPTCY|RESALE|AT THE MARKET|CONVERTIBLE|" + _REVERSE_SPLIT + r")\b")
_EVENT = re.compile(r"\b(FDA APPROVES|FDA APPROVAL|AWARDED|WINS CONTRACT|RECEIVES APPROVAL|"
                    r"REPORTS .*RESULTS|ANNOUNCES .*AGREEMENT|POSITIVE .*RESULTS)\b")
_AMBIGUOUS = re.compile(r"\b(NOT|NO|SEEKS?|SEEKING|DENIES|DENIED|PENDING|AWAITING|TERMINAT(?:ES|ION|ED)|"
                        r"NEGATIVE|FAILED|REJECTED|CANCELLED|CANCELED|POTENTIAL)\b")


def _empty_news_receipt(context, identity, at, epoch, connected):
    """MDC marks an empty callback EMPTY and omits it from completed receipt IDs.

    Absence is local to one query, never proof that no catalyst exists. Only
    the latest request already started for this contract can supply evidence.
    """
    if epoch is None or connected is None:
        return None
    candidates = []
    for row in context:
        if (not isinstance(row, dict) or row.get("kind") != "news"
                or type(row.get("con_id")) is not int
                or (row.get("symbol"), row["con_id"]) != identity
                or type(row.get("connection_epoch")) is not int
                or row["connection_epoch"] != epoch):
            continue
        start = _time(row.get("requested_utc"))
        if start is None:
            return None
        if connected <= start <= at:
            candidates.append((start, row))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    start, row = candidates[-1]
    end, rid = _time(row.get("ended_utc")), row.get("request_id")
    if (len(candidates) > 1 and candidates[-2][0] == start
            or type(rid) is not int or rid <= 0
            or sum(r.get("request_id") == rid for _, r in candidates) != 1
            or row.get("state") != "EMPTY" or row.get("items") != []
            or row.get("invalid") or end is None or not start <= end <= at):
        return None
    return dict(request_id=rid, ended_utc=end.isoformat(), age_seconds=(at-end).total_seconds())


def _clock_comparison(q, evidence, at):
    """Use the existing native tick verifier, never infer missing intraday shares.

    same_clock contains current and history native volume receipts. Each carries
    the same share_basis_id for corporate-action comparability. Daily dates
    were already reconciled to the 35 D receipt. Replay remaps row request IDs,
    so bind the native tick to the original subscription instead.
    """
    bundle = evidence.get("same_clock")
    if not isinstance(bundle, dict):
        return None
    current, history = bundle.get("current"), bundle.get("history")
    if not isinstance(current, dict) or not isinstance(history, list) or len(history) != 20:
        return None
    basis = current.get("share_basis_id")
    if (not isinstance(basis, str) or not basis.strip()
            or any(not isinstance(r, dict) or r.get("share_basis_id") != basis
                   or type(r.get("shares")) is not int or not 0 <= r["shares"] < 10**18
                   or not isinstance(r.get("scanner_session"), str)
                   or not isinstance(r.get("calibration_id"), str) or not r["calibration_id"].strip()
                   for r in [current, *history])):
        return None
    from src.market_data.market_metrics_context import matched_clock_rvol
    from src.market_data.session_pct_change import previous_valid_trading_day
    try:
        market = _time(current.get("market_timestamp_utc"))
        if (not market or market.timestamp() != int(q["last_trade_epoch"])
                or _time(current.get("received_at_utc")) != _time(q["raw_volume_received_utc"])
                or str(current.get("request_id")) != str(q.get("stream_id"))
                or current.get("connection_epoch") != q.get("connection_epoch")
                or current.get("symbol") != q["symbol"] or current.get("con_id") != q["con_id"]
                or current.get("shares") != evidence["volume"]
                or current.get("calibration_id") != evidence["calibration_id"]):
            return None
        dates = [date.fromisoformat(x[:4]+"-"+x[4:6]+"-"+x[6:]) for x in evidence["selected_dates"]]
        cursor = at
        for day in dates:
            if previous_valid_trading_day(cursor) != day:
                return None
            cursor = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
        ratio = matched_clock_rvol(current, history, prior_dates=dates)
    except (ValueError, TypeError, KeyError, OverflowError, OSError):
        return None
    if ratio is None:
        return None
    total = sum(row["shares"] for row in history)
    return dict(ratio=ratio, prior_total=total, sessions=20, phase=current["scanner_session"],
                market_minute_ny=market.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M"),
                at_least_5x=current["shares"] * 20 >= 5 * total)


class RotationStudy:
    """One ordered contract stream. Rates use callback clocks, never exchange latency."""

    def __init__(self):
        self.previous = None

    def _record(self, state, q, evidence, at):
        prior, self.previous = self.previous, None
        result = dict(execution_allowed=False, status="UNAVAILABLE")
        stream = q.get("stream_id")
        if (state != "SELECTED" or "calibration_id" not in evidence
                or "connection_epoch" not in q or type(stream) not in (int, str)
                or not re.fullmatch("[1-9][0-9]*", str(stream))
                or q.get("broker_error") or q.get("feed_conflict") not in (None, "", False, "False")):
            return result
        received = _time(q["raw_volume_received_utc"]).astimezone(timezone.utc)
        local = received.astimezone(ZoneInfo("America/New_York"))
        minute = local.hour * 60 + local.minute
        scope = (q["symbol"], q["con_id"], q["connection_epoch"], q["connection_start_utc"],
                 str(stream), q["requested_utc"], evidence["calibration_id"], evidence["float_shares"],
                 local.date(), minute < 570, minute < 960)
        volume, rid = evidence["volume"], q["request_id"]
        self.previous = scope, rid, at, received, volume
        if prior is None or prior[0] != scope:
            return dict(result, status="BASELINE")
        _, old_id, frozen, before, old_volume = prior
        dt = (received - before).total_seconds()
        # Global row IDs can skip other symbols. Require consecutive sample seconds.
        if rid <= old_id or dt <= 0 or volume < old_volume:
            self.previous = None
            return dict(result, status="RESET")
        if int(at.timestamp()) - int(frozen.timestamp()) != 1 or dt > 2:
            return dict(result, status="GAP")
        delta = volume - old_volume
        return dict(result, status="MEASURED", prior_request_id=old_id, elapsed_seconds=dt,
                    delta_shares=delta, rotations_per_second=delta / evidence["float_shares"] / dt)


# Provisional watchlist bounds for offline calibration, never entry thresholds.
_WATCH_LIMITS = dict(price=25, float_shares=50_000_000, rvol=2, gain_pct=None)


def watchlist_review(pillars, *, valid, rank, adverse=False, limits=None, unavailable=None):
    """Evaluate one exception independently of the strict selection decision."""
    bounds = _WATCH_LIMITS if limits is None else {**_WATCH_LIMITS, **limits}
    names = ("price", "gain_pct", "rvol", "float_shares", "catalyst")
    misses = [k for k in names if pillars[k]["status"] != "PASS"]
    result = dict(tier="EXCLUDED", exceptions=misses, execution_allowed=False)
    if not valid or type(rank) is not int or not 1 <= rank <= 50:
        return dict(result, reason="INVALID_INPUT")
    if adverse or pillars["catalyst"]["value"] == "VETO":
        return dict(result, reason="ADVERSE_NEWS")
    if pillars["volume"]["status"] != "PASS":
        return dict(result, reason="VOLUME_REQUIRED")
    if not misses:
        return dict(result, tier="STANDARD", reason="FIVE_PASS")
    if len(misses) != 1:
        return dict(result, reason="MULTIPLE_EXCEPTIONS")
    key, = misses
    value, status = pillars[key]["value"], pillars[key]["status"]
    if key == "catalyst":
        if status == "UNKNOWN" and value in (None, "UNKNOWN"):
            return dict(result, tier="FLEX", reason="NEWS_UNKNOWN")
        return dict(result, reason="NEWS_NOT_ELIGIBLE")
    if (status == "UNKNOWN" and key == unavailable and value is None
            and key in ("float_shares", "rvol", "gain_pct")):
        return dict(result, tier="FLEX", reason="MISSING_INPUT")
    if status != "FAIL" or type(value) not in (int, float) or not isfinite(value):
        return dict(result, reason="NUMERIC_EVIDENCE_UNVERIFIED")
    limit = bounds[key]
    if type(limit) not in (float, int) or not isfinite(limit) or limit <= 0:
        return dict(result, reason="NO_EXCEPTION_LIMIT")
    allowed = ((key == "price" and 20 < value <= limit)
               or (key == "float_shares" and 20_000_000 < value <= limit)
               or (key == "rvol" and limit <= value < 5)
               or (key == "gain_pct" and limit <= value < 10))
    return dict(result, tier="FLEX" if allowed else "EXCLUDED",
                reason="WITHIN_WATCH_LIMIT" if allowed else "OUTSIDE_WATCH_LIMIT",
                value=value, limit=limit)


def select(q, e, context, previous_day, at, *, rotation=None):
    """Assess one frozen quote and all its pillars, even when a manual pin has no rank."""
    rank = q.get("rank")
    ranked = type(rank) is int and 1 <= rank <= 50
    reasons = [] if ranked else ["OUTSIDE_SCANNER"]
    pillars = {}
    symbol, cid, rid = q.get("symbol"), q.get("con_id"), q.get("request_id")
    bound = (isinstance(symbol, str) and bool(symbol.strip())
             and type(cid) is int and cid > 0 and type(rid) is int and rid > 0
             and type(e.get("con_id")) is int and type(e.get("request_id")) is int
             and (e.get("symbol"), e.get("con_id"), e.get("request_id")) == (symbol, cid, rid)
             and e.get("frozen_utc") == q.get("frozen_utc"))
    # Legacy single-window V5 records tagged only the evidence. Once the
    # quote is scoped, never fall back to the legacy request-ID join.
    epoch = q.get("connection_epoch")
    connected = _time(q.get("connection_start_utc"))
    if "connection_epoch" in q or "connection_start_utc" in q:
        frozen = _time(q.get("frozen_utc"))
        bound = (bound and type(epoch) is int and epoch > 0
                 and type(e.get("connection_epoch")) is int and e["connection_epoch"] == epoch
                 and connected is not None and frozen is not None and connected <= frozen
                 and all((received := _time(value)) is not None and connected <= received <= frozen
                         for key, value in q.items()
                         if key == "requested_utc" or key.endswith("_received_utc")))
    if not bound:
        reasons.append("UNBOUND_SELECTION_EVIDENCE")
        e = {}
    clock_ok = isinstance(at, datetime) and at.utcoffset() is not None and _time(q.get("frozen_utc")) == at
    valid = clock_ok and e.get("quote_valid") is True
    news = e.get("catalyst")
    detailed = "calibration_id" in e or (isinstance(news, dict) and "canonical_revalidation_required" in news)
    # A fresh trade timestamp and volume do not refresh a cached LAST.
    # Legacy fixtures without per-field clocks keep their existing semantics.
    if "last_received_utc" in q:
        received = _time(q.get("last_received_utc"))
        fresh = clock_ok and received is not None and 0 <= (at - received).total_seconds() <= 2
        if detailed and fresh:
            requested = _time(q.get("requested_utc"))
            tick = q.get("last_trade_epoch")
            fresh = (requested is not None and requested <= received
                     and type(tick) in (int, str) and re.fullmatch(r"[0-9]{1,12}", str(tick))
                     and int(tick) <= received.timestamp())
        if not fresh:
            valid = False
            reasons.append("LAST_PRICE_NOT_FRESH")
    if not valid:
        reasons.append("UNVERIFIED_QUOTE")
    if e.get("review_ready") is not True:
        reasons.append("REVIEW_NOT_READY")

    def record(name, value, verified, passed, missing, failed):
        status = "UNKNOWN" if not verified or value is None else "PASS" if passed else "FAIL"
        reason = missing if status == "UNKNOWN" else failed if status == "FAIL" else None
        pillars[name] = dict(status=status, reason=reason, value=value)
        if reason:
            reasons.append(reason)

    price = _number(q.get("last"))
    price_valid = valid and (not detailed or "last_received_utc" in q)
    if bound and clock_ok and detailed and ("price_valid" in e or e.get("volume_status") == "STALE_OR_INVALID"):
        price_valid = (e.get("price_valid", True) is True and fresh_last(q, at)
                       and (e.get("quote_valid") is True or e.get("volume_status") == "STALE_OR_INVALID"))
    record("price", price, price_valid, price is not None and 1 <= price <= 20,
           "PRICE_UNVERIFIED", "PRICE_OUTSIDE_1_20")
    refs = e.get("receipt_ids")
    daily = refs.get("daily") if isinstance(refs, dict) else None
    reference = _daily_reference(context, (symbol, cid), daily, previous_day, at, epoch, connected) if clock_ok else None
    close, receipt = reference or (None, None)
    if receipt and detailed and not _rth_daily(receipt):
        close = receipt = None
    if clock_ok and isinstance(refs, dict) and "daily" not in refs:
        close = _cached_close(context, (symbol, cid), refs.get("previous_close"),
                              previous_day, at, e.get("connection_epoch"))
    gain = None
    if close is not None and price is not None and price > 0:
        gain = (Decimal(str(price)) / Decimal(str(close)) - 1) * 100
        if not isfinite(float(gain)):
            gain = None
    gain_pct = float(gain) if gain is not None else None
    record("gain_pct", gain_pct, price_valid, gain is not None and gain >= 10,
           "PREVIOUS_CLOSE_UNVERIFIED" if close is None else "GAIN_UNVERIFIED", "GAIN_BELOW_10")

    ny = at.astimezone(ZoneInfo("America/New_York")) if clock_ok else None
    minimum = 100000 if ny and ny.hour * 60 + ny.minute < 570 else 1000000
    volume = _number(e.get("volume"))
    calibrated = (valid and e.get("volume_status") == "TWS_CALIBRATED"
                  and _volume_matches_sample(q, volume, at))
    if detailed:
        # A missing timed numerator in V5 cannot fall back to a legacy ratio.
        calibration = e.get("calibration_id")
        requested = _time(q.get("requested_utc"))
        feed_at = _time(q.get("market_data_type_received_utc"))
        calibrated = (calibrated and isinstance(calibration, str)
                      and re.fullmatch("[a-f0-9]{64}", calibration) is not None
                      and "raw_volume_received_utc" in q
                      and type(q.get("market_data_type")) is int and q["market_data_type"] == 1
                      and requested is not None and feed_at is not None and requested <= feed_at <= at)
    record("volume", volume, calibrated and type(volume) is int, volume is not None and volume >= minimum,
           "VOLUME_UNVERIFIED", f"VOLUME_BELOW_{minimum}")
    rvol = _number(e.get("rvol_20d"))
    verified = calibrated and e.get("rvol_status") == "VERIFIED"
    passes = rvol is not None and rvol >= 5
    # V5 supplies the exact 20-session denominator. A rounded ratio can cross 5x.
    # Older diagnostic archives only carried the verified ratio.
    if "total_shares" in e:
        total = e["total_shares"]
        verified = (verified and type(total) is int and 0 < total < 20 * 10**18
                    and type(volume) is int and 0 < volume < 10**18
                    and rvol == volume * 20 / total)
        passes = verified and volume * 20 >= 5 * total
    # Ratio-only legacy diagnostics have no daily volume history. V5 emits
    # raw_total, selected_dates and an RTH TRADES receipt together.
    if ("raw_total" in e or "selected_dates" in e or detailed
            or (receipt and any("volume" in bar for bar in receipt["items"]))):
        verified = verified and _daily_total_matches(e, receipt, previous_day)
    record("rvol", rvol, verified, passes, "RVOL_UNVERIFIED", "RVOL_BELOW_5")
    shares = _number(e.get("float_shares"))
    corroborated = e.get("float_status") == "CORROBORATED" and type(shares) is int
    if "float_sources" in e or detailed:
        sources = e.get("float_sources")
        corroborated = (corroborated and isinstance(sources, list) and len(sources) == 2
                        and "FINVIZ" in sources and "STOCKANALYSIS" in sources)
    record("float_shares", shares, corroborated,
           shares is not None and 0 < shares <= 20000000, "FLOAT_UNVERIFIED", "FLOAT_OUTSIDE_LIMIT")
    catalyst = news.get("status") if isinstance(news, dict) else None
    linked = catalyst in ("ISSUER_EVENT", "VETO")
    headlines = {}
    if isinstance(news, dict) and ("article_ids" in news or detailed):
        if clock_ok:
            headlines = _issuer_articles(context, refs, (symbol, cid), at, epoch, connected,
                                         news.get("issuer"), require_fresh=detailed)
        if catalyst == "ISSUER_EVENT":
            ids = news.get("article_ids")
            linked = (isinstance(ids, list) and bool(ids) and all(isinstance(i, str) and i in headlines for i in ids)
                      and len(set(ids)) == len(ids))
            if detailed:
                if any(_VETO.search(title) for title in headlines.values()):
                    catalyst, linked = "VETO", True
                elif linked:
                    linked = all(_EVENT.search(headlines[i]) and not _AMBIGUOUS.search(headlines[i])
                                 for i in ids)
    record("catalyst", catalyst if isinstance(catalyst, str) else None,
           linked, catalyst == "ISSUER_EVENT",
           "CATALYST_UNKNOWN", "CATALYST_VETO")

    if headlines:
        pillars["catalyst"]["issuer_headline_ids_for_review"] = sorted(headlines)

    if not ranked:
        state = "OUTSIDE_SCANNER"
    elif e.get("review_ready") is not True or any(p["status"] == "UNKNOWN" for p in pillars.values()):
        state = "SELECTION_EVIDENCE_MISSING"
    elif reasons:
        state = "SELECTION_THRESHOLDS"
    else:
        state = "SELECTED"
    # Research only. A longer receipt never replaces V5's authoritative 35 D request.
    comparison = {}
    if (verified and "selected_dates" in e and isinstance(refs, dict) and "daily_50d" in refs
            and refs["daily_50d"] != daily and "raw_volume_received_utc" in q):
        extended = _daily_reference(context, (symbol, cid), refs["daily_50d"],
                                    previous_day, at, epoch, connected)
        if extended and extended[0] == close and extended[1].get("duration") == "3 M":
            rows = _daily_volumes(extended[1], previous_day, 50)
            if rows and rows[:20] == _daily_volumes(receipt, previous_day, 20):
                for n in (20, 30, 50):
                    denominator = sum(v for _, v in rows[:n])
                    comparison[str(n)] = dict(total_shares=denominator,
                                              oldest_date=rows[n-1][0],
                                              ratio=volume*n/denominator,
                                              at_least_5x=volume*n >= 5*denominator)
    usable_float = corroborated and shares > 0
    preferences = dict(
        execution_allowed=False,
        top_three=rank <= 3 if ranked and valid else None,
        preferred_price=3 <= price <= 8 if price_valid and price is not None else None,
        preferred_gain=gain >= 25 if price_valid and gain is not None else None,
        float_band=next((label for threshold, label in (
            (10**6, "LT_1M"), (5*10**6, "LT_5M"), (10**7, "LT_10M"), (2*10**7, "LT_20M"))
            if shares < threshold), "GE_20M") if usable_float else None,
        float_rotation=volume/shares if usable_float and calibrated else None,
        rvol_by_bars=comparison or None,
        evidence_states={k: e.get(k) for k in ("float_status", "volume_status", "rvol_status")} |
                        {"news_status": catalyst, "news_receipt": bool(isinstance(refs, dict) and refs.get("news"))},
        raw_rvol_study=(_raw_rvol_study(q, e, receipt, previous_day, at)
                        if valid and epoch is not None and not verified else None),
    )
    # A quiet prior session and today's minimum liquidity are independent.
    # Headline mentions are review flags, never verified effective dates or
    # adjusted floats. Missing data offers no evidence of inactivity.
    prior = _daily_volumes(receipt, previous_day, 1) if verified and "selected_dates" in e else None
    preferences["prior_rth"] = (dict(date=previous_day, shares=prior[0][1],
                                     quiet=prior[0][1] < 100000) if prior else None)
    preferences["corporate_action_mentions"] = {
        kind: sorted(article for article, title in headlines.items() if re.search(pattern, title))
        for kind, pattern in (("reverse_split", r"\b" + _REVERSE_SPLIT + r"\b"),
                              ("ipo", r"\b(?:IPO|INITIAL PUBLIC OFFERING)\b"))
    } if detailed and headlines else None
    preferences["matched_clock_rvol"] = (
        _clock_comparison(q, e, at) if prior and "calibration_id" in e
        and epoch is not None and not q.get("broker_error")
        and q.get("feed_conflict") in (None, "", False, "False") else None)
    # HCAI / WFF research. Absolute volume is a separate liquidity check,
    # never an extra vote that can substitute for one of the five pillars.
    if (ranked and catalyst == "UNKNOWN" and all(
            pillars[k]["status"] == "PASS" for k in ("price", "gain_pct", "rvol", "float_shares", "volume"))):
        empty = None
        if (not headlines and news.get("article_ids", []) == []
                and isinstance(refs, dict) and "news" not in refs):
            empty = _empty_news_receipt(context, (symbol, cid), at, epoch, connected)
        preferences["four_of_five"] = dict(
            execution_allowed=False, unresolved="catalyst",
            coverage="EMPTY_QUERY" if empty else "UNQUALIFIED_HEADLINES" if headlines else "UNKNOWN",
            empty_receipt=empty,
            supporting_context=[k for k in ("top_three", "preferred_gain", "preferred_price")
                                if preferences[k] is True])
    # Missing data is distinct from a contradictory receipt or rejected calibration.
    unavailable = None
    if (e.get("float_status") == "UNKNOWN" and e.get("float_shares") is None
            and not e.get("float_sources") and not e.get("float_pair_review")):
        unavailable = "float_shares"
    elif e.get("rvol_status") == "NO_HISTORY" and e.get("rvol_20d") is None:
        unavailable = "rvol"
    elif isinstance(refs, dict) and not refs.get("daily") and not refs.get("previous_close"):
        unavailable = "gain_pct"
    preferences["watchlist_review"] = watchlist_review(
        pillars, rank=rank, unavailable=unavailable,
        valid=(valid and bound and clock_ok and not q.get("broker_error")
               and q.get("feed_conflict") in (None, "", False, "False")
               and not q.get("halted") and q.get("execution_eligible") is not False
               and not q.get("prep_only") and not q.get("live_confirmation_pending")),
        adverse=any(_VETO.search(t) for t in headlines.values()))
    if rotation is not None:
        preferences["rotation_velocity"] = rotation._record(state, q, e, at)
    return dict(state=state, gain_pct=gain_pct, volume=volume, rvol=rvol, float_shares=shares,
                pillars=pillars, reasons=reasons, ross_preferences=preferences)
