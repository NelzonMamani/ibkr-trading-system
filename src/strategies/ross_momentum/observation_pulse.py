"""Read-only Level 1 research diagnostics. Never join separate ticks as one trade."""

from collections import Counter
from decimal import Decimal
from datetime import datetime, timezone
import json
import re


def decode_print(value, now):
    """Return (normalised JSON, reason). Preserve exact decimal text and zero-size prints."""
    if not isinstance(value, str):
        return None, "TYPE"
    if len(value) > 256:
        return None, "LENGTH"
    if not value.strip():
        return None, "EMPTY"
    parts = value.strip().split(";")
    if len(parts) == 7 and not parts[-1]:
        parts.pop()
    if len(parts) != 6:
        return None, "FIELDS"
    price, size, ms, total, vwap, single = (s.strip() for s in parts)
    for name, v in (("PRICE", price), ("SIZE", size), ("TOTAL", total), ("VWAP", vwap)):
        if not re.fullmatch(
            r"(?:[0-9]{1,20}(?:\.[0-9]{0,20})?|\.[0-9]{1,20})(?:[eE][+-]?[0-9]{1,2})?",
            v,
        ):
            return None, name
        d = Decimal(v)
        if d >= (10**10 if name in ("PRICE", "VWAP") else 10**20) or (
            not d and name == "PRICE"
        ):
            return None, name
    if not re.fullmatch("[1-9][0-9]{12}", ms):
        return None, "MILLISECONDS"
    flag = single.lower()
    if flag not in ("true", "false", "1", "0"):
        return None, "FLAG"
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return None, "RECEIPT"
    from datetime import timedelta

    stamp = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=int(ms))
    age = (now - stamp).total_seconds()
    return json.dumps(
        dict(
            price=price,
            size_raw=size,
            market_ms=int(ms),
            volume_raw=total,
            vwap=vwap,
            single=flag in ("true", "1"),
            age_s=age,
            fresh=0 <= age <= 2,
        ),
        separators=(",", ":"),
    ), None


def trade_print(value, now):
    return decode_print(value, now)[0]


def rejected_print(value, reason):
    """Only retain bounded market-like text. Never echo arbitrary strings."""
    sample = (
        value
        if isinstance(value, str)
        and re.fullmatch(r"[0-9eE+.,; \t\r\n\-TtRrUuFfAaLlSs]{0,256}", value)
        else None
    )
    return json.dumps(
        dict(
            reason=reason,
            sample=sample,
            length=len(value) if isinstance(value, str) else None,
        ),
        separators=(",", ":"),
    )


class Pulse:
    """Summarise only atomic quote transitions. Preserve raw observations in quote_events."""

    def __init__(self):
        self.previous = {}
        self.latest = {}
        self.baseline = {}
        self.totals = Counter()

    def compare_volume(self, key, field, value, received):
        """One-to-one paired native deltas. No automatic units, RVOL or trade authority."""
        try:
            now = datetime.fromisoformat(received)
            if now.utcoffset() is None:
                raise ValueError
            if field == "rt_volume":
                info = json.loads(value)
                if (
                    not info["fresh"]
                    or not 0 <= now.timestamp() - info["market_ms"] / 1000 <= 2
                ):
                    raise ValueError
                v = Decimal(info["volume_raw"])
            else:
                v = Decimal(str(value))
            if not v.is_finite() or not 0 <= v < 10**20 or v != int(v):
                raise ValueError
            sample = self.latest.setdefault(key, {})
            sample[field] = (now, int(v))
            if len(sample) < 2:
                return
            (a, x), (b, y) = sample["raw_volume"], sample["rt_volume"]
            if abs((a - b).total_seconds()) > 0.5:
                return
            sample.clear()
            old = self.baseline.get(key)
            self.baseline[key] = (a, b, x, y)
            if not old:
                return
            ta, tb, u, w = old
            if not (
                0 < (a - ta).total_seconds() <= 10
                and 0 < (b - tb).total_seconds() <= 10
            ):
                raise ValueError
            dx, dy = x - u, y - w
            if min(dx, dy) < 0:
                raise ValueError
            kind = (
                "flat"
                if dx == dy == 0
                else "equal"
                if dx == dy
                else "rt100"
                if dy == 100 * dx
                else "native100"
                if dx == 100 * dy
                else "mismatch"
            )
            self.totals["delta_" + kind] += 1
        except (ValueError, TypeError, ArithmeticError, KeyError, OverflowError):
            self.latest.pop(key, None)
            self.baseline.pop(key, None)
            self.totals["volume_reset"] += 1

    def observe(self, events):
        for (
            _,
            received,
            epoch,
            stream,
            symbol,
            cid,
            requested,
            field,
            value,
            feed,
            conflict,
            error,
        ) in events:
            key = (epoch, stream, cid, symbol, requested)
            if field == "rt_rejected":
                self.latest.pop(key, None)
                self.baseline.pop(key, None)
                self.totals["rejected_" + json.loads(value)["reason"]] += 1
                continue
            if str(feed) != "1" or conflict not in (False, None, "", "False") or error:
                self.latest.pop(key, None)
                self.baseline.pop(key, None)
                self.previous.pop(key, None)
                continue
            if field in ("rt_volume", "raw_volume"):
                self.compare_volume(key, field, value, received)
            if field == "rt_volume":
                self.totals["atomic_prints"] += 1
                print_row = json.loads(value)
                if not print_row["fresh"]:
                    self.totals["stale_or_future_prints"] += 1
                elif Decimal(print_row["size_raw"]) == 0:
                    self.totals["zero_size_raw"] += 1
            if field != "paired_book":
                continue
            old = self.previous.pop(key, None)
            try:
                row = json.loads(value)
                t = datetime.fromisoformat(received)
                age = t.timestamp() - row["second"]
                if (
                    row["received"] != received
                    or row["epoch"] != epoch
                    or row["con_id"] != cid
                    or row["symbol"] != symbol
                    or row["stream"] != stream
                    or not 0 <= age <= 2
                ):
                    raise ValueError
                b, a, x, y = [
                    Decimal(row[k]) for k in ("bid", "ask", "bid_size", "ask_size")
                ]
                if (
                    not all(v.is_finite() and 0 < v < 10**10 for v in (b, a, x, y))
                    or b >= a
                ):
                    raise ValueError
                pair = row["id"], row["sent"]
                self.previous[key] = (pair, t, b, a, x, y)
                self.totals["paired"] += 1
                if old is None or pair != old[0]:
                    continue
                if not 0 < (t - old[1]).total_seconds() <= 2:
                    self.totals["discontinuous"] += 1
                    continue
                _, _, pb, pa, px, py = old
                if a - b != pa - pb:
                    self.totals[
                        "spread_wider" if a - b > pa - pb else "spread_narrower"
                    ] += 1
                for side, p, prev, size, before in (
                    ("bid", b, pb, x, px),
                    ("ask", a, pa, y, py),
                ):
                    if p == prev and size != before:
                        self.totals[
                            side + ("_larger" if size > before else "_smaller")
                        ] += 1
                        if 2 * size <= before:
                            self.totals[side + "_halved"] += 1
            except (ValueError, TypeError, KeyError, ArithmeticError, OverflowError):
                self.totals["invalid"] += 1

    def report(self, drops):
        return dict(
            execution_allowed=False,
            complete_tape=drops == 0,
            counts=dict(self.totals),
            size_units="raw",
            comparison_window_s=2,
            focus_tail_requested_s=300,
        )


def validated_print(value, at):
    """Rebuild a recorded tick from its six normalized fields and receipt clock."""
    data = json.loads(value)
    if (
        not isinstance(data, dict)
        or type(data.get("single")) is not bool
        or type(data.get("fresh")) is not bool
    ):
        raise ValueError("invalid flags")
    keys = ("price", "size_raw", "market_ms", "volume_raw", "vwap", "single")
    decoded, error = decode_print(";".join(str(data.get(k)) for k in keys), at)
    if error or json.loads(decoded) != data:
        raise ValueError("inconsistent print")
    return data
