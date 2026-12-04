"""Shared Opening Range Breakout (ORB) pattern detection."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from math import isfinite

from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from src.strategies.ross_momentum.patterns.pattern_inputs import PatternInputs
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult
from src.strategies.strategy_contracts import SessionContext
from src.strategies.ross_momentum.strategy_policy import ORB_DESCRIPTIVE_OBJECTIVE
from src.utils.time_utils import to_ny_time

_ORB_RANGE_LOCK: dict[tuple[str, str, int | None], tuple[float, float, float]] = {}


def _safe_float(value: object) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def completed_opening_range_candles(candles: Sequence[Candle], observed_at_utc: datetime | None) -> list[Candle]:
    """Return the five completed 1m bars of the observed New York opening range."""
    if not isinstance(observed_at_utc, datetime) or observed_at_utc.utcoffset() is None:
        return []
    local = to_ny_time(observed_at_utc)
    start = local.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
    end = start + timedelta(minutes=5)
    if observed_at_utc < end:
        return []
    opening = [bar for bar in candles
        if isinstance(bar.timestamp, datetime) and bar.timestamp.utcoffset() is not None
        and start <= bar.timestamp < end]
    expected = [start + timedelta(minutes=index) for index in range(5)]
    if [bar.timestamp for bar in opening] != expected:
        return []
    if abcd_candle_rejection(opening, observed_at_utc=observed_at_utc, require_clock=True):
        return []
    return opening


def resolve_opening_range_candles(inputs: PatternInputs) -> list[Candle]:
    retained = inputs.levels.opening_range_candles
    source = inputs.candles if retained is None else retained
    return completed_opening_range_candles(source, inputs.observed_at_utc)


def _resolve_orb_range(inputs: PatternInputs) -> tuple[tuple[float, float, float] | None, str | None]:
    observed_at = inputs.observed_at_utc
    session_key = None
    if observed_at is not None:
        rejection = abcd_candle_rejection(inputs.candles, observed_at_utc=observed_at, require_clock=True)
        if rejection:
            return None, rejection
        local = to_ny_time(observed_at)
        opening_end = local.replace(hour=9, minute=35, second=0, microsecond=0)
        if inputs.candles[-1].timestamp < opening_end:
            return None, "incomplete_opening_range_window"
        opening = resolve_opening_range_candles(inputs)
        retained = inputs.levels.opening_range_candles
        con_id = inputs.levels.opening_range_con_id
        if retained is None or (opening and type(con_id) is int and con_id > 0):
            session_key = inputs.symbol.upper(), local.date().isoformat(), con_id if retained is not None else None
            if session_key in _ORB_RANGE_LOCK:
                return _ORB_RANGE_LOCK[session_key], None
    else:
        # Clockless component callers may supply explicit range anchors. Such
        # observations cannot populate the live session's completed range lock.
        key_levels = inputs.levels.key_levels or {}
        provided_orh = _safe_float(key_levels.get("OPENING_RANGE_HIGH"))
        provided_orl = _safe_float(key_levels.get("OPENING_RANGE_LOW"))
        if provided_orh is not None and provided_orl is not None:
            opening = inputs.candles[:5]
            return (provided_orh, provided_orl, sum(float(bar.volume) for bar in opening) / len(opening)), None
        opening = completed_opening_range_candles(inputs.candles, inputs.candles[-1].timestamp)
    if not opening:
        return None, "missing_opening_range_timestamps"
    measured = (max(float(bar.high) for bar in opening), min(float(bar.low) for bar in opening),
        sum(float(bar.volume) for bar in opening) / len(opening))
    if session_key is not None:
        _ORB_RANGE_LOCK[session_key] = measured
    return measured, None


def detect_orb(inputs: PatternInputs) -> PatternResult:
    """Detect true long-side opening range breakout with full quality gates."""

    def reject(reason: str, *, quality_flags: list[str] | None = None) -> PatternResult:
        print(f"[PATTERN] ORB detected=False symbol={inputs.symbol}")
        print(f"[PATTERN][REJECT] reason={reason} symbol={inputs.symbol}")
        return PatternResult(
            setup_id="P_ORB",
            pattern_name="Opening Range Breakout",
            pattern_family=PatternFamily.BREAKOUT,
            detected=False,
            direction=Direction.LONG,
            confidence=0.0,
            setup_quality_tags=quality_flags or [],
            setup_family_id="OPENING_RANGE_BREAKOUT",
            entry_zone=None,
            stop_suggestion=None,
            rationale_text=f"Rejected: {reason}",
            rejection_reason=reason,
            risk_flags=[],
            data_quality_flags=list(inputs.data_quality_flags),
            trigger_type="XL_ORB_BREAK",
        )

    if len(inputs.candles) < 6:
        return reject("insufficient_1m_candles")

    session_label = str(inputs.session_context.value if hasattr(inputs.session_context, "value") else inputs.session_context).upper()
    session_phase = str((inputs.news_context or {}).get("session_phase") or "").upper()
    if session_label != SessionContext.REGULAR.value and session_phase not in {"RTH_OPEN", "MORNING"}:
        return reject("session_not_rth_open_or_morning")

    premarket_high = _safe_float(inputs.levels.premarket_high)
    premarket_low = _safe_float(inputs.levels.premarket_low)
    if premarket_high is None or premarket_low is None:
        return reject("missing_premarket_levels")

    vwap = _safe_float(inputs.indicators.vwap)
    ema9 = _safe_float(inputs.indicators.ema9)
    ema20 = _safe_float(inputs.indicators.ema20)
    if vwap is None or ema9 is None or ema20 is None:
        return reject("missing_required_indicators")

    macd = _safe_float((inputs.news_context or {}).get("macd"))
    if macd is None:
        macd = _safe_float((inputs.news_context or {}).get("macd_hist"))
    if macd is None:
        # The authoritative input builder computes MACD here, not in news.
        # Keep legacy explicit context precedence and the positive-MACD gate.
        macd = _safe_float(inputs.indicators.macd_line)
        if macd is not None and not isfinite(macd):
            macd = None
    if macd is None:
        return reject("missing_macd")

    rvol = _safe_float(inputs.liquidity_context.rvol)
    spread_raw = _safe_float(inputs.liquidity_context.spread)
    if rvol is None or spread_raw is None:
        return reject("missing_liquidity_context")

    last = inputs.candles[-1]
    prev = inputs.candles[-2]
    opening_range, range_error = _resolve_orb_range(inputs)
    if range_error:
        return reject(range_error)
    if opening_range is None:
        return reject("missing_orh_or_orl")
    orh, orl, opening_avg_volume = opening_range

    if float(prev.high) < (orh * 0.999):
        return reject("price_not_near_orh")

    if float(last.high) <= orh:
        return reject("no_break_above_orh")
    if float(last.close) <= orh:
        return reject("no_hold_above_orh")

    if float(last.volume) <= opening_avg_volume:
        return reject("breakout_volume_below_opening_average")

    if float(last.close) <= vwap:
        return reject("price_below_vwap")
    if macd <= 0:
        return reject("macd_not_positive")

    spread_pct = spread_raw if spread_raw < 1 else spread_raw / max(float(last.close), 1e-9)
    spread_threshold = 0.01
    if rvol < 1.5:
        return reject("rvol_below_threshold")
    if spread_pct > spread_threshold:
        return reject("spread_too_wide")

    stop_anchor = orl
    if stop_anchor is None:
        return reject("missing_stop_anchor")

    risk_per_share = float(last.close) - float(stop_anchor)
    extension_too_large = risk_per_share <= 0 or (risk_per_share / max(float(last.close), 1e-9)) > 0.05
    if extension_too_large:
        return reject("extension_too_large")

    confidence = 0.70
    confidence += min(0.12, max(0.0, rvol - 1.5) * 0.04)
    confidence += 0.06 if float(last.close) > max(orh, premarket_high) else 0.0
    confidence += 0.05 if float(last.close) > ema9 > ema20 else 0.0
    confidence = min(0.95, confidence)

    print(f"[PATTERN] ORB detected=True symbol={inputs.symbol}")
    return PatternResult(
        setup_id="P_ORB",
        pattern_name="Opening Range Breakout",
        pattern_family=PatternFamily.BREAKOUT,
        detected=True,
        direction=Direction.LONG,
        confidence=confidence,
        setup_quality_tags=["break_above_orh", "hold_confirmed", "above_vwap", "macd_positive"],
        setup_family_id="OPENING_RANGE_BREAKOUT",
        entry_zone=f"break_above_orh:{orh:.4f}",
        stop_suggestion=f"orb_low:{stop_anchor:.4f}",
        target_suggestion=ORB_DESCRIPTIVE_OBJECTIVE,
        rationale_text=(
            "ORB long confirmed with break+hold above ORH, strong breakout volume, VWAP support, "
            f"positive MACD, and liquidity pass. orh={orh:.4f} orl={orl:.4f} "
            f"close={float(last.close):.4f} rvol={rvol:.2f} spread_pct={spread_pct:.4f}."
        ),
        rejection_reason=None,
        risk_flags=[] if risk_per_share / max(float(last.close), 1e-9) <= 0.04 else ["WIDE_RISK_PER_SHARE"],
        data_quality_flags=list(inputs.data_quality_flags),
        trigger_type="XL_ORB_BREAK",
        trigger_level=orh,
        stop_level=stop_anchor,
        invalidation_level=stop_anchor,
    )
