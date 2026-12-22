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


def _timestamp(value):
    from datetime import datetime
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    except (ValueError, OverflowError):
        return None
    return stamp if isinstance(stamp, datetime) and stamp.tzinfo is not None else None


def assess(row, news):
    """Evaluate every pillar independently, retaining the observed value on a quality veto."""
    from datetime import datetime, timedelta
    from src.domain.volume_evidence import (
        native_stock_volume_rejection, ross_selected_adv20_rejection, verified_volume_shares,
    )

    received = _timestamp(row.get("quote_received_at_utc"))
    pillars = {}
    flags = set(row.get("data_quality_flags") or ())

    def record(name, raw, passes, reason=None, minimum=None):
        value = number(raw)
        quality = row.get(name + "_status")
        if name + "_status" in row and quality in (None, "", "UNKNOWN", "UNKNOWN_FLOAT"):
            status = PillarStatus.UNKNOWN
        elif quality in ("INVALID", "STALE", "UNAVAILABLE", "DATA_UNAVAILABLE"):
            status = PillarStatus(quality.removeprefix("DATA_"))
        elif raw is None:
            status = PillarStatus.UNKNOWN
        elif value is None or (minimum is not None and value <= minimum) or reason:
            status = PillarStatus.INVALID
        else:
            status = PillarStatus.PASS if passes(value) else PillarStatus.FAIL
        pillars[name] = dict(value=value, status=status.value, reason=reason or status.value)

    record("price", row.get("last_price"), lambda v: BASE.price_min <= v <= BASE.price_max,
           "SNAPSHOT_TIMEOUT" if row.get("snapshot_timeout") else None, 0)
    bad_ref = (row.get("pct_change_synthetic") or row.get("pct_change_degraded")
               or row.get("pct_change_qualification_usable") is False)
    record("gain", row.get("pct_change"), lambda v: v >= BASE.gap_min_pct,
           "REFERENCE" if bad_ref else None)
    expected = number(row.get("expected_phase_volume"))
    issue = None
    daily_rvol = None
    native_receipt = "volume_evidence" in row
    if native_receipt:
        # Bind to this quote's acquisition clock, including in offline replay.
        evidence = row.get("volume_evidence")
        shares = verified_volume_shares(evidence)
        volume = number(row.get("volume"))
        average = number(row.get("avg_volume_20d"))
        if average and average > 0 and volume is not None and volume >= 0:
            # Retain the observed daily ratio on an ownership failure so the
            # diagnostic remains useful.  The receipt failure still makes the
            # pillar INVALID and phase RVOL cannot rescue it.
            daily_rvol = volume / average
        if any(str(f).startswith(("VOLUME_UNIT_UNVERIFIED", "VOLUME_UNVERIFIED")) for f in flags):
            issue = "UNVERIFIED_UNITS"
        elif shares is None or shares != volume:
            issue = "UNVERIFIED_UNITS"
        elif not received or not row.get("symbol") or type(row.get("con_id")) is not int:
            issue = "VOLUME_SCOPE_MISSING"
        elif evidence.get("request_id") != row.get("quote_request_id"):
            issue = "VOLUME_REQUEST_MISMATCH"
        else:
            basis = row.get("adv20_volume_basis")
            issue = native_stock_volume_rejection(
                evidence, symbol=row["symbol"], con_id=row["con_id"], now=received,
            ) or ross_selected_adv20_rejection(
                evidence, basis, average=row.get("avg_volume_20d"),
                window=row.get("average_daily_volume_window_days"),
            )
        if issue is None:
            total_shares = basis.get("total_shares")
            sample_count = basis.get("sample_count")
            if (type(total_shares) is not int or total_shares <= 0
                    or type(sample_count) is not int or sample_count != 20):
                daily_rvol = None
                issue = "DAILY_RVOL_INPUT_MISSING"
            else:
                # Match the Focus gate's exact denominator. ``average`` is an
                # integer compatibility projection and may floor a remainder.
                daily_rvol = (float(shares) * float(sample_count)) / float(total_shares)
        if issue is None:
            published = number(row.get("rvol_20d"))
            if "rvol_20d" in row and published != daily_rvol:
                issue = "DAILY_RVOL_MISMATCH"
    else:
        if any(str(f).startswith(("VOLUME_UNIT_UNVERIFIED", "VOLUME_UNVERIFIED")) for f in flags):
            issue = "UNVERIFIED_UNITS"
        elif row.get("rvol_failure_reason") or row.get("degraded_rvol_gate_bypass"):
            issue = "RVOL_SOURCE"
        elif expected is None or expected < MIN_EXPECTED:
            issue = "BASELINE_REVIEW"
        elif (number(row.get("volume")) or 0) <= 0:
            issue = "VOLUME_MISSING"
        elif row.get("rvol_qualification_usable") is False or row.get("adv20_resolved") is False:
            issue = "BASELINE_UNRESOLVED"
    phase_diagnostic = None
    if ("avg_volume_20d" in row or "rvol_phase" in row
            or row.get("scanner_rvol_source") == "PHASE_MODEL"):
        # Reuse the scanner calculation. The published denominator is rounded
        # for display and cannot replace the strict daily authority.
        from src.market_data.session_pct_change import compute_phase_aware_rvol
        average = number(row.get("avg_volume_20d"))
        session = row.get("session")
        if not average or average <= 0 or not isinstance(session, str) or not session.strip():
            phase_diagnostic = "PHASE_INPUT_MISSING"
        else:
            phase = compute_phase_aware_rvol(session_label=session, session_volume=number(row["volume"]),
                                             avg_volume_20d=average)
            if expected != phase.expected_phase_volume:
                phase_diagnostic = "PHASE_BASELINE_MISMATCH"
            elif (number(row.get("scanner_rvol")) != phase.rvol_phase or
                  ("rvol_phase" in row and number(row["rvol_phase"]) != phase.rvol_phase)):
                phase_diagnostic = "PHASE_RVOL_MISMATCH"
    record("rvol", daily_rvol if native_receipt else row.get("scanner_rvol"),
           lambda v: v >= STRICT_RVOL, issue, 0)
    if phase_diagnostic:
        pillars["rvol"]["phase_diagnostic"] = phase_diagnostic
    evidence = row.get("volume_evidence")
    diagnostic = evidence.get("unit_unverified_reason") if isinstance(evidence, dict) else None
    if (issue == "UNVERIFIED_UNITS"
            and pillars["rvol"].get("status") == PillarStatus.INVALID.value
            and pillars["rvol"].get("reason") == "UNVERIFIED_UNITS"
            and isinstance(diagnostic, str) and diagnostic.strip()):
        pillars["rvol"]["unit_unverified_reason"] = diagnostic
    # Unit or freshness failures must not hide a second, tiny denominator.
    if expected is not None and expected < MIN_EXPECTED:
        pillars["rvol"]["baseline_review"] = True
    if issue == "ROSS_VOLUME_STALE_OR_UNTIMED":
        pillars["rvol"].update(status="STALE", reason="STALE_VOLUME")
    # Match the scanner's quote-time precedence, including retained rejection flags.
    drops = (row.get("drop_reason"), row.get("focus_drop_reason"))
    for flag, drop, status in (
        ("MD_TIMESTAMP_FUTURE", "DROP_FUTURE_MARKET_DATA", PillarStatus.INVALID),
        ("MD_STALE", "DROP_STALE_MARKET_DATA", PillarStatus.STALE),
        ("STALE_MARKET_DATA", "DROP_STALE_MARKET_DATA", PillarStatus.STALE),
        ("MD_TIMESTAMP_UNKNOWN", "DROP_UNKNOWN_MARKET_TIMESTAMP", PillarStatus.UNKNOWN),
    ):
        if flag in flags or drop in drops:
            # A quote-time veto must not erase a separate volume integrity failure.
            if issue:
                pillars["rvol"]["volume_issue"] = issue
            for name in ("price", "gain", "rvol"):
                pillars[name].update(status=status.value, reason=flag)
            break

    shares = number(row.get("float_shares"))
    review = shares is not None and (shares < MIN_FLOAT_REVIEW or not shares.is_integer())
    record("float", shares if shares is not None else row.get("float_shares"),
           lambda v: v <= BASE.float_max_millions * 1_000_000,
           "FLOAT_REVIEW" if review else None, 0)

    if shares is not None and ("float_source" in row or "float_asof" in row):
        source = row.get("float_source")
        asof = _timestamp(row.get("float_asof"))
        if not isinstance(source, str) or source.strip().upper() in ("", "UNKNOWN", "NONE", "N/A"):
            pillars["float"].update(status="UNKNOWN", reason="FLOAT_SOURCE_MISSING")
        elif not asof or not received:
            pillars["float"].update(status="UNKNOWN", reason="FLOAT_TIME_MISSING")
        elif asof > received:
            pillars["float"].update(status="INVALID", reason="FLOAT_AFTER_QUOTE")
        elif received - asof > timedelta(days=7):
            pillars["float"].update(status="STALE", reason="FLOAT_CACHE_STALE")

    raw = row.get("catalyst_status")
    health = news.get("acquisition_health")
    # Preserve the scanner's symbol-bound positive decision. Partial source
    # coverage cannot establish absence or turn a headline into an event.
    handoff = news.get("catalyst_evidence")
    decisions = news.get("qualification_decisions")
    ids = news.get("qualifying_evidence_ids")
    partial = health == "degraded" or "NEWS_DELAYED" in flags
    if (partial and health in ("healthy", "degraded") and raw == "CONFIRMED"
            and news.get("ross_catalyst_valid") is True and news.get("dilution_flag") is False
            and not news.get("adverse") and news.get("news_diagnostic_status") == "catalyst_confirmed"
            and news.get("qualification_reason") == "verified_issuer_event_valid"
            and isinstance(handoff, dict) and handoff.get("schema") == "ross_catalyst_evidence_v1"
            and row.get("symbol") and handoff.get("symbol") == row["symbol"]
            and isinstance(ids, list) and isinstance(decisions, list)
            and any(isinstance(d, dict) and d.get("qualified") is True
                    and isinstance(d.get("evidence_id"), str) and d["evidence_id"].strip()
                    and d["evidence_id"] in ids for d in decisions)):
        pillars["catalyst"] = dict(value=raw, status=PillarStatus.PASS.value,
                                   reason="VERIFIED_EVENT_PARTIAL_COVERAGE")
        return pillars
    if raw == "DATA_UNAVAILABLE" or partial:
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
                technical_review=False,
                leader=leader, above_vwap=above, tight_spread=liquid, chart=c or None,
                expected=number(row.get("expected_phase_volume")), volume=number(row.get("volume")),
                actual_drop=row.get("focus_drop_reason") or row.get("drop_reason"))


# Only bounded reason codes are exported. No headline, identifier or URL.
EVENT_REASONS = frozenset({
    "issuer_subject_event_attributed", "listing_compliance_issuer_event_attributed",
    "research_only_evidence", "publication_time_unverified_update_only",
    "listing_compliance_provenance_unverified", "publication_provenance_unverified",
    "missing_future_or_stale_publication_time", "issuer_match_unverified",
    "dilution_or_offering", "form_8k_without_attributed_event", "no_catalyst_classification",
    "event_assertion_uncertain", "listing_compliance_assertion_uncertain_or_excluded",
    "listing_compliance_not_attributed_to_requested_issuer", "event_ownership_uncertain_or_other_issuer",
    "earnings_schedule_or_call_without_results", "event_not_attributed_to_requested_issuer",
    "issuer_event_attribution_uncertain", "NO_DECISION", "OTHER",
})


def event_reasons(news):
    """Count each reason once per evaluated row, even across syndicated copies."""
    decisions = news.get("qualification_decisions")
    if not isinstance(decisions, (tuple, list)) or not decisions:
        return ["NO_DECISION"]
    reasons = set()
    for decision in decisions:
        reason = decision.get("reason") if isinstance(decision, dict) else None
        reasons.add(reason if isinstance(reason, str) and reason in EVENT_REASONS else "OTHER")
    return sorted(reasons)


def emit_snapshot(rows, watch, focus, news, *, mode, policy, strategy, mock, cycle=None, drop_ledger=None,
                  inputs_by_symbol=None, as_of=None, costs=None, priors=None):
    if mode != "READ_ONLY" or policy != "ROSS_MOMENTUM" or strategy != "ross_momentum" or mock:
        return
    try:
        # A symbol-only ledger cannot disambiguate contracts. Preserve legacy
        # symbol-only traces only when all three stages omit contract identity.
        rows, watch, focus = list(rows), list(watch), list(focus)
        identities = {}
        def key(item):
            if not isinstance(item.get("symbol"), str):
                return None
            cid = item.get("con_id")
            if cid is not None and (type(cid) is not int or cid <= 0):
                return None
            return item.get("symbol"), cid

        for item in rows + watch + focus:
            if isinstance(item, dict) and isinstance(item.get("symbol"), str):
                identities.setdefault(item["symbol"], set()).add(key(item))
        watched = {key(r): r for r in watch if isinstance(r, dict) and key(r)}
        focused = {key(r) for r in focus if isinstance(r, dict) and key(r)}
        for original in rows:
            try:
                symbol = original.get("symbol")
                if not symbol:
                    continue
                identity = key(original)
                ambiguous = len(identities[symbol]) > 1 or identity is None
                bound = identity is not None and (identity[1] is not None or not ambiguous)
                in_watch = bound and identity in watched
                row = watched[identity] if in_watch else original
                if not ambiguous and not in_watch and drop_ledger and drop_ledger.get(symbol):
                    row = dict(row, drop_reason=drop_ledger[symbol])
                evidence = {} if ambiguous else news.get(symbol, {})
                result = compare(row, evidence)
                if (inputs_by_symbol is not None and in_watch and not ambiguous
                        and identity not in focused and as_of is not None):
                    result = _watch_result(row, news, inputs_by_symbol, as_of, costs, priors, cycle)
                result.update(cycle=cycle, watched=in_watch, focused=in_watch and identity in focused,
                              con_id=identity[1] if identity else None,
                              symbol_evidence_ambiguous=ambiguous,
                              event_reasons=event_reasons(evidence))
                print("[ROSS][SHADOW_V1] " + json.dumps(result, separators=(",", ":"), allow_nan=False))
            except Exception as exc:
                # A malformed diagnostic row cannot suppress the rest of the scan.
                print("[ROSS][SHADOW_ERROR] " + type(exc).__name__)
    except Exception as exc:
        # Diagnostic failure cannot replace an authoritative scanner decision.
        print("[ROSS][SHADOW_ERROR] " + type(exc).__name__)


def replay(row, news, inputs, *, as_of, prior=None, round_trip_cost=None, _watch_only=False):
    """Use a same-clock PatternInputs snapshot and completed one-minute and optional five-minute bars.

    prior is the previous session's verified daily snapshot with event attribution.
    Costs are per share, including estimated spread, commissions and slippage.
    """
    from collections.abc import Mapping
    from datetime import datetime, timedelta, timezone
    from src.strategies.common.candles.candle_types import Candle
    from src.strategies.ross_momentum.patterns.pattern_inputs import IndicatorSet, LevelSet, PatternInputs
    from zoneinfo import ZoneInfo
    from src.market_data.session_pct_change import previous_valid_trading_day

    def utc(value):
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(timezone.utc)
        return None

    def finite(value):
        return type(value) in (float, int) and number(value) is not None

    as_of = utc(as_of)
    symbol = row.get("symbol")
    if (not as_of or not isinstance(symbol, str) or not symbol.strip()
            or not isinstance(inputs, PatternInputs) or inputs.symbol != symbol
            or news.get("symbol", symbol) != symbol or utc(inputs.observed_at_utc) != as_of
            or utc(row.get("observed_at_utc", as_of)) != as_of
            or not isinstance(inputs.timeframe_candles, Mapping)
            or not isinstance(inputs.indicators, IndicatorSet) or not isinstance(inputs.levels, LevelSet)):
        return compare(row, news)
    # A chart can still be measured when its corresponding scanner pillar
    # is unresolved. Both records must agree and the veto must survive assess().
    if inputs.data_quality_flags and not _watch_only and (inputs.timeframe_provenance or {}).get("1m") != "READ_ONLY_WATCH_COMPLETED":
        return compare(row, news)
    if inputs.data_quality_flags:
        from src.domain.volume_evidence import READ_ONLY_VOLUME_DIAGNOSTIC
        allowed = {"NEWS_DELAYED": "catalyst", "VOLUME_UNIT_UNVERIFIED": "rvol",
                   READ_ONLY_VOLUME_DIAGNOSTIC: "rvol", "RVOL_UNKNOWN": "rvol",
                   "FLOAT_UNKNOWN": "float"}
        flags = row.get("data_quality_flags") or ()
        missing = compare(row, news)["missing"]
        if any(not isinstance(flag, str) or flag not in flags or allowed.get(flag) not in missing
               for flag in inputs.data_quality_flags):
            return compare(row, news)
        if ("NEWS_DELAYED" in inputs.data_quality_flags and
                row.get("catalyst_status") not in (None, "UNKNOWN", "DATA_UNAVAILABLE", "UNAVAILABLE")):
            return compare(row, news)

    def completed(frame, minutes):
        bars = inputs.timeframe_candles.get(frame)
        if not isinstance(bars, (list, tuple)) or len(bars) < 3:
            return None
        span = timedelta(minutes=minutes)
        end = as_of.replace(minute=as_of.minute - as_of.minute % minutes, second=0, microsecond=0)
        previous_stamp = None
        for bar in bars:
            if not isinstance(bar, Candle):
                return None
            stamp = utc(bar.timestamp)
            if (not stamp or stamp >= end or stamp.minute % minutes or stamp.second or stamp.microsecond
                    or (previous_stamp and stamp <= previous_stamp)
                    or not all(finite(v) for v in (bar.low, bar.open, bar.close, bar.high, bar.volume))
                    or not 0 < bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
                    or bar.volume <= 0):
                return None
            previous_stamp = stamp
        if utc(bars[-1].timestamp) != end - span or utc(bars[-3].timestamp) != end - 3 * span:
            return None
        return bars[-3:]

    bars = completed("1m", 1)
    if bars is None:
        return compare(row, news)
    a, b, last = bars
    five = completed("5m", 5)
    if "5m" in inputs.timeframe_candles and five is None:
        return compare(row, news)
    trend_5m = None
    if five:
        x, y, z = five
        if x.low < y.low < z.low and x.high < y.high < z.high:
            trend_5m = "UP"
        elif x.low > y.low > z.low and x.high > y.high > z.high:
            trend_5m = "DOWN"
        else:
            trend_5m = "MIXED"
    price = number(row.get("last_price"))
    if not price or price <= 0:
        return compare(row, news)
    prior = prior if isinstance(prior, Mapping) else {}
    previous = previous_valid_trading_day(as_of)
    published = utc(prior.get("event_at"))
    prior_clock = utc(prior.get("observed_at_utc", as_of))
    event_valid = bool(published and prior_clock and published <= prior_clock <= as_of
                       and published.astimezone(ZoneInfo("America/New_York")).date() == previous)
    prior_match = (prior_clock is not None and prior_clock <= as_of
                   and ("event_at" not in prior or event_valid)
                   and all(finite(prior.get(k)) for k in ("close", "high", "gain_pct"))
                   and finite(row.get("prev_close"))
                   and prior.get("symbol") == inputs.symbol and prior.get("date") == previous
                   and prior.get("verified") is True and prior.get("close") == row.get("prev_close")
                   and (number(prior.get("high")) or 0) >= (number(prior.get("close")) or 0) > 0)
    event = prior_match and event_valid
    continuation = (prior_match and (number(prior.get("gain_pct")) or 0) >= BASE.gap_min_pct
                    and price > number(prior["high"]) and last.close > number(prior["high"]))
    indicators = inputs.indicators
    fast, slow = number(indicators.ema9), number(indicators.ema20)
    resistance_levels = inputs.levels.resistance_levels
    if (not isinstance(resistance_levels, (list, tuple))
            or any(not finite(v) or v <= 0 for v in resistance_levels)
            or any(v is not None and not finite(v) for v in (indicators.ema9, indicators.ema20))):
        return compare(row, news)
    support_levels = inputs.levels.support_levels
    if (not isinstance(support_levels, (list, tuple))
            or any(not finite(v) or v <= 0 for v in support_levels)):
        return compare(row, news)
    supports = [v for v in support_levels if v <= price]
    levels = [v for v in resistance_levels if v >= price]
    if five:
        supports.extend(bar.low for bar in five if bar.low <= price)
        levels.extend(bar.high for bar in five if bar.high >= price)
    support = max(supports, default=None)
    resistance = min(map(float, levels), default=None)
    cost = number(round_trip_cost)
    risk = price - b.low
    room = bool(resistance and cost is not None and cost >= 0 and risk > 0
                and resistance - price - cost >= 2 * (risk + cost))
    # Use completed session evidence only inside this diagnostic. Never write
    # a derived value back to the scanner's authoritative quote or watchlist.
    vwap_source = "QUOTE" if (number(row.get("vwap")) or 0) > 0 else "MISSING"
    if inputs.timeframe_provenance.get("1m") == "READ_ONLY_WATCH_COMPLETED":
        from src.scanner.ross_watch_history import WatchMinute, session_window
        session, elapsed = session_window(as_of.replace(second=0, microsecond=0))
        source = inputs.indicator_provenance.get("vwap")
        if (elapsed and source == f"IBKR_TRADES_1M_WAP_{session}"
                and type(row.get("con_id")) is int and row["con_id"] > 0
                and finite(indicators.vwap) and indicators.vwap > 0
                and all(type(bar) is WatchMinute and bar.symbol == symbol
                        and bar.con_id == row["con_id"]
                        for bar in inputs.timeframe_candles["1m"][-elapsed:])):
            row = dict(row, vwap=indicators.vwap)
            vwap_source = source
    quote_time = utc(_timestamp(row.get("quote_received_at_utc")))
    result = compare(row, news, dict(
        vwap=number(row.get("vwap")), vwap_source=vwap_source,
        prior_event=event, continuation=continuation, higher_lows=a.low < b.low < last.low,
        breakout=last.close > max(a.high, b.high),
        volume_expansion=last.volume > max(a.volume, b.volume) and last.close > last.open,
        trend=bool(fast and slow and price > fast > slow > 0 and trend_5m != "DOWN"),
        trend_5m=trend_5m, support=support, room_after_costs=room,
        costs_available=cost is not None and cost >= 0, observed_at_utc=as_of.isoformat(),
        round_trip_cost=cost, ask=number(row.get("ask")),
        quote_received_at_utc=quote_time.isoformat() if quote_time else None,
        resistance=resistance, ema9=fast, ema20=slow, ema50=number(indicators.ema50),
        ema200=number(indicators.ema200), macd_histogram=number(indicators.macd_histogram)))

    # Replay only. Missing coverage remains unresolved even for a strong chart.
    chart = result["chart"]
    result["technical_review"] = (
        result["decision"] == "RECOVER_DATA"
        and result["missing"] == ["catalyst"] and not result["failed"]
        and result["pillars"]["catalyst"]["status"] in ("UNKNOWN", "UNAVAILABLE")
        and row.get("catalyst_status") in (None, "UNKNOWN", "DATA_UNAVAILABLE", "UNAVAILABLE")
        and news.get("news_diagnostic_status") != "stale_news"
        and result["leader"] and result["above_vwap"] and result["tight_spread"]
        and last.close > number(row.get("vwap"))
        and price > max(a.high, b.high)
        and all(chart[key] is True for key in (
            "trend", "higher_lows", "breakout", "volume_expansion", "room_after_costs"
        ))
    )
    return result


def _research_source(record):
    """Dataset provenance is independent of the quote feed status."""
    if not isinstance(record, dict):
        return None
    label = record.get("evidence_class")
    modes = {"SYNTHETIC": "SIM", "NATURAL_READ_ONLY": "READ_ONLY",
             "SUPERVISED_PAPER": "PAPER", "LIVE": "LIVE"}
    if isinstance(label, str) and label in modes and record.get("mode") == modes[label]:
        return label
    return None


def research_cohort(row, news, inputs, *, as_of, round_trip_cost, history=(), prior_dates=()):
    """Freeze a one-miss chart observation before reading any forward marks.

    Cost is per share, excluding the spread already represented by ask and bid.
    This is a screening experiment only. Never promotes Focus or emits intents.
    """
    from datetime import datetime, time, timezone
    from src.market_data.market_metrics_context import matched_clock_rvol
    from fractions import Fraction
    from src.market_data.session_pct_change import _pct_change, previous_valid_trading_day, resolve_market_session_label

    now = _timestamp(as_of)
    source = _research_source(row)
    if not source or not now or row.get("reference_is_previous_completed_session") is not True:
        return None
    # Freeze the catalyst assessment, including an unresolved status.
    # An article publication time cannot prove when the scanner knew about it.
    if not isinstance(news, dict) or (source != "SYNTHETIC" and "news_asof" not in row):
        return None
    for payload in (row, news):
        if "news_asof" in payload:
            assessed = _timestamp(payload["news_asof"])
            if assessed is None or assessed > now:
                return None
    prior_day = previous_valid_trading_day(now).isoformat()
    if row.get("reference_trading_date") not in (prior_day, prior_day.replace("-", "")):
        return None
    basis = row.get("adv20_volume_basis")
    completed = _timestamp(basis.get("completed_at_utc")) if isinstance(basis, dict) else None
    if completed is None or completed > now:
        return None

    # Display rounding can move a sub-threshold gain into any study group.
    # Compare decimal quote prices exactly, including the inclusive boundary.
    last = number(row.get("last_price"))
    previous = number(row.get("prev_close"))
    if last is None or previous is None or previous <= 0 or last <= 0:
        return None
    gain = 100 * (Fraction(str(last)) / Fraction(str(previous)) - 1)
    if gain < Fraction(str(BASE.gap_min_pct)) or number(row.get("pct_change")) != _pct_change(last, previous):
        return None

    result = replay(row, news, inputs, as_of=as_of, round_trip_cost=round_trip_cost)
    chart = result["chart"]
    tick = row.get("volume_evidence")
    received = _timestamp(row.get("quote_received_at_utc"))
    trade = _timestamp(row.get("quote_timestamp_utc"))
    cost = number(round_trip_cost)
    market_time = _timestamp(tick.get("market_timestamp_utc")) if isinstance(tick, dict) else None
    if (not chart or not now or not received or not trade or not trade <= received <= now
            or resolve_market_session_label(now) != row.get("session")
            or market_time != trade or row.get("snapshot_timeout") or row.get("price_status") == "STALE"
            or any(flag != "NEWS_DELAYED" or not result["technical_review"]
                   for flag in (row.get("data_quality_flags") or ()))
            or (now - trade).total_seconds() > 2 or cost is None or cost < 0
            or not isinstance(tick, dict) or tick.get("scanner_session") != row.get("session")
            or row.get("session") not in ("PRE", "RTH_OPEN", "RTH_MID", "RTH_LATE")
            or not row.get("float_source") or not row.get("float_asof")
            or not (result["leader"] and result["tight_spread"] and result["above_vwap"])
            or not all(chart[key] is True for key in (
                "trend", "higher_lows", "breakout", "volume_expansion", "room_after_costs"))
            or result["decision"] == "BLOCKED"):
        return None
    # A matching ticker and decision clock do not establish chart contract identity.
    row_con_id = row.get("con_id")
    row_symbol = row.get("symbol")
    if (type(row_con_id) is not int or row_con_id <= 0
            or not isinstance(row_symbol, str) or not row_symbol.strip()):
        return None
    chart_identity = inputs.candidate_identity
    if chart_identity is None:
        if source != "SYNTHETIC":
            return None
    elif (type(chart_identity.con_id) is not int or chart_identity.con_id <= 0
          or chart_identity.con_id != row_con_id
          or row_symbol.strip().upper() not in chart_identity.aliases):
        return None
    ask = number(row.get("ask"))
    support = inputs.timeframe_candles["1m"][-2].low
    if (not ask or not number(row.get("bid")) <= last <= ask or ask <= support
            or chart["resistance"] - ask - cost < 2 * (ask - support + cost)):
        return None
    dates = basis.get("selected_dates")
    if not isinstance(dates, tuple) or len(dates) != 20 or dates[-1] != prior_day:
        return None
    # Noon UTC stays on the same New York date across both DST transitions.
    cursor = now
    for selected in reversed(dates):
        expected = previous_valid_trading_day(cursor)
        if selected != expected.isoformat():
            return None
        cursor = datetime.combine(expected, time(12), tzinfo=timezone.utc)
    if result["technical_review"]:
        group = "UNKNOWN_CATALYST"
    elif result["decision"] == "STRICT_WATCH" and result["shadow_focus"]:
        group = "STRICT"
    elif result["shadow_focus"] and result["failed"] == ["rvol"]:
        ratio = matched_clock_rvol(tick, history, prior_dates=prior_dates)
        if (ratio is None or ratio < STRICT_RVOL or result["volume"] / ratio < MIN_EXPECTED
                or {day.isoformat() for day in prior_dates} != set(dates)):
            return None
        group = "MATCHED_CLOCK"
    elif result["shadow_focus"] and result["failed"] == ["float"]:
        if result["volume"] < result["pillars"]["float"]["value"]:
            return None
        group = "FLOAT_TURNOVER"
    else:
        return None
    return dict(evidence_class=source, mode=row["mode"], group=group, session=row["session"], symbol=row["symbol"], con_id=row["con_id"], at=now,
                ask=ask, cost=cost, execution_allowed=False)


def five_minute_mark(observation, quote):
    """Net per-share screen return in dollars. Missing marks are never zero P&L."""
    from datetime import timedelta
    source = _research_source(observation)
    if not source or _research_source(quote) != source:
        return None
    received = _timestamp(quote.get("quote_received_at_utc"))
    stamp = _timestamp(quote.get("quote_timestamp_utc"))
    bid, ask = number(quote.get("bid")), number(quote.get("ask"))
    if (not stamp or not received or not timedelta(0) <= received - stamp <= timedelta(seconds=2)
            or quote.get("snapshot_timeout") or quote.get("price_status") == "STALE"
            or stamp != observation["at"] + timedelta(minutes=5)
            or type(quote.get("con_id")) is not int or quote["con_id"] != observation["con_id"]
            or quote.get("symbol") != observation["symbol"] or quote.get("data_quality_flags")
            or quote.get("market_data_status") != "LIVE" or quote.get("halted") is not False
            or not bid or not ask or not 0 < bid <= ask):
        return None
    from decimal import Decimal
    return float(Decimal(str(bid)) - Decimal(str(observation["ask"])) - Decimal(str(observation["cost"])))


def summarize_research_marks(pairs):
    """Partition before deduplication so different datasets cannot displace each other."""
    partitions = {}
    rejected = 0
    for observation, quote in pairs:
        if observation is None:
            continue
        source = _research_source(observation)
        if not source:
            rejected += 1
            continue
        partitions.setdefault(source, []).append((observation, quote))
    return dict(by_evidence={key: _summarize_source(items) for key, items in partitions.items()},
                rejected_provenance=rejected, execution_allowed=False)


def _summarize_source(pairs):
    """First qualifying screen per NY date, phase and contract, before outcomes."""
    from math import fsum
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    first = {}
    for observation, quote in pairs:
        at = observation["at"]
        key = (at.astimezone(ny).date(), observation["session"], observation["con_id"])
        previous = first.get(key)
        if previous is None or at < previous[0]["at"]:
            first[key] = (observation, quote, False)
        elif at == previous[0]["at"] and (observation != previous[0] or quote != previous[1]):
            first[key] = (previous[0], None, True)

    groups = {}
    conflicts = 0
    for observation, quote, conflict in first.values():
        if conflict:
            conflicts += 1
            continue
        bucket = groups.setdefault(observation["session"], {}).setdefault(observation["group"], [])
        bucket.append(five_minute_mark(observation, quote) if isinstance(quote, dict) else None)
    for session in groups.values():
        for name, values in session.items():
            marks = [v for v in values if v is not None]
            session[name] = dict(screens=len(values), measured=len(marks), missing=len(values)-len(marks),
                                 positive=sum(v > 0 for v in marks), negative=sum(v < 0 for v in marks),
                                 flat=sum(v == 0 for v in marks),
                                 mean_net_usd_per_share=fsum(marks)/len(marks) if marks else None)
    return dict(mode=pairs[0][0]["mode"], by_session=groups, conflicting_first_screens=conflicts, execution_allowed=False)


def _watch_result(row, news, inputs_by_symbol, as_of, costs, priors, cycle):
    symbol = row["symbol"]
    evidence = news.get(symbol, {})
    inputs = inputs_by_symbol.get(symbol)
    result = replay(row, evidence, inputs, as_of=as_of, prior=(priors or {}).get(symbol),
                    round_trip_cost=(costs or {}).get(symbol), _watch_only=True)
    status = "MISSING_INPUTS" if inputs is None else "INVALID_INPUTS"
    if result["chart"] is not None:
        status = "EVALUATED"
    if type(row.get("con_id")) is int and row["con_id"] > 0:
        result["con_id"] = row["con_id"]
    result.update(replay_status=status, watched=True, focused=False, cycle=cycle,
                  event_reasons=event_reasons(evidence))
    if status == "EVALUATED" and inputs.timeframe_provenance.get("1m") == "READ_ONLY_WATCH_COMPLETED":
        try:
            _review_measured_watch(result, row, evidence, inputs, as_of, costs, priors)
        except Exception as exc:
            # Optional measurement must not remove the original selection evidence.
            result["pattern_review"] = dict(status="ERROR", error=type(exc).__name__,
                                            execution_allowed=False)
    return result


def _review_measured_watch(result, row, evidence, inputs, as_of, costs, priors):
    from src.execution.commission_model import one_share_cost_scenarios
    from src.strategies.ross_momentum.patterns.watch_patterns import review_watch_patterns

    symbol = result["symbol"]
    selection = result
    basis = "SUPPLIED"
    if costs is None:
        scenarios = one_share_cost_scenarios(bid=row.get("bid"), ask=row.get("ask"))
        result["cost_scenarios"] = scenarios
        basis = "NO_COST_EVIDENCE"
        if set(scenarios) == {"FIXED", "TIERED_FIRST"}:
            # Room after costs decreases monotonically. Require the higher
            # modeled cost to pass and retain the original unpriced verdict.
            worst = max(v["round_trip_cost"] for v in scenarios.values())
            measured = replay(row, evidence, inputs, as_of=as_of, prior=(priors or {}).get(symbol),
                              round_trip_cost=worst, _watch_only=True)
            selection = dict(result, **measured)
            basis = "OFFLINE_MODEL"
            result["modeled_review"] = dict(
                round_trip_cost=worst, room_after_costs=measured["chart"]["room_after_costs"],
                technical_review=measured["technical_review"], shadow_focus=measured["shadow_focus"])
    elif not result["chart"]["costs_available"]:
        basis = "NO_COST_EVIDENCE"
    report = review_watch_patterns(selection, inputs)
    result["pattern_review"] = dict(report, cost_basis=basis)


def replay_watchlist(watch, focus, news, inputs_by_symbol, *, as_of, costs=None, priors=None, cycle=None):
    """Compare unfocused watch rows from one scan using already available chart inputs.

    Supply the scan's decision clock, never a later chart retrieval time.
    Costs, prior-session records, news and PatternInputs are keyed by symbol.
    No requests, order intents, promotion or changes to scanner rows.
    """
    from collections import Counter
    watch = list(watch)
    multiplicity = Counter(row["symbol"] for row in watch)
    focused = {row["symbol"] for row in focus}
    results = []
    for row in watch:
        symbol = row["symbol"]
        if symbol in focused:
            continue
        if multiplicity[symbol] != 1:
            results.append(dict(symbol=symbol, cycle=cycle, watched=True, focused=False,
                                replay_status="AMBIGUOUS_SYMBOL", execution_allowed=False,
                                shadow_focus=False, technical_review=False, chart=None))
            continue
        try:
            results.append(_watch_result(row, news, inputs_by_symbol, as_of, costs, priors, cycle))
        except (ValueError, TypeError, AttributeError, OverflowError, KeyError) as exc:
            results.append(dict(symbol=symbol, cycle=cycle, watched=True, focused=False,
                                replay_status="ERROR", error=type(exc).__name__,
                                shadow_focus=False, technical_review=False, chart=None))
    return results
