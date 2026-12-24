"""Describe field timing around a signal. This report cannot qualify a book."""
from datetime import datetime
from math import isfinite


def readiness(signal, when, selection, tape):
    symbol = signal.get("symbol")
    selection = selection or {}
    stream = selection.get("streams", {}).get(symbol)
    if not stream:
        return dict(state="NO_STREAM")
    identity = stream.get("con_id"), stream.get("epoch"), stream.get("request")
    if (not all(type(x) is int and x > 0 for x in identity)
            or identity[0] != selection.get("contracts", {}).get(symbol)):
        return dict(state="UNBOUND_STREAM")
    required = {"bid":1, "ask":2, "market_timestamp":45}
    prior, arrival = {}, {}
    interrupted = False
    for _, at, data in tape:
        elapsed = (at-when).total_seconds()
        if elapsed > 10:
            break
        if (data.get("con_id"), data.get("epoch"), data.get("request")) != identity:
            continue
        if data.get("continuous") is not True or data.get("symbol") != symbol:
            continue
        if data.get("interrupted"):
            interrupted = True
            break
        name = data.get("field")
        if name not in required:
            continue
        try:
            if (data.get("feed") != 1 or data.get("confirmed") is not True
                    or data["tick_type"] != required[name]):
                prior.pop(name, None)
                continue
            receipt = datetime.fromisoformat(data["received_at"])
            if not datetime.fromisoformat(data["feed_at"]) <= receipt <= at:
                prior.pop(name, None)
                continue
            stamp = receipt
            if name == "market_timestamp":
                stamp = datetime.fromisoformat(data["value"])
                if stamp > receipt:
                    prior.pop(name, None)
                    continue
            elif (type(data["value"]) is bool or not isfinite(float(data["value"]))
                  or float(data["value"]) <= 0):
                prior.pop(name, None)
                continue
            if at <= when:
                prior[name] = (when-stamp).total_seconds()
            elif receipt > when and (at-stamp).total_seconds() <= 2:
                arrival.setdefault(name, elapsed)
        except (KeyError, ValueError, TypeError, OverflowError):
            if at <= when:
                prior.pop(name, None)
    missing = [name for name in required if arrival.get(name, 11) > 2]
    return dict(state="INTERRUPTED" if interrupted else "MISSING_FIELDS" if missing else "FIELDS_SEEN",
                age_at_signal_s=prior, first_update_s=arrival, missing_at_two_s=missing,
                pre_signal_fields_fresh=all(prior.get(name, 3) <= 2 for name in required))
