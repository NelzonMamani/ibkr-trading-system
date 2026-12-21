"""Contemporaneous public-float comparison for a single read-only V5 capture."""
from datetime import datetime
import re


def _valid(row, symbol, cid):
    return (type(cid) is int and cid > 0 and type(row.get("con_id")) is int
            and row["con_id"] == cid and row.get("symbol") == symbol
            and not row.get("issue") and type(row.get("shares")) is int
            and 0 < row["shares"] < 10**13
            and isinstance(row.get("page_sha256"), str)
            and re.fullmatch("[a-f0-9]{64}", row["page_sha256"]))


def comparison(items, symbol, cid, fetch):
    """Use Yahoo only if precisely one of the original sources failed.

    Keep the result outside float_receipts. A rounded public display does
    not certify share units or confer selection authority.
    """
    if len(items) != 2 or {row.get("provider") for row in items} != {"FINVIZ", "STOCKANALYSIS"}:
        return None
    valid = [row for row in items if _valid(row, symbol, cid)]
    if len(valid) != 1 or not any(row.get("issue") for row in items):
        return None
    original, = valid
    result = dict(symbol=symbol, con_id=cid, source=original["provider"],
                  execution_allowed=False, state="UNAVAILABLE")
    responses = fetch(symbol, cid, yahoo_only=True)
    if len(responses) != 1:
        return result
    sample = result["alternative"] = responses[0]
    if sample.get("provider") != "YAHOO" or not _valid(sample, symbol, cid):
        return result
    try:
        stamps = [datetime.fromisoformat(row[key]) for row in (original, sample)
                  for key in ("requested_utc", "received_utc")]
        if (any(t.utcoffset() is None for t in stamps) or stamps != sorted(stamps)
                or (stamps[-1] - stamps[0]).total_seconds() > 30):
            return result
    except (ValueError, TypeError, KeyError, OverflowError):
        return result
    low, high = sorted((original["shares"], sample["shares"]))
    agrees = high * 100 <= low * 102 and (low > 20_000_000 or high <= 20_000_000)
    result.update(state="AGREE_REVIEW_ONLY" if agrees else "CONFLICT",
                  available_utc=sample["received_utc"])
    return result


def capture(api, bucket, symbol, con_id, fetch):
    """Run in the existing float worker. Rotation retires the whole receipt list."""
    items = fetch(symbol, con_id)
    with api.lock:
        if api.float_results is not bucket:
            return
        bucket.extend(items)
    review = comparison(items, symbol, con_id, fetch)
    if review:
        with api.lock:
            if api.float_results is bucket:
                api.float_comparisons.append(review)
