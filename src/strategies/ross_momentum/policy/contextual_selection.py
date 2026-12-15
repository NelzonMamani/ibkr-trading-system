"""P01 observational comparison. No broker, state, selection or intent writes."""
from enum import Enum
import json
from math import isfinite

from .stock_selection_policy import StockSelectionSpec

BASE = StockSelectionSpec()
STRICT_RVOL = 5.0
# Experimental diagnostic floors in shares, not changes to production gates.
MIN_EXPECTED = 1000
MIN_FLOAT_REVIEW = 100_000


class PillarStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    INVALID = "INVALID"


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def assess(row, news):
    """Evaluate every pillar independently, retaining the observed value on a quality veto."""
    pillars = {}
    flags = set(row.get("data_quality_flags") or ())

    def record(name, raw, passes, reason=None, minimum=None):
        value = number(raw)
        quality = row.get(name + "_status")
        if quality in ("INVALID", "STALE", "UNAVAILABLE", "DATA_UNAVAILABLE"):
            status = PillarStatus(quality.removeprefix("DATA_"))
        elif raw is None:
            status = PillarStatus.UNKNOWN
        elif value is None or (minimum is not None and value <= minimum) or reason:
            status = PillarStatus.INVALID
        else:
            status = PillarStatus.PASS if passes(value) else PillarStatus.FAIL
        pillars[name] = dict(value=value, status=status.value, reason=reason or status.value)

    stale = row.get("focus_drop_reason") == "DROP_STALE_MARKET_DATA" or "STALE_MARKET_DATA" in flags
    record("price", row.get("last_price"), lambda v: BASE.price_min <= v <= BASE.price_max,
           "SNAPSHOT_TIMEOUT" if row.get("snapshot_timeout") else None, 0)
    bad_ref = (row.get("pct_change_synthetic") or row.get("pct_change_degraded")
               or row.get("pct_change_qualification_usable") is False)
    record("gain", row.get("pct_change"), lambda v: v >= BASE.gap_min_pct,
           "REFERENCE" if bad_ref else None)
    if stale:
        for name in ("price", "gain"):
            pillars[name].update(status="STALE", reason="STALE_QUOTE")

    expected = number(row.get("expected_phase_volume"))
    issue = None
    if any(str(f).startswith(("VOLUME_UNIT_UNVERIFIED", "VOLUME_UNVERIFIED")) for f in flags):
        issue = "UNVERIFIED_UNITS"
    elif row.get("rvol_failure_reason") or row.get("degraded_rvol_gate_bypass"):
        issue = "RVOL_SOURCE"
    elif expected is None or expected < MIN_EXPECTED:
        issue = "BASELINE_REVIEW"
    elif (number(row.get("volume")) or 0) <= 0:
        issue = "VOLUME_MISSING"
    record("rvol", row.get("scanner_rvol"), lambda v: v >= STRICT_RVOL, issue, 0)
    shares = number(row.get("float_shares"))
    review = shares is not None and (shares < MIN_FLOAT_REVIEW or not shares.is_integer())
    record("float", shares if shares is not None else row.get("float_shares"),
           lambda v: v <= BASE.float_max_millions * 1_000_000,
           "FLOAT_REVIEW" if review else None, 0)

    raw = row.get("catalyst_status")
    health = news.get("acquisition_health")
    if raw == "DATA_UNAVAILABLE" or health == "degraded" or "NEWS_DELAYED" in flags:
        status = PillarStatus.UNAVAILABLE
    elif news.get("news_diagnostic_status") == "stale_news":
        status = PillarStatus.STALE
    elif raw in ("STALE", "INVALID", "UNAVAILABLE"):
        status = PillarStatus(raw)
    elif health != "healthy" or raw == "DISABLED_FOR_VALIDATION":
        status = PillarStatus.UNKNOWN
    elif raw == "CONFIRMED" and news.get("ross_catalyst_valid") is False:
        status = PillarStatus.INVALID
    elif raw == "ABSENT" and news.get("ross_catalyst_valid") is True:
        status = PillarStatus.INVALID
    elif raw == "CONFIRMED" or (raw is None and news.get("ross_catalyst_valid") is True):
        status = PillarStatus.PASS
    elif raw == "ABSENT" or (raw is None and news.get("news_available") is True
                            and news.get("ross_catalyst_valid") is False):
        status = PillarStatus.FAIL
    else:
        status = PillarStatus.UNKNOWN
    pillars["catalyst"] = dict(value=raw, status=status.value, reason=health or "UNKNOWN")
    return pillars


def compare(row, news, chart=None):
    """chart is optional point-in-time replay evidence. Never infer missing bars from a quote."""
    pillars = assess(row, news)
    failed = [k for k, p in pillars.items() if p["status"] == "FAIL"]
    missing = [k for k, p in pillars.items() if p["status"] not in ("PASS", "FAIL")]
    price = pillars["price"]["value"]
    rank = number(row.get("universe_rank"))
    vwap = number(row.get("vwap"))
    bid, ask = number(row.get("bid")), number(row.get("ask"))
    above = bool(price and vwap and price > vwap > 0)
    liquid = bool(ask and bid and 0 < bid <= ask and (ask - bid) / bid <= .01)
    leader = rank is not None and 1 <= rank <= 3
    c = chart or {}
    # Only small verified deviations enter the research cohort. Keep large
    # deviations visible in diagnostics, without treating them as near misses.
    marginal = {
        "price": bool(price and .9 * BASE.price_min <= price <= 1.1 * BASE.price_max),
        "gain": (pillars["gain"]["value"] or 0) >= .9 * BASE.gap_min_pct,
        "rvol": (pillars["rvol"]["value"] or 0) >= .9 * STRICT_RVOL,
        "float": (pillars["float"]["value"] or 0) <= 1.1 * BASE.float_max_millions * 1_000_000,
        "catalyst": False,
    }
    context = {
        "price": liquid and leader,
        "gain": c.get("higher_lows") is True and c.get("breakout") is True,
        "rvol": c.get("volume_expansion") is True and (number(row.get("volume")) or 0) >= BASE.min_volume,
        "float": liquid and c.get("volume_expansion") is True and leader,
        "catalyst": leader and c.get("continuation") is True,
    }
    blocked = (row.get("halted") is True or row.get("ssr") is True
               or news.get("adverse") is True or news.get("dilution_flag") is True)
    if blocked:
        decision = "BLOCKED"
    elif missing:
        decision = "RECOVER_DATA"
    elif len(failed) > 1:
        decision = "REJECT"
    elif not failed:
        decision = "STRICT_WATCH"
    elif failed[0] != "catalyst" and not marginal[failed[0]]:
        decision = "REJECT"
    elif above and context[failed[0]]:
        decision = "CONTEXT_WATCH"
    else:
        decision = "NEEDS_CONTEXT"
    focus = (decision in ("STRICT_WATCH", "CONTEXT_WATCH") and above and liquid
             and c.get("trend") is True and all(c.get(key) is True for key in ("higher_lows", "volume_expansion", "room_after_costs")))
    return dict(symbol=row.get("symbol"), session=row.get("session"), pillars=pillars,
                failed=failed, missing=missing,
                marginal=[k for k in failed if marginal[k]], decision=decision, shadow_focus=focus,
                leader=leader, above_vwap=above, tight_spread=liquid, chart=c or None,
                expected=number(row.get("expected_phase_volume")), volume=number(row.get("volume")),
                actual_drop=row.get("focus_drop_reason") or row.get("drop_reason"))


def emit_snapshot(rows, watch, focus, news, *, mode, policy, strategy, mock, cycle=None):
    if mode != "READ_ONLY" or policy != "ROSS_MOMENTUM" or strategy != "ross_momentum" or mock:
        return
    try:
        watched = {r["symbol"]: r for r in watch}
        focused = {r["symbol"] for r in focus}
        for original in rows:
            symbol = original.get("symbol")
            if not symbol:
                continue
            row = watched.get(symbol, original)
            result = compare(row, news.get(symbol, {}))
            result.update(cycle=cycle, watched=symbol in watched, focused=symbol in focused)
            print("[ROSS][SHADOW_V1] " + json.dumps(result, separators=(",", ":"), allow_nan=False))
    except Exception as exc:
        # Diagnostic failure cannot replace an authoritative scanner decision.
        print("[ROSS][SHADOW_ERROR] " + type(exc).__name__)


def replay(row, news, inputs, *, as_of, prior=None, round_trip_cost=None):
    """Use a same-clock PatternInputs snapshot and completed one-minute bars only.

    prior is the previous session's verified daily snapshot with event attribution.
    Costs are per share, including estimated spread, commissions and slippage.
    """
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from src.market_data.session_pct_change import previous_valid_trading_day

    if (inputs.symbol != row.get("symbol") or inputs.observed_at_utc != as_of
            or as_of.tzinfo is None or inputs.data_quality_flags):
        return compare(row, news)
    bars = inputs.timeframe_candles.get("1m", [])[-3:]
    if len(bars) != 3 or any(not b.timestamp or not b.timestamp.tzinfo for b in bars):
        return compare(row, news)
    a, b, last = bars
    minute = timedelta(minutes=1)
    if (last.timestamp - b.timestamp != minute or b.timestamp - a.timestamp != minute
            or not minute <= as_of - last.timestamp < 2 * minute):
        return compare(row, news)
    for bar in bars:
        if (any(number(v) is None for v in (bar.low, bar.open, bar.close, bar.high, bar.volume))
                or not 0 < bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
                or bar.volume <= 0):
            return compare(row, news)
    price = number(row.get("last_price"))
    if not price or price <= 0:
        return compare(row, news)
    prior = prior or {}
    previous = previous_valid_trading_day(as_of)
    published = prior.get("event_at")
    prior_match = (prior.get("symbol") == inputs.symbol and prior.get("date") == previous
                   and prior.get("verified") is True and prior.get("close") == row.get("prev_close")
                   and (number(prior.get("high")) or 0) >= (number(prior.get("close")) or 0) > 0)
    event = bool(prior_match and published and published.tzinfo and published <= as_of
                 and published.astimezone(ZoneInfo("America/New_York")).date() == previous)
    continuation = (prior_match and (number(prior.get("gain_pct")) or 0) >= BASE.gap_min_pct
                    and price > number(prior["high"]) and last.close > number(prior["high"]))
    indicators = inputs.indicators
    fast, slow = number(indicators.ema9), number(indicators.ema20)
    levels = [v for v in inputs.levels.resistance_levels if number(v) is not None and float(v) >= price]
    resistance = min(map(float, levels), default=None)
    cost = number(round_trip_cost)
    risk = price - b.low
    room = bool(resistance and cost is not None and cost >= 0 and risk > 0
                and resistance - price - cost >= 2 * (risk + cost))
    return compare(row, news, dict(
        prior_event=event, continuation=continuation, higher_lows=a.low < b.low < last.low,
        breakout=last.close > max(a.high, b.high),
        volume_expansion=last.volume > max(a.volume, b.volume) and last.close > last.open,
        trend=bool(fast and slow and price > fast > slow > 0), room_after_costs=room,
        resistance=resistance, ema9=fast, ema20=slow, ema50=number(indicators.ema50),
        ema200=number(indicators.ema200), macd_histogram=number(indicators.macd_histogram)))
