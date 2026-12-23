"""Offline P01 study of existing pullback receipts. No trading signals or fills."""
from collections import defaultdict
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from src.strategies.ross_momentum.focus_bidask import instant
from tools.ross.review_sessions import ordered_archives


def study(rows):
    streams = defaultdict(dict)
    for row in rows:
        if row["kind"] != "CLOSE_10S":
            continue
        if row.get("execution_allowed") is not False or row["source"] != "TRADES_5S":
            raise ValueError("offline trade receipts only")
        key = tuple(row[k] for k in ("symbol", "con_id", "connection_epoch", "request_id"))
        end = instant(row["bar_close_utc"]).timestamp()
        bars = streams[key]
        if bars.setdefault(end, row) != row:
            bars[end] = None

    for key, bars in streams.items():
        if key[0] in ("SPY", "QQQ"):
            continue
        for end, r in sorted(bars.items()):
            if not r or not (p := r.get("first_pullback_probe")):
                continue
            n = p["red_bars"]
            base = p.get("pullback_low")
            if n not in (1, 2, 3):
                continue
            result = dict(symbol=key[0], con_id=key[1], epoch=key[2], request=key[3],
                          at=r["received_utc"], early_at=p.get("observed_utc"),
                          base_cents=round(base * 100, 6), reds=n, held_5s=p["held_above_at_5s"],
                          close_state=r["pullback_at_10s"], execution_allowed=False,
                          comparison="UNKNOWN", path="UNKNOWN")
            # Require full impulse and pause context within this same subscription.
            past = [bars.get(end - i * 10) for i in range(n + 1, 0, -1)]
            received = instant(r["received_utc"]).timestamp()
            if not end <= received < end + 10 or not all(past):
                yield result
                continue
            if any(not end - 10 * i <= instant(b["received_utc"]).timestamp() < end - 10 * i + 10
                   for i, b in enumerate(reversed(past), 1)):
                yield result
                continue
            peak = max(b["ohlc"][1] for b in past)
            close = r["ohlc"][3]
            if r["pullback_at_10s"] != "CLOSED_ABOVE":
                result["comparison"] = "NO_CONFIRMATION"
                yield result
                continue
            result["comparison"] = ("FULL_BREAK" if close > peak else "RED_HIGH_ONLY")
            result["volume_expanded"] = r["volume"] > max(b["volume"] for b in past[1:])
            # Skip the bar already forming at receipt. Describe only two subsequent
            # complete bars. This deliberately cannot estimate an executable entry.
            future = [bars.get(end + offset) for offset in (20, 30)]
            if bars.get(end + 10) and all(future) and all(
                end + i <= instant(bars[end+i]["received_utc"]).timestamp() < end + i + 10
                for i in (10, 20, 30)
            ):
                hi = max(b["ohlc"][1] for b in future)
                lo = min(b["ohlc"][2] for b in future)
                if all(isfinite(v) and v > 0 for v in (hi, lo, close)) and hi >= lo:
                    result.update(path="OBSERVED", high_delta_cents=round((hi-close)*100, 4),
                                  low_delta_cents=round((lo-close)*100, 4),
                                  below_base=lo < p["pullback_low"])
            yield result


def receipts(paths):
    for _, _, raw in ordered_archives(paths):
        with ZipFile(BytesIO(raw)) as z:
            if "focus_bars.jsonl" in z.namelist():
                yield from map(json.loads, z.open("focus_bars.jsonl"))


if __name__ == "__main__":
    import sys
    print(json.dumps(list(study(receipts(list(map(Path, sys.argv[1:]))))), allow_nan=False))
