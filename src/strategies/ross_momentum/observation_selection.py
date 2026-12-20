"""Point-in-time Ross observer selection. Diagnostic only, with no order authority."""
from datetime import datetime
from decimal import Decimal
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


def _previous_close(context, identity, daily_id, previous_day, at):
    if type(daily_id) is not int or daily_id <= 0:
        return None
    matches = [r for r in context if isinstance(r, dict) and r.get("kind") == "daily"
               and type(r.get("request_id")) is int and r["request_id"] == daily_id
               and (r.get("symbol"), r.get("con_id")) == identity]
    if len(matches) != 1 or matches[0].get("state") != "COMPLETE":
        return None
    receipt = matches[0]
    end = _time(receipt.get("ended_utc"))
    start = _time(receipt.get("requested_utc")) if "requested_utc" in receipt else None
    if end is None or end > at or ("requested_utc" in receipt and (start is None or start > end)):
        return None
    items = receipt.get("items")
    if not isinstance(items, list):
        return None
    bars = [b for b in items if isinstance(b, dict) and b.get("date") == previous_day]
    if len(bars) != 1:
        return None
    bar = bars[0]
    if "received_utc" in bar:
        received = _time(bar["received_utc"])
        if received is None or received > end or (start is not None and received < start):
            return None
    values = bar.get("ohlc")
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        return None
    close = _number(values[3])
    return close if close is not None and close > 0 else None


def select(q, e, context, previous_day, at):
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
    if not bound:
        reasons.append("UNBOUND_SELECTION_EVIDENCE")
        e = {}
    clock_ok = isinstance(at, datetime) and at.utcoffset() is not None and _time(q.get("frozen_utc")) == at
    valid = clock_ok and e.get("quote_valid") is True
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
    record("price", price, valid, price is not None and 1 <= price <= 20,
           "PRICE_UNVERIFIED", "PRICE_OUTSIDE_1_20")
    refs = e.get("receipt_ids")
    daily = refs.get("daily") if isinstance(refs, dict) else None
    close = _previous_close(context, (symbol, cid), daily, previous_day, at) if clock_ok else None
    gain = None
    if close is not None and price is not None:
        gain = (Decimal(str(price)) / Decimal(str(close)) - 1) * 100
        if not isfinite(float(gain)):
            gain = None
    gain_pct = float(gain) if gain is not None else None
    record("gain_pct", gain_pct, valid, gain is not None and gain >= 10,
           "PREVIOUS_CLOSE_UNVERIFIED" if close is None else "GAIN_UNVERIFIED", "GAIN_BELOW_10")

    ny = at.astimezone(ZoneInfo("America/New_York")) if clock_ok else None
    minimum = 100000 if ny and ny.hour * 60 + ny.minute < 570 else 1000000
    volume = _number(e.get("volume"))
    calibrated = valid and e.get("volume_status") == "TWS_CALIBRATED"
    record("volume", volume, calibrated and type(volume) is int, volume is not None and volume >= minimum,
           "VOLUME_UNVERIFIED", f"VOLUME_BELOW_{minimum}")
    rvol = _number(e.get("rvol_20d"))
    record("rvol", rvol, calibrated and e.get("rvol_status") == "VERIFIED",
           rvol is not None and rvol >= 5, "RVOL_UNVERIFIED", "RVOL_BELOW_5")
    shares = _number(e.get("float_shares"))
    record("float_shares", shares, e.get("float_status") == "CORROBORATED",
           shares is not None and 0 < shares <= 20000000, "FLOAT_UNVERIFIED", "FLOAT_OUTSIDE_LIMIT")
    news = e.get("catalyst")
    catalyst = news.get("status") if isinstance(news, dict) else None
    record("catalyst", catalyst if isinstance(catalyst, str) else None,
           catalyst in ("ISSUER_EVENT", "VETO"), catalyst == "ISSUER_EVENT",
           "CATALYST_UNKNOWN", "CATALYST_VETO")

    if not ranked:
        state = "OUTSIDE_SCANNER"
    elif e.get("review_ready") is not True or any(p["status"] == "UNKNOWN" for p in pillars.values()):
        state = "SELECTION_EVIDENCE_MISSING"
    elif reasons:
        state = "SELECTION_THRESHOLDS"
    else:
        state = "SELECTED"
    return dict(state=state, gain_pct=gain_pct, volume=volume, rvol=rvol, float_shares=shares,
                pillars=pillars, reasons=reasons)
