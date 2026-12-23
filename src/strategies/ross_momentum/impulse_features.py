"""Causal Ross SIM diagnostics from closed five-second trades. No execution authority."""

from datetime import datetime
from decimal import Decimal
from typing import NamedTuple

from .natural_review import _clock
from .patterns.pattern_inputs import _ema, _macd, _vwap


class _Bar(NamedTuple):
    open: float
    high: float
    low: float
    close: float
    volume: float


def _validated(row):
    try:
        if row.get("execution_allowed") is not False:
            return None
        vals = tuple(Decimal(str(x)) for x in row["ohlc"])
        volume = Decimal(str(row["volume"]))
        if not all(x.is_finite() for x in (*vals, volume)):
            return None
        o, h, l, c = vals
        if not (
            0 < l <= min(o, c) <= max(o, c) <= h < 10**10
            and 0 < volume < 10**15
            and volume == int(volume)
        ):
            return None
        return vals, volume
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def _suffix(bars, at, *, seconds=300):
    """By default 60 consecutive traded intervals. Idle intervals break momentum."""
    now = at.timestamp()
    last = int(now) // 5 * 5 - 5
    data = {}
    for row in bars:
        if row.get("kind") != "TRADES_5S":
            continue
        start = row.get("start")
        if type(start) is str and len(start) <= 12 and start.isascii() and start.isdigit():
            start = int(start)
        if type(start) is not int or start % 5 or not last - seconds <= start <= last:
            continue
        try:
            received = _clock(row["received_utc"])
        except (KeyError, TypeError, ValueError):
            data[start] = None
            continue
        if received >= at:
            continue
        scope = tuple(row.get(k) for k in ("symbol", "con_id", "connection_epoch", "request_id"))
        if (
            received.timestamp() < start + 5
            or not scope[0]
            or any(type(i) is not int or i <= 0 for i in scope[1:])
        ):
            data[start] = None
            continue
        value = _validated(row)
        if value is None or data.setdefault(start, (scope, value)) != (scope, value):
            data[start] = None
    # A just-closed bar may still be in transit. Never fill holes in a feature window.
    if last not in data:
        last -= 5
    if not data.get(last):
        return [], None
    result = []
    for start in range(last, last - seconds, -5):
        point = data.get(start)
        if not point or point[0] != data[last][0]:
            break
        vals, v = point[1]
        result.append(_Bar(*(float(x * 100) for x in vals), float(v)))
    return result[::-1], last + 5


def features(bars, at, risk):
    """Prices in cents. MACD and EMA periods count 5s bars. Missing inputs omit the measure.

    projected_r is a signed next-10s scenario in initial risk units, never a fitted
    probability. Blend recent and preceding ten-second slopes 2:1 and attenuate
    choppy paths by their net displacement divided by total absolute travel.
    """
    if not isinstance(at, datetime) or at.utcoffset() is None or type(risk) is not int or risk <= 0:
        raise ValueError("aware observation time and positive whole-cent risk required")
    series, end = _suffix(bars, at)
    if not series:
        return {}
    n = len(series)
    b = series[-1]
    closes = [x.close for x in series]
    result = dict(
        end=end, bars=n, wick=b.high > b.low and 2 * (b.high - max(b.open, b.close)) >= b.high - b.low
    )
    if n >= 3:
        prior = series[-3:-1]
        greens = [x.volume for x in prior if x.close > x.open]
        result["red_heavy"] = len(greens) == 2 and b.close < b.open and b.volume > max(greens)
        result["swing_low_cents"] = min(x.low for x in series[-3:])
        result["stall"] = max(x.high for x in series[-2:]) <= series[-3].high and b.close <= closes[-3]
        result["velocity_r_s"] = (b.close - closes[-3]) / (risk * 10)
        duration = 0
        for i in range(n - 1, 0, -1):
            if closes[i] <= closes[i - 1]:
                break
            duration += 5
        result["duration_s"] = duration
    if n >= 5:
        previous = (closes[-3] - closes[-5]) / (risk * 10)
        current = result["velocity_r_s"]
        travel = sum(abs(a - z) for a, z in zip(closes[-5:-1], closes[-4:]))
        efficiency = abs(b.close - closes[-5]) / travel if travel else 0.0
        projected = 10 * (2 * current + previous) * efficiency / 3
        result.update(
            accelerating=current > max(0, previous),
            efficiency=efficiency,
            projected_r=max(-2.0, min(2.0, projected)),
        )
    if n >= 10:
        result["ema_break"] = closes[-2] >= _ema(closes[:-1], 9) and b.close < _ema(closes, 9)
    if n >= 12:
        # Same subscription, twelve completed, traded 5s bars. Never call this RVOL.
        recent = series[-6:]
        earlier = series[-12:-6]
        total = sum(v.volume for v in recent)
        prior = sum(v.volume for v in earlier)
        red = sum(v.volume for v in recent if v.close < v.open)
        green = sum(v.volume for v in recent if v.close > v.open)
        result.update(
            volume_ratio_30s=total / prior,
            red_fraction=red / total,
            green_fraction=green / total,
            fresh_flow=0 <= at.timestamp() - end <= 5,
        )
        proxy = _vwap(series[-12:])
        result.update(
            below_vwap=b.close < proxy,
            vwap_proxy_cents=proxy,
            vwap_basis="60s rolling HLC3 volume proxy",
        )
    if n >= 15:
        result["atr_cents"] = (
            sum(max(x.high, p) - min(x.low, p) for x, p in zip(series[-14:], closes[-15:-1])) / 14
        )
    if n >= 35:
        histogram = _macd(closes)[2]
        result["macd_fade"] = histogram < _macd(closes[:-1])[2]
    return result


def resistance_context(bars, at, bid, risk):
    """Completed, clock-aligned ranges on one chart subscription. Prices in cents."""
    series, end = _suffix(bars, at, seconds=600)
    if not series or risk <= 0 or not 0 <= at.timestamp() - end < 10:
        return {}
    result = {}
    for seconds in (10, 60, 300):
        stop = len(series) - (end % seconds) // 5
        start = stop - seconds // 5
        if start < 0:
            continue
        window = series[start:stop]
        high = max(b.high for b in window)
        result[seconds] = dict(end=end - end % seconds, high=high,
                               distance_r=(high - bid) / risk,
                               red=window[-1].close < window[0].open)
        if seconds == 10 and start >= 2:
            previous = series[start-2:start]
            gain = window[-1].close - window[0].open
            prior_gain = previous[-1].close - previous[0].open
            volume = sum(b.volume for b in window)
            prior_volume = sum(b.volume for b in previous)
            # Rising closes with less progress per share despite rising volume.
            result[10]["effort_fade"] = bool(
                window[-1].close > previous[-1].close and 0 < gain < prior_gain
                and volume > prior_volume and 2 * gain * prior_volume <= prior_gain * volume
            )
        if seconds == 60 and stop >= 108:
            closes = [series[i].close for i in range(stop-97, stop, 12)]
            result[60]["extension_r"] = (bid - _ema(closes, 9)) / risk
    return result
