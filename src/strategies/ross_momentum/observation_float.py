"""Contemporaneous public-float comparison for a single read-only V5 capture."""
from datetime import datetime
import os
import re


def _bounds(row, symbol, cid):
    """Bind a displayed public float to the contract and its provider's endpoint."""
    if (not isinstance(row, dict) or type(cid) is not int or cid <= 0
            or not isinstance(symbol, str) or not re.fullmatch("[A-Z][A-Z0-9]{0,8}", symbol)
            or type(row.get("con_id")) is not int or row["con_id"] != cid
            or row.get("symbol") != symbol or row.get("issue")
            or type(row.get("shares")) is not int or not 0 < row["shares"] < 10**13
            or not isinstance(row.get("page_sha256"), str)
            or not re.fullmatch("[a-f0-9]{64}", row["page_sha256"])):
        return None
    urls = {"FMP": "https://financialmodelingprep.com/stable/shares-float?symbol=" + symbol,
            "FINVIZ": "https://finviz.com/stock?t=" + symbol,
            "STOCKANALYSIS": f"https://stockanalysis.com/stocks/{symbol.lower()}/statistics/",
            "YAHOO": f"https://finance.yahoo.com/quote/{symbol}/key-statistics/"}
    provider, display = row.get("provider"), row.get("display")
    # Accept original V5 receipts only for the exact legacy endpoint and ticker.
    if provider == "FINVIZ" and row.get("url") == "https://finviz.com/quote.ashx?t=" + symbol:
        urls["FINVIZ"] = row["url"]
    if (not isinstance(provider, str) or provider not in urls or row.get("url") != urls[provider]
            or not isinstance(display, str) or len(display) > 40):
        return None
    fields = re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:[.]([0-9]+))? *([KMB]?)", display)
    if not fields:
        return None
    fraction = fields[2] or ""
    numerator = int(fields[1].replace(",", "") + fraction)
    scale = {"": 1, "K": 1000, "M": 10**6, "B": 10**9}[fields[3]]
    denominator = 10 ** len(fraction)
    if numerator * scale != row["shares"] * denominator:
        return None
    # Allow up to one display unit in either direction (rounding or truncation).
    # Whole-share displays have no lost digits.
    margin = (scale - 1) // denominator
    return max(1, row["shares"] - margin), row["shares"] + margin


def provider_pair_state(first, second, symbol, cid):
    """Recheck page identities and precision. Caller verifies receipt clocks."""
    a, b = _bounds(first, symbol, cid), _bounds(second, symbol, cid)
    if (not a or not b or first["provider"] == second["provider"]
            or first["page_sha256"] == second["page_sha256"]):
        return "UNAVAILABLE"
    low, high = sorted((first["shares"], second["shares"]))
    if high * 100 > low * 102 or low <= 20_000_000 < high:
        return "CONFLICT"
    if (min(a[0], b[0]) <= 20_000_000 < max(a[1], b[1])
            or a[1] * 100 > b[0] * 102 or b[1] * 100 > a[0] * 102):
        return "PRECISION_UNCERTAIN"
    return "AGREE_REVIEW_ONLY"


def _timely_pair(original, sample):
    try:
        stamps = [datetime.fromisoformat(row[key]) for row in (original, sample)
                  for key in ("requested_utc", "received_utc")]
        if (any(t.utcoffset() is None for t in stamps) or stamps != sorted(stamps)
                or (stamps[-1] - stamps[0]).total_seconds() > 30):
            return False
    except (ValueError, TypeError, KeyError, OverflowError):
        return False
    return True



def _fmp_float(symbol, cid, key):
    """Optional current-day snapshot. No redirects, secrets in URLs or response logging."""
    from datetime import timezone
    from hashlib import sha256
    from http.client import HTTPSConnection, HTTPException
    import json
    from zoneinfo import ZoneInfo

    route = "/stable/shares-float?symbol=" + symbol
    result = dict(provider="FMP", symbol=symbol, con_id=cid,
                  url="https://financialmodelingprep.com" + route,
                  requested_utc=datetime.now(timezone.utc).isoformat())
    connection = HTTPSConnection("financialmodelingprep.com", timeout=3)
    try:
        connection.request("GET", route, headers={"apikey": key, "Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            retry = response.getheader("Retry-After")
            if isinstance(retry, str) and re.fullmatch(r"[0-9]{1,9}", retry.strip()):
                result["retry_after_s"] = int(retry.strip())
            return dict(result, issue=f"HTTP_{response.status}")
        body = response.read(65537)
        received = datetime.now(timezone.utc)
        if len(body) > 65536:
            return dict(result, issue="OVERSIZE")
        rows = json.loads(body)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return dict(result, issue="INVALID_RESPONSE")
        row = rows[0]
        today = received.astimezone(ZoneInfo("America/New_York")).date().isoformat()
        shares, outstanding = row.get("floatShares"), row.get("outstandingShares")
        published = row.get("date")
        if not isinstance(published, str) or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2})?", published):
            return dict(result, issue="INVALID_DATE")
        if (row.get("symbol") != symbol or datetime.fromisoformat(published).date().isoformat() != today
                or type(shares) is not int or type(outstanding) is not int
                or not 0 < shares <= outstanding < 10**13):
            return dict(result, issue="UNVERIFIED_FLOAT")
        return dict(result, received_utc=received.isoformat(), as_of=published,
                    shares=shares, display=str(shares), page_sha256=sha256(body).hexdigest())
    except (OSError, HTTPException, ValueError, KeyError, RecursionError, OverflowError):
        return dict(result, issue="REQUEST_OR_RESPONSE_ERROR")
    finally:
        connection.close()


def _supplement(items, review, symbol, cid, key):
    original = next(r for r in items if r["provider"] == review["source"])
    sample = _fmp_float(symbol, cid, key)
    if "alternative" in review:
        review["yahoo_attempt"] = review.pop("alternative")
    if "issue" in review:
        review["yahoo_issue"] = review.pop("issue")
    review["alternative"] = sample
    review["comparison_provider"] = "FMP"
    if sample.get("issue"):
        return
    state = provider_pair_state(original, sample, symbol, cid)
    if state != "UNAVAILABLE" and _timely_pair(original, sample):
        review.update(state=state, available_utc=sample["received_utc"],
                      execution_allowed=False)


def comparison(items, symbol, cid, fetch):
    """Use Yahoo only if precisely one of the original sources failed.

    Keep the result outside float_receipts. A rounded public display does
    not certify share units or confer selection authority.
    """
    # A transport failure can omit a receipt entirely. Never use a
    # malformed, duplicated or mismatched page to justify a third vote.
    providers = {"FINVIZ", "STOCKANALYSIS"}
    if (not isinstance(items, (list, tuple)) or len(items) not in (1, 2)
            or any(not isinstance(row, dict) or not isinstance(row.get("provider"), str)
                   or row["provider"] not in providers or row.get("symbol", symbol) != symbol
                   or type(row.get("con_id", cid)) is not int or row.get("con_id", cid) != cid
                   for row in items)
            or len({row["provider"] for row in items}) != len(items)):
        return None
    valid = [row for row in items if _bounds(row, symbol, cid)]
    if len(valid) != 1 or (len(items) == 2 and not any(row.get("issue") for row in items)):
        return None
    original, = valid
    result = dict(symbol=symbol, con_id=cid, source=original["provider"],
                  execution_allowed=False, state="UNAVAILABLE")
    result["missing_provider"], = providers - {original["provider"]}
    result["primary_status"] = "NO_RECEIPT" if len(items) == 1 else "PROVIDER_ERROR"
    try:
        responses = fetch(symbol, cid, yahoo_only=True)
    except OSError as exc:
        result["issue"] = type(exc).__name__
        return result
    if (not isinstance(responses, (list, tuple)) or len(responses) != 1
            or not isinstance(responses[0], dict)):
        result["issue"] = "INVALID_YAHOO_RESPONSE"
        return result
    sample = result["alternative"] = responses[0]
    state = provider_pair_state(original, sample, symbol, cid)
    if state == "UNAVAILABLE" or sample.get("provider") != "YAHOO":
        return result
    if not _timely_pair(original, sample):
        return result
    result.update(state=state, available_utc=sample["received_utc"])
    return result


def capture(api, bucket, symbol, con_id, fetch):
    """Run in the existing float worker. Rotation retires the whole receipt list."""
    # A queued job can outlive its recording window. Avoid spending a
    # provider request on a bucket that cannot accept the result.
    with api.lock:
        if api.float_results is not bucket:
            return
    issue = None
    try:
        items = fetch(symbol, con_id)
    except OSError as exc:
        items = []
        issue = type(exc).__name__
    if not isinstance(items, (tuple, list)) or not items or not all(isinstance(r, dict) for r in items):
        # Do not fabricate primary receipts or let a broken batch poison
        # the other contracts in this recording window.
        with api.lock:
            if api.float_results is bucket:
                api.float_comparisons.append(dict(
                    symbol=symbol, con_id=con_id, execution_allowed=False, state="UNAVAILABLE",
                    issue=issue or "INVALID_PRIMARY_RESPONSE", primary_status="NO_USABLE_BATCH"))
        return
    with api.lock:
        if api.float_results is not bucket:
            return
        bucket.extend(items)
    review = comparison(items, symbol, con_id, fetch)
    if review:
        key = os.environ.get("ROSS_FMP_API_KEY", "").strip()
        if key and review["state"] == "UNAVAILABLE":
            with api.lock:
                if api.float_results is not bucket:
                    return
            _supplement(items, review, symbol, con_id, key)
        with api.lock:
            if api.float_results is bucket:
                api.float_comparisons.append(review)
