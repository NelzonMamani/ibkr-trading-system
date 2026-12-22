"""Schedule independent daily comparison opportunities. Never establish share units."""
from datetime import datetime


def prioritize_daily(leaders, pending, daily, witnesses, frames, meta, at, scan):
    """Promote a ready daily request or replace one mistimed request per contract.

    Called only when the normal pacing gate opens. The observer still performs
    the complete OCR, history and native tick checks after the callback.
    """
    try:
        if len(frames) < 2:
            return
        before, prior, old = frames[-2]
        stamp, watch, current = frames[-1]
        if (not current or old != current or not 0 < (stamp-before).total_seconds() <= 2
                or not 0 <= (at-stamp).total_seconds() <= 2):
            return
        symbol = current[0]
        if symbol not in watch or prior.get(symbol) != watch[symbol]:
            return
        matches = [(rank, c) for rank, c in leaders if c.symbol == symbol and rank is not None]
        if len(matches) != 1:
            return
        rank, contract = matches[0]
        cid = contract.conId
        if str(cid) in meta["calibrations"] or not witnesses.get(cid):
            return
        tick = witnesses[cid][-1]["first_complete"]
        received = datetime.fromisoformat(tick["raw_volume_received_utc"])
        if ((tick["symbol"], tick["con_id"]) != (symbol, cid)
                or not 0 <= (at-received).total_seconds() <= 2):
            return
        # Both queue promotion and retry consume a paced slot. A frame or
        # native tick retained from the last segment cannot displace a minute bar.
        start = None
        if "capture_start_utc" in meta:
            start = datetime.fromisoformat(meta["capture_start_utc"])
            if start.tzinfo is None or received < start or before < start:
                return
        # Schedule by identity and clocks only. Do not search for matching API values.
        for i, (kind, other, _, _) in enumerate(pending):
            if kind == "daily" and (other.symbol, other.conId) == (symbol, cid):
                pending.insert(0, pending.pop(i))
                return
        previous = [r for r in daily if r["con_id"] == cid]
        if start is not None:
            # Preparation history can supply a price reference but cannot
            # consume the current display-comparison retry. Scope by request
            # time, even if its reply arrived after the segment began.
            current_requests = []
            for record in previous:
                requested = datetime.fromisoformat(record["requested_utc"])
                if record["state"] == "PENDING" or record["symbol"] != symbol:
                    return
                if requested < start:
                    continue
                if not requested <= datetime.fromisoformat(record["ended_utc"]) <= at:
                    return
                current_requests.append(record)
            previous = current_requests
        if len(previous) != 1:
            return
        last = previous[0]
        if (last["symbol"] != symbol or last["state"] != "COMPLETE"
                or (received-datetime.fromisoformat(last["ended_utc"])).total_seconds() < 90):
            return
        retries = meta.setdefault("volume_rechecks", {})
        if str(cid) in retries or len(retries) >= 5:
            return
        retries[str(cid)] = dict(symbol=symbol, previous_request_id=last["request_id"],
                                 queued_utc=at.isoformat(), execution_allowed=False)
        pending.insert(0, ("daily", contract, rank, scan))
    except (TypeError, ValueError, KeyError, AttributeError, IndexError, OverflowError):
        # Malformed optional input cannot delay chart capture.
        return


def record_volume_coverage(meta, history, witnesses, display_enabled):
    """Explain missing calibration without claiming an unobserved root cause."""
    outcomes = {}
    for row in history:
        if row["kind"] != "daily":
            continue
        cid = row["con_id"]
        if str(cid) in meta["calibrations"]:
            state = "CALIBRATED"
        elif not witnesses.get(cid):
            state = "NO_FRESH_NATIVE_SAMPLE"
        elif row["state"] != "COMPLETE":
            state = "DAILY_" + row["state"]
        else:
            state = "NO_VALID_DISPLAY_COMPARISON" if display_enabled else "NO_VALID_LOCAL_COMPARISON"
        outcomes[str(cid)] = dict(symbol=row["symbol"], last_daily_request_id=row["request_id"],
                                  state=state, execution_allowed=False)
    meta["volume_coverage"] = outcomes


def calibration_bars(items):
    """Keep all dates. Only an exact whole-share value can match a TWS witness."""
    from datetime import date
    from decimal import Decimal
    import re

    bars, seen = [], set()
    for item in items:
        day, raw = item["date"], item["volume"]
        if (not isinstance(day, str) or not re.fullmatch("[0-9]{8}", day)
                or day in seen or type(raw) not in (str, int)
                or not re.fullmatch(r"[0-9]{1,18}(?:[.][0-9]{1,12})?", str(raw))):
            raise ValueError("invalid daily volume receipt")
        date.fromisoformat(day)
        seen.add(day)
        value = Decimal(raw)
        # The exact comparator accepts numbers only. A fractional string
        # preserves the API display and cannot be rounded into a match.
        bars.append([day, int(value) if value == int(value) else raw])
    return bars


def next_context_index(pending, witnesses, ready, elapsed, at, queued):
    """Use an existing pacing slot. Give late additions a bounded first-tick window."""
    fallback = None
    for i, (kind, contract, _, _) in enumerate(pending):
        if kind != "daily":
            return i
        cid = contract.conId
        key = (contract.symbol, cid)
        since = queued.setdefault(key, elapsed)
        try:
            sample = witnesses[cid][-1]["first_complete"]
            received = datetime.fromisoformat(sample["raw_volume_received_utc"])
            if ((sample["symbol"], sample["con_id"]) == key
                    and 0 <= (at - received).total_seconds() <= 2):
                return i
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
            pass
        # Preserve the original first-round deadline. Later additions get up to
        # 30 seconds, with time reserved for callbacks before the segment ends.
        deadline = min(820, max(95, since + 30))
        if elapsed >= deadline:
            return i
        if cid in ready and fallback is None:
            fallback = i
    return fallback


def calibration_history_valid(history, epoch):
    """Require the actual RTH daily request before assigning its basis to a probe."""
    try:
        if (history["kind"] != "daily" or history["state"] != "COMPLETE"
                or history["duration"] != "35 D" or history["bar_size"] != "1 day"
                or history["what"] != "TRADES" or not history["items"]
                or type(epoch) is not int or epoch <= 0
                or any(type(history[k]) is not int or history[k] != 1 for k in ("use_rth", "format_date"))
                or ("connection_epoch" in history and (type(history["connection_epoch"]) is not int
                                                       or history["connection_epoch"] != epoch))):
            return False
        from datetime import timezone
        # Collector timestamps have millisecond precision.
        connected = datetime.fromtimestamp(epoch // 10**9, timezone.utc).replace(
            microsecond=epoch % 10**9 // 10**6 * 1000)
        start = datetime.fromisoformat(history["requested_utc"])
        end = datetime.fromisoformat(history["ended_utc"])
        if not connected <= start <= end:
            return False
        from zoneinfo import ZoneInfo
        # A callback arriving after the open must not make a pre-open
        # request eligible to witness today's partial RTH daily volume.
        ny = ZoneInfo("America/New_York")
        local = start.astimezone(ny)
        if end.astimezone(ny).date() != local.date():
            return False
        for item in history["items"]:
            received = datetime.fromisoformat(item["received_utc"])
            if not start <= received <= end:
                return False
            # Undated clock-only probes cannot form bars in calibration_bars.
            if "date" in item:
                day = datetime.strptime(item["date"], "%Y%m%d").date()
                if (day.strftime("%Y%m%d") != item["date"] or day.weekday() >= 5
                        or day > local.date()
                        or (day == local.date() and (local.hour, local.minute) < (9, 30))):
                    return False
        return True
    except (ValueError, TypeError, KeyError, OverflowError, OSError):
        return False


def whole_live_shares(value):
    """Match the Engine 1 native share range without rounding or implicit scaling."""
    from decimal import Decimal
    import re
    if type(value) not in (str, int) or not re.fullmatch(r"[0-9]{1,20}(?:[.]0+)?", str(value)):
        return None
    shares = int(Decimal(value))
    return shares if 0 < shares < 10**18 else None
