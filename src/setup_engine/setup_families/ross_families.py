"""Canonical Ross setup family primitives for setup engine reuse."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import isfinite
from numbers import Real
from statistics import mean

from src.adapters.data.historical_bar_timeframes import resolve_intraday_timeframe_request
from src.setup_engine.setup_families.key_level_helpers import (
    level_candidates_for_inputs,
    nearest_relevant_key_level,
)
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.watchlist_measurement import finite_measurement
from src.strategies.common.patterns.pattern_cup_handle import detect_cup_handle
from src.strategies.common.patterns.pattern_orb import resolve_opening_range_candles
from src.strategies.common.patterns.pattern_parabolic_exhaustion import detect_parabolic_exhaustion
from src.strategies.common.patterns.pullback_utils import has_contiguous_candle_history
from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
from src.strategies.ross_momentum.patterns.pattern_base import PatternBase
from src.strategies.ross_momentum.patterns.pattern_inputs import PatternInputs, _timeframe_provenance
from src.strategies.ross_momentum.policy.pattern_input_policy import PatternInputPolicy
from src.strategies.ross_momentum.patterns.pattern_types import Direction, PatternFamily, PatternResult
from src.strategies.strategy_contracts import SessionContext
from src.utils.time_utils import to_ny_time


def _avg_volume(candles, lookback: int = 8) -> float:
    if not candles:
        return 0.0
    sample = candles[-lookback:] if len(candles) >= lookback else candles
    return mean(c.volume for c in sample)


def _safe_float(value: object) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _safe_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if type(value) in (int, float) and value in (0, 1):
        return bool(value)
    if type(value) is not str:
        return None
    text = value.strip().lower()
    if text in {"1", "true", "yes", "y", "on", "active"}:
        return True
    if text in {"0", "false", "no", "n", "off", "inactive"}:
        return False
    return None


class GapGoPattern(PatternBase):
    pattern_id = "P_GAP_GO"
    name = "Gap & Go"
    family = PatternFamily.GAP_OPEN
    direction_bias = Direction.LONG

    @staticmethod
    def _offline_pmh_measurement(pmh, increment, previous, completed):
        """Measure validated replay fixtures only. Never builds a PatternResult."""
        from decimal import Context, Decimal as D, localcontext

        # Price bands can differ between the level, confirmation and stop.
        tick = increment if callable(increment) else lambda _: increment
        # Bounded prices have at most 22 digits. Isolate exact arithmetic from
        # ambient Decimal rounding that could turn an off-grid stop into a pass.
        with localcontext(Context(prec=32)):
            stop = pmh - max(D("0.01"), pmh * D("0.001"))
            if stop <= 0 or stop % tick(stop) or pmh % tick(pmh):
                raise ValueError("off-grid reference or stop")
        cross = None
        for bar in completed:
            prior, previous = previous, bar.close
            if cross is None:
                if prior <= pmh < bar.close:
                    with localcontext(Context(prec=32)):
                        if bar.close % tick(bar.close):
                            raise ValueError("off-grid confirmation")
                    if bar.low <= stop:
                        raise ValueError("ambiguous cross and stop")
                    cross = bar.start + timedelta(seconds=10)
            elif bar.low <= stop:
                return ("STOP_TOUCHED", stop, cross)
            elif bar.close <= pmh:
                return ("INVALIDATED", stop, cross)
        return ("CROSSED" if cross else "NO_CROSS", stop, cross)

    @staticmethod
    def validated_candles(candles, *, clock, timeframe, require_clock, completed_only=True):
        rejection = abcd_candle_rejection(candles, observed_at_utc=clock, require_clock=require_clock)
        if rejection:
            return rejection, []
        if clock is None:
            return None, list(candles)  # Legacy diagnostic calls; no entry authority.
        if isinstance(clock, str):
            clock = datetime.fromisoformat(clock)
        interval = {"1m": 60, "m1": 60, "5m": 300, "m5": 300, "10s": 10}.get(str(timeframe).lower())
        if interval is None:
            return "UNKNOWN_CANDLE_INTERVAL", []
        if not completed_only:
            return None, list(candles)  # Approved intrabar execution; source structure stays completed.
        completed = [c for c in candles if
            (c.get("timestamp") if isinstance(c, dict) else c.timestamp)
            + timedelta(seconds=interval) <= clock]
        if not has_contiguous_candle_history(completed, interval):
            return "GAPPED_CANDLE_STRUCTURE", []
        return None, completed

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        clock = inputs.observed_at_utc
        original_count = len(inputs.candles)
        rejection, completed = self.validated_candles(inputs.candles, clock=clock,
            timeframe=inputs.timeframe, require_clock=bool(inputs.timeframe_provenance))
        if rejection:
            return self._rejected("GAP_GO_" + rejection, inputs)
        inputs = replace(inputs, candles=completed)
        if inputs.session_context not in {SessionContext.PRE, SessionContext.REGULAR}:
            return self._rejected("SESSION_NOT_SUPPORTED", inputs)
        if len(inputs.candles) < 4:
            return self._rejected("MISSING_PRICE_MOMENTUM", inputs)

        key_levels = inputs.levels.key_levels or {}
        # Select the first supplied measurement before parsing it. A malformed
        # primary level cannot disappear in favour of a different breakout.
        references = []
        for candidates in (
            (inputs.levels.premarket_high, key_levels.get("PREMARKET_HIGH")),
            (inputs.levels.prior_close, key_levels.get("PRIOR_CLOSE")),
            (inputs.levels.hod, key_levels.get("HOD")),
            (key_levels.get("OPENING_RANGE_HIGH"), key_levels.get("ORB_HIGH"),
             key_levels.get("BREAKOUT_RANGE_UPPER")),
        ):
            raw = next((candidate for candidate in candidates if candidate is not None), None)
            value = finite_measurement(raw)
            if raw is not None and (value is None or value <= 0):
                return self._rejected("GAP_GO_INVALID_LEVEL_CONTEXT", inputs)
            references.append(value)
        premarket_high, prior_close, hod, opening_range_high = references
        if premarket_high is None and opening_range_high is None and hod is None and prior_close is None:
            return self._rejected("MISSING_KEY_LEVELS", inputs)

        last = inputs.candles[-1]
        prev = inputs.candles[-2]
        intraday_low = min(float(c.low) for c in inputs.candles)
        if last.close <= intraday_low:
            return self._rejected("MISSING_PRICE_MOMENTUM", inputs)

        if prior_close is None or prior_close <= 0:
            return self._rejected("INSUFFICIENT_GAP", inputs)
        gap_pct = (last.close - prior_close) / prior_close
        if gap_pct <= 0.0:
            return self._rejected("INSUFFICIENT_GAP", inputs)

        price = float(last.close)
        press_pmh = premarket_high is not None and price >= premarket_high
        press_orh = opening_range_high is not None and price >= opening_range_high
        press_hod = hod is not None and price >= hod
        continuation_above_prior_close = prior_close is not None and price > prior_close and price > float(prev.close)
        if not any([press_pmh, press_orh, press_hod, continuation_above_prior_close]):
            return self._rejected("NOT_AT_BREAKOUT_LEVEL", inputs)

        rvol = finite_measurement(inputs.liquidity_context.rvol)
        if inputs.liquidity_context.rvol is not None and (rvol is None or rvol < 0):
            return self._rejected("GAP_GO_INVALID_LIQUIDITY_CONTEXT", inputs)
        if rvol is None:
            return self._rejected("MISSING_TRADABILITY_CONTEXT", inputs)
        if inputs.session_context == SessionContext.PRE:
            min_rvol = 0.3
        elif inputs.session_context == SessionContext.REGULAR:
            min_rvol = 1.0
        else:
            min_rvol = 0.5
        if rvol < min_rvol:
            return self._rejected("INSUFFICIENT_RVOL", inputs)

        structure_ctx = inputs.news_context if inputs.news_context is not None else {}
        if not isinstance(structure_ctx, Mapping):
            return self._rejected("GAP_GO_INVALID_STRUCTURE_CONTEXT", inputs)
        flags = {}
        for name in ("trend_up", "impulse_active", "consolidation_active",
                     "compression_active", "continuation_pressure"):
            raw_flag = structure_ctx.get(name)
            if raw_flag is None:
                continue
            parsed = _safe_bool(raw_flag)
            if parsed is None:
                return self._rejected("GAP_GO_INVALID_STRUCTURE_CONTEXT", inputs)
            flags[name] = parsed
        ema9 = finite_measurement(inputs.indicators.ema9)
        vwap = finite_measurement(inputs.indicators.vwap)
        if ((inputs.indicators.ema9 is not None and (ema9 is None or ema9 <= 0))
                or (inputs.indicators.vwap is not None and (vwap is None or vwap <= 0))):
            return self._rejected("GAP_GO_INVALID_INDICATOR_CONTEXT", inputs)
        structure_known = bool(flags)
        if structure_known:
            structure_ok = (
                flags.get("trend_up") or flags.get("impulse_active")
                or (flags.get("continuation_pressure")
                    and (flags.get("consolidation_active") or flags.get("compression_active")))
            )
        else:
            # Conservative fallback: require continuation structure visible in candles and trend references.
            structure_ok = (
                float(last.close) > float(prev.close)
                and float(last.high) >= float(prev.high)
                and (ema9 is None or price >= ema9)
                and (vwap is None or price >= vwap)
            )
        if not structure_ok:
            return self._rejected("WEAK_STRUCTURE", inputs)

        spread = finite_measurement(inputs.liquidity_context.spread)
        if inputs.liquidity_context.spread is not None and (spread is None or spread < 0):
            return self._rejected("GAP_GO_INVALID_LIQUIDITY_CONTEXT", inputs)
        if spread is None:
            return self._rejected("MISSING_TRADABILITY_CONTEXT", inputs)
        spread_pct = spread if spread < 1 else spread / max(price, 1e-9)
        if spread_pct > 0.08:
            return self._rejected("WIDE_SPREAD", inputs)

        float_millions = finite_measurement(inputs.liquidity_context.float_millions)
        if inputs.liquidity_context.float_millions is not None and (float_millions is None or float_millions <= 0):
            return self._rejected("GAP_GO_INVALID_LIQUIDITY_CONTEXT", inputs)
        risk_flags: list[str] = []
        if float_millions is None:
            risk_flags.append("FLOAT_CONTEXT_MISSING")
        elif float_millions <= 8.0:
            risk_flags.append("LOW_FLOAT")
        if not structure_known:
            risk_flags.append("STRUCTURE_CONTEXT_MISSING")

        volume_ok = float(last.volume) >= _avg_volume(inputs.candles)
        above_vwap = vwap is not None and price >= vwap
        setup_tags = ["HIGH_RVOL", "LEVEL_PRESSURE", "OPENING_MOMENTUM"]
        if inputs.session_context == SessionContext.PRE:
            setup_tags.append("PREMARKET_STRENGTH")
        if above_vwap:
            setup_tags.append("ABOVE_VWAP")
        if float_millions is not None and float_millions <= 8.0:
            setup_tags.append("LOW_FLOAT")

        confidence = min(0.9, 0.62 + min(gap_pct, 0.25) * 0.8 + (0.08 if volume_ok else 0.0) + (0.06 if structure_known else 0.0))
        if press_pmh:
            trigger_type, reference, reference_name = "PMH_BREAK", premarket_high, "premarket_high"
        elif press_hod:
            trigger_type, reference, reference_name = "HOD_BREAK", hod, "hod"
        elif press_orh:
            trigger_type, reference, reference_name = "BREAK_AND_HOLD", opening_range_high, "opening_range_high"
        else:
            # Prior-close pressure is context, not an approved breakout anchor.
            return self._rejected("GAP_GO_TRIGGER_REFERENCE_UNDEFINED", inputs)
        if above_vwap:
            setup_tags.append("VWAP_ABOVE")
        print(f"[PATTERN] {inputs.symbol} {self.name} DETECTED LONG conf={confidence:.2f}")
        return PatternResult(
            setup_id=self.pattern_id, setup_family_id="GAP_GO", pattern_name=self.name,
            pattern_family=self.family, detected=True, direction=Direction.LONG,
            confidence=confidence, setup_quality_tags=setup_tags, tags=list(setup_tags),
            rationale_text=(
                "Gap-up continuation context is active with level pressure and session-aligned participation.\n"
                f"Gap%={gap_pct:.2%}, close={price:.2f}, PMH={premarket_high}, ORH={opening_range_high}, "
                f"HOD={hod}, RVOL={rvol:.2f}, spread={spread:.4f}."
            ),
            entry_zone="Break/hold continuation through PMH/ORH/HOD context",
            stop_suggestion="Under premarket high or opening pullback low",
            target_suggestion="Range expansion toward HOD extension",
            risk_flags=risk_flags, data_quality_flags=list(inputs.data_quality_flags),
            trigger_type=trigger_type, trigger_level=reference,
            # No approved offset below PMH or measured opening-pullback window is
            # supplied by this detector. Generic LOD/EMA/min-low is not authority.
            stop_level=None, invalidation_level=None,
            setup_metadata={
                "trigger_reference_name": reference_name,
                "trigger_reference_level": reference,
                "entry_contract_block_reason": "gap_go_structural_stop_authority_missing",
                "observed_at_utc": clock.isoformat() if clock else None,
                "source_timeframe": inputs.timeframe,
                "timeframe_provenance": dict(inputs.timeframe_provenance),
                "level_provenance": dict(inputs.level_provenance),
                "source_bar_count": original_count,
                "completed_bar_count": len(inputs.candles),
                "source_timestamps": [c.timestamp.isoformat() if isinstance(c.timestamp, datetime) else None
                                      for c in inputs.candles],
            },
        )

class FirstPullbackPattern(PatternBase):
    pattern_id = "P_FIRST_PULLBACK"
    name = "First Pullback"
    family = PatternFamily.PULLBACK
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        candles = inputs.candles
        if len(candles) < 6:
            return self._rejected("insufficient candles", inputs)
        rejection = abcd_candle_rejection(candles[-6:], observed_at_utc=inputs.observed_at_utc,
            require_clock=bool(inputs.timeframe_provenance))
        if rejection:
            return self._rejected("malformed_candles" if rejection == "INVALID_CANDLE_DATA"
                                  else "FIRST_PULLBACK_" + rejection, inputs)
        clock = inputs.observed_at_utc
        completion_metadata = {}
        if clock is not None:
            if isinstance(clock, str):
                clock = datetime.fromisoformat(clock)  # Validated above.
            seconds = {"1m": 60, "m1": 60, "5m": 300, "m5": 300, "10s": 10}.get(str(inputs.timeframe).lower())
            if seconds is None:
                return self._rejected("FIRST_PULLBACK_UNKNOWN_CANDLE_INTERVAL", inputs)
            # The five structural bars must be complete. The final reclaim
            # candle supplies no anchors; retain existing direct-break timing.
            structure_completed_at = candles[-2].timestamp + timedelta(seconds=seconds)
            if structure_completed_at > clock:
                return self._rejected("FIRST_PULLBACK_INCOMPLETE_STRUCTURE", inputs)
            if not has_contiguous_candle_history(candles[-6:-1], seconds):
                return self._rejected("FIRST_PULLBACK_GAPPED_STRUCTURE", inputs)
            if candles[-1].timestamp < structure_completed_at:
                return self._rejected("FIRST_PULLBACK_RECLAIM_PRECEDES_COMPLETED_STRUCTURE", inputs)
            completion_metadata["structure_completed_at"] = structure_completed_at.isoformat()
        impulse = candles[-6:-3]
        pullback = candles[-3:-1]
        trigger = candles[-1]
        impulse_gain = impulse[-1].close - impulse[0].open
        if impulse_gain <= 0:
            return self._rejected("missing initial impulse", inputs)
        if not all(c.close <= c.open for c in pullback):
            return self._rejected("pullback bars not controlled", inputs)
        pullback_low = min(c.low for c in pullback)
        pullback_retrace = (impulse[-1].high - pullback_low) / max(impulse[-1].high - impulse[0].low, 1e-9)
        if pullback_retrace > 0.45:
            return self._rejected("pullback too deep", inputs)
        pullback_high = max(c.high for c in pullback)
        if trigger.close <= pullback_high:
            return self._rejected("no reclaim trigger", inputs)
        detected = self._detected(
            inputs,
            direction=Direction.LONG,
            confidence=0.74,
            rationale=(
                "Initial impulse followed by first controlled pullback and reclaim trigger.\n"
                f"Impulse_gain={impulse_gain:.2f}, retrace={pullback_retrace:.2%}."
            ),
            entry_zone="Break above pullback high",
            stop_suggestion="Below pullback low",
            target_suggestion="Retest impulse high then measured extension",
            setup_quality_tags=["first_pullback", "continuation_structure"],
        )
        return replace(
            detected,
            setup_family_id="FIRST_PULLBACK",
            trigger_type="PULLBACK_HIGH_BREAK",
            trigger_level=pullback_high,
            stop_level=pullback_low,
            invalidation_level=pullback_low,
            setup_metadata={
                **dict(detected.setup_metadata or {}),
                **completion_metadata,
                "pullback_high": pullback_high,
                "pullback_low": pullback_low,
                "structure_timeframe": inputs.primary_timeframe,
            },
        )


class MomentumReclaimPattern(PatternBase):
    pattern_id = "P_MOMENTUM_RECLAIM"
    name = "Momentum Reclaim"
    family = PatternFamily.PULLBACK
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        candles = inputs.candles
        if len(candles) < 4:
            return self._rejected("insufficient candles", inputs)
        rejection = abcd_candle_rejection(candles[-4:], observed_at_utc=inputs.observed_at_utc,
            require_clock=bool(inputs.timeframe_provenance))
        if rejection:
            return self._rejected("MOMENTUM_RECLAIM_" + rejection, inputs)
        if inputs.observed_at_utc is not None:
            try:
                timeframe = resolve_intraday_timeframe_request(timeframe=inputs.timeframe, requested_bars=4)
            except ValueError:
                return self._rejected("INVALID_STRUCTURE_TIMEFRAME", inputs)
            if not has_contiguous_candle_history(candles[-4:], timeframe.bar_seconds):
                return self._rejected("MOMENTUM_RECLAIM_GAPPED_STRUCTURE", inputs)
        last = candles[-1]
        ema9 = inputs.indicators.ema9
        vwap = inputs.indicators.vwap
        if ema9 is None and vwap is None:
            return self._rejected("missing reclaim reference (ema9/vwap)", inputs)
        refs = [v for v in [ema9, vwap] if v is not None]
        if any(not isinstance(v, Real) or isinstance(v, bool) or not isfinite(v) or v <= 0 for v in refs):
            return self._rejected("invalid reclaim reference", inputs)
        reclaim_level = max(refs)
        prior_lost = any(c.close < reclaim_level for c in candles[-4:-1])
        if not prior_lost:
            return self._rejected("no prior shakeout under reclaim level", inputs)
        if last.close <= reclaim_level:
            return self._rejected("reclaim not confirmed", inputs)
        # The detector's own shakeout window is the structural risk reference;
        # PMH/PML and another family's pullback cannot supply this geometry.
        shakeout_low = min(c.low for c in candles[-4:-1])
        if not 0 < shakeout_low < reclaim_level:
            return self._rejected("invalid shakeout structure", inputs)
        detected = self._detected(
            inputs,
            direction=Direction.LONG,
            confidence=0.71,
            trigger_level=reclaim_level,
            stop_level=shakeout_low,
            rationale=(
                "Price lost momentum reference and reclaimed it with close confirmation.\n"
                f"Reclaim level={reclaim_level:.2f}, close={last.close:.2f}."
            ),
            entry_zone="Close/retest above VWAP-EMA reclaim level",
            stop_suggestion="Below the measured shakeout low",
            target_suggestion="Prior swing high",
            setup_quality_tags=["reclaim", "shakeout_absorbed"],
        )
        return replace(
            detected,
            setup_family_id="MOMENTUM_RECLAIM",
            trigger_type="XL_MOMENTUM_RECLAIM",
            trigger_level=reclaim_level,
            stop_level=shakeout_low,
            invalidation_level=shakeout_low,
            setup_metadata={
                "canonical_setup_id": "MOMENTUM_RECLAIM",
                "normalized_setup_family": "VWAP_RECLAIM_CONTINUATION",
                "reclaim_level": reclaim_level,
                "shakeout_low": shakeout_low,
                "reclaim_references": {"ema9": ema9, "vwap": vwap},
                "structure_timeframe": inputs.primary_timeframe,
            },
        )


def _opening_fakeout_range(inputs: PatternInputs, post_range_count: int) -> tuple[list[Candle], str | None]:
    candles = inputs.candles
    clock = inputs.observed_at_utc
    if clock is None and not inputs.timeframe_provenance and not inputs.timeframe_candles:
        return candles[:5], None  # Legacy component inputs without market-clock authority.
    if inputs.timeframe != "1m":
        return [], "unsupported_opening_range_timeframe"
    rejection = abcd_candle_rejection(candles, observed_at_utc=clock, require_clock=True)
    if rejection:
        return [], rejection
    opening = resolve_opening_range_candles(inputs)
    if not opening:
        return [], "missing_completed_opening_range"
    post_range = candles[-post_range_count:]
    minute = timedelta(minutes=1)
    if (post_range[0].timestamp < opening[-1].timestamp + minute
            or any(later.timestamp - earlier.timestamp != minute
                   for earlier, later in zip(post_range, post_range[1:]))):
        return [], "missing_post_opening_range_candles"
    if _timeframe_provenance(post_range, "1m", PatternInputPolicy.from_policy_v2(),
            symbol=inputs.symbol, now_utc=clock) != "PRESENT":
        return [], "stale_post_opening_range_candles"
    return opening, None


class FailedOrbFakeoutPattern(PatternBase):
    pattern_id = "P_FAILED_ORB_FAKEOUT"
    name = "Failed ORB Fakeout"
    family = PatternFamily.REVERSAL
    direction_bias = Direction.SHORT

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        candles = inputs.candles
        if inputs.session_context != SessionContext.REGULAR:
            return self._rejected("not regular session", inputs)
        if len(candles) < 7:
            return self._rejected("insufficient candles", inputs)
        opening, rejection = _opening_fakeout_range(inputs, 2)
        if rejection:
            return self._rejected(rejection, inputs)
        range_high = max(c.high for c in opening)
        range_low = min(c.low for c in opening)
        probe = candles[-2]
        last = candles[-1]
        if probe.high <= range_high:
            return self._rejected("no fakeout probe above opening range", inputs)
        if last.close >= range_high:
            return self._rejected("orb breakout still holding", inputs)
        confidence = 0.69 if last.close > range_low else 0.64
        return self._detected(
            inputs,
            direction=Direction.SHORT,
            confidence=confidence,
            rationale=(
                "Opening-range breakout attempt failed and price reclaimed back inside range.\n"
                f"Range high={range_high:.2f}, probe_high={probe.high:.2f}, close={last.close:.2f}."
            ),
            entry_zone="Failure back under OR high",
            stop_suggestion="Above fakeout wick high",
            target_suggestion="Opening range midpoint/low",
            setup_quality_tags=["orb_failure", "trap_move"],
            risk_flags=["FAKEOUT_VOLATILITY"],
        )


class GapFillReversalPattern(PatternBase):
    """Existing catalog RISK context: never an entry or dispatched exit."""
    pattern_id = "P_GAP_FILL_REVERSAL"
    name = "Gap Fill Reversal"
    family = PatternFamily.REVERSAL
    direction_bias = Direction.NEUTRAL

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        def reject(reason):
            return replace(self._rejected(reason, inputs, direction=Direction.NEUTRAL),
                setup_family_id="GAP_FILL", non_entry_signal=True,
                signal_class="CONTEXT", trigger_mode="CONTEXT_ONLY")
        clock = inputs.observed_at_utc
        if not isinstance(clock, datetime) or clock.tzinfo is None:
            return reject("gap_fill_missing_original_clock")
        prior_close = _safe_float(inputs.levels.prior_close)
        if (isinstance(inputs.levels.prior_close,bool) or prior_close is None
                or not isfinite(prior_close) or prior_close<=0):
            return reject("gap_fill_missing_prior_close")
        candles = list(inputs.candles or [])
        rejection = abcd_candle_rejection(candles, observed_at_utc=clock, require_clock=True)
        if rejection:
            return reject(rejection)
        seconds = {"1m":60,"5m":300}.get(inputs.primary_timeframe)
        if seconds is None:
            return reject("gap_fill_unsupported_source_timeframe")
        local = to_ny_time(clock)
        if inputs.session_context==SessionContext.PRE:
            if not (4<=local.hour and (local.hour<9 or local.hour==9 and local.minute<30)):
                return reject("gap_fill_session_clock_mismatch")
            opening = local.replace(hour=4,minute=0,second=0,microsecond=0).astimezone(timezone.utc)
        elif inputs.session_context==SessionContext.REGULAR:
            if not ((local.hour>9 or local.hour==9 and local.minute>=30) and local.hour<16):
                return reject("gap_fill_session_clock_mismatch")
            opening = local.replace(hour=9,minute=30,second=0,microsecond=0).astimezone(timezone.utc)
        else:
            return reject("gap_fill_unsupported_session")
        step = timedelta(seconds=seconds)
        completed = [c for c in candles if c.timestamp>=opening and c.timestamp+step<=clock]
        visible = next((c for c in completed if c.timestamp==opening),None)
        open_price = visible.open if visible is not None else None
        open_source = "visible_completed_session_open"
        if inputs.session_context==SessionContext.REGULAR:
            fact_price, fact_time = inputs.levels.rth_open_price, inputs.levels.rth_open_timestamp
            if fact_price is not None or fact_time is not None:
                parsed = _safe_float(fact_price)
                if (isinstance(fact_price,bool) or parsed is None or not isfinite(parsed) or parsed<=0
                        or not isinstance(fact_time,datetime) or fact_time.tzinfo is None
                        or fact_time!=opening or fact_time+timedelta(minutes=1)>clock):
                    return reject("gap_fill_invalid_open_reference")
                if visible is not None and float(visible.open)!=parsed:
                    return reject("gap_fill_conflicting_open_reference")
                open_price, open_source = parsed, "completed_rth_reference"
        if open_price is None:
            return reject("gap_fill_missing_session_open")
        if open_price==prior_close:
            return reject("gap_fill_no_opening_gap")
        if len(completed)<5:
            return reject("gap_fill_incomplete_reversal_window")
        recent = completed[-5:]
        if any(b.timestamp-a.timestamp!=step for a,b in zip(recent,recent[1:])):
            return reject("gap_fill_gapped_reversal_window")
        if _timeframe_provenance(recent, inputs.primary_timeframe,
                PatternInputPolicy.from_policy_v2(), symbol=inputs.symbol, now_utc=clock)!="PRESENT":
            return reject("gap_fill_stale_reversal_window")
        # A test must start after the opening candle and finish before confirmation.
        opening_complete_at = opening + step
        tests = [c for c in recent[:-1]
                 if c.timestamp >= opening_complete_at and c.low <= prior_close <= c.high]
        if not tests:
            return reject("gap_fill_level_not_tested_before_confirmation")
        last, prev = recent[-1], recent[-2]
        up_gap = open_price>prior_close
        confirmed = (last.close>last.open and last.close>prev.high and last.close>prior_close) if up_gap else (
            last.close<last.open and last.close<prev.low and last.close<prior_close)
        if not confirmed:
            return reject("gap_fill_no_completed_reversal_confirmation")
        test = tests[-1]
        return PatternResult(
            setup_id=self.pattern_id, pattern_name=self.name, pattern_family=self.family,
            detected=True, direction=Direction.LONG if up_gap else Direction.SHORT,
            confidence=0.67, setup_quality_tags=["gap_fill", "reversal_context", "non_entry"],
            setup_family_id="GAP_FILL", non_entry_signal=True, signal_class="CONTEXT",
            trigger_mode="CONTEXT_ONLY", rationale_text="Completed prior-close reversal after a measured opening gap; context only.",
            data_quality_flags=list(inputs.data_quality_flags),
            setup_metadata={"gap_direction":"UP" if up_gap else "DOWN",
                "session_open_price":float(open_price),"session_open_timestamp":opening,
                "session_open_source":open_source,"prior_close":prior_close,
                "opening_gap_pct":100*(open_price/prior_close-1),
                "fill_test_timestamp":test.timestamp,"fill_test_low":test.low,"fill_test_high":test.high,
                "confirmation_timestamp":last.timestamp,"confirmation_close":last.close,
                "observed_at_utc":clock,"primary_timeframe":inputs.primary_timeframe},
        )


class ABCDPattern(PatternBase):
    pattern_id = "P_ABCD"
    name = "ABCD Continuation"
    family = PatternFamily.PULLBACK
    direction_bias = Direction.LONG
    SWING_WINDOW = 1
    MIN_RETRACE = 0.30
    MAX_RETRACE = 0.70
    MAX_LOOKBACK_BARS = 60
    TRIGGER_ID = "XL_ABCD_CONTINUATION"
    MIN_AB_MOVE_PCT = 0.01
    MIN_AVG_PULLBACK_VOLUME = 100.0

    @staticmethod
    def _reject(symbol: str, reason: str, **fields: float | int | str) -> None:
        extras = " ".join(f"{k}={v}" for k, v in fields.items())
        suffix = f" {extras}" if extras else ""
        print(f"[SETUP][ABCD][REJECT_REASON] symbol={symbol} reason={reason}{suffix}")

    @staticmethod
    def _swing_high(candles, idx: int, window: int) -> bool:
        if idx - window < 0 or idx + window >= len(candles):
            return False
        current_high = float(candles[idx].high)
        for j in range(idx - window, idx + window + 1):
            if j == idx:
                continue
            if current_high <= float(candles[j].high):
                return False
        return True

    @staticmethod
    def _swing_low(candles, idx: int, window: int) -> bool:
        if idx - window < 0 or idx + window >= len(candles):
            return False
        current_low = float(candles[idx].low)
        for j in range(idx - window, idx + window + 1):
            if j == idx:
                continue
            if current_low >= float(candles[j].low):
                return False
        return True

    @classmethod
    def _find_latest_swing_triplet(cls, candles):
        highs = [idx for idx in range(len(candles)) if cls._swing_high(candles, idx, cls.SWING_WINDOW)]
        lows = [idx for idx in range(len(candles)) if cls._swing_low(candles, idx, cls.SWING_WINDOW)]
        for c_idx in reversed(lows):
            b_candidates = [idx for idx in highs if idx < c_idx]
            if not b_candidates:
                continue
            b_idx = b_candidates[-1]
            a_candidates = [idx for idx in lows if idx < b_idx]
            if not a_candidates:
                continue
            a_idx = a_candidates[-1]
            return a_idx, b_idx, c_idx
        return None

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        symbol = str(inputs.symbol or "UNKNOWN").upper()
        candles = inputs.candles[-self.MAX_LOOKBACK_BARS :] if len(inputs.candles) > self.MAX_LOOKBACK_BARS else inputs.candles
        print(f"[SETUP][ABCD][START] symbol={symbol} candles={len(candles)}")
        if len(candles) < 7:
            self._reject(symbol, "INSUFFICIENT_CANDLE_HISTORY")
            return self._rejected("INSUFFICIENT_CANDLE_HISTORY", inputs)

        rejection = abcd_candle_rejection(
            candles, observed_at_utc=inputs.observed_at_utc,
            require_clock=bool(inputs.timeframe_candles),
        )
        if rejection:
            self._reject(symbol, rejection)
            return self._rejected(rejection, inputs)

        completed_count = len(candles)
        if inputs.observed_at_utc is not None:
            seconds = {"10s": 10, "1m": 60, "5m": 300}.get(inputs.primary_timeframe)
            if seconds is None:
                return self._rejected("STRUCTURE_TIMEFRAME_UNAVAILABLE", inputs)
            step = timedelta(seconds=seconds)
            # Source timestamps are bar starts. A swing's right-hand witness
            # must complete before it can establish structural authority.
            completed_count = next((index for index, candle in enumerate(candles)
                                    if candle.timestamp + step > inputs.observed_at_utc),
                                   len(candles))
        swing_triplet = self._find_latest_swing_triplet(candles[:completed_count])
        if swing_triplet is None:
            reason = "NO_COMPLETED_SWING_SEQUENCE" if completed_count < len(candles) else "NO_SWING_SEQUENCE"
            self._reject(symbol, reason)
            return self._rejected(reason, inputs)
        a_idx, b_idx, c_idx = swing_triplet
        if not (a_idx < b_idx < c_idx):
            self._reject(symbol, "INVALID_ORDERING", a_idx=a_idx, b_idx=b_idx, c_idx=c_idx)
            return self._rejected("INVALID_ORDERING", inputs)
        if inputs.observed_at_utc is not None:
            # Only the selected geometry and its swing witnesses establish A/B/C.
            structure = candles[a_idx - self.SWING_WINDOW : c_idx + self.SWING_WINDOW + 1]
            if not has_contiguous_candle_history(structure, seconds):
                self._reject(symbol, "GAPPED_SWING_STRUCTURE")
                return self._rejected("GAPPED_SWING_STRUCTURE", inputs)

        sequence = candles[a_idx : c_idx + 1]
        invalid_candle_found = any(
            float(getattr(c, "high", 0.0)) < float(getattr(c, "low", 0.0))
            or float(getattr(c, "low", 0.0)) <= 0.0
            or float(getattr(c, "high", 0.0)) <= 0.0
            for c in sequence
        )
        if invalid_candle_found:
            self._reject(symbol, "INVALID_CANDLE_DATA")
            return self._rejected("INVALID_CANDLE_DATA", inputs)

        a_price = float(candles[a_idx].low)
        b_price = float(candles[b_idx].high)
        c_price = float(candles[c_idx].low)
        ab_length = b_price - a_price
        if ab_length <= 0 or b_price <= a_price:
            self._reject(symbol, "NO_VALID_IMPULSE", a=a_price, b=b_price, c=c_price)
            return self._rejected("NO_VALID_IMPULSE", inputs)
        if (ab_length / max(a_price, 1e-9)) < self.MIN_AB_MOVE_PCT:
            self._reject(
                symbol,
                "AB_LENGTH_TOO_SMALL",
                a=f"{a_price:.4f}",
                b=f"{b_price:.4f}",
                ab_pct=f"{(ab_length / max(a_price, 1e-9)):.4f}",
            )
            return self._rejected("AB_LENGTH_TOO_SMALL", inputs)
        if c_price <= a_price:
            self._reject(symbol, "STRUCTURE_BROKEN_BELOW_A", a=f"{a_price:.4f}", c=f"{c_price:.4f}")
            return self._rejected("STRUCTURE_BROKEN_BELOW_A", inputs)

        retrace = (b_price - c_price) / ab_length
        if retrace < self.MIN_RETRACE:
            self._reject(symbol, "RETRACEMENT_TOO_SHALLOW", retracement=f"{retrace:.4f}")
            return self._rejected("RETRACEMENT_TOO_SHALLOW", inputs)
        if retrace > self.MAX_RETRACE:
            self._reject(symbol, "RETRACEMENT_TOO_DEEP", retracement=f"{retrace:.4f}")
            return self._rejected("RETRACEMENT_TOO_DEEP", inputs)

        pullback_window = candles[b_idx : c_idx + 1]
        pullback_volumes = [float(getattr(c, "volume", 0.0) or 0.0) for c in pullback_window]
        avg_pullback_volume = sum(pullback_volumes) / max(len(pullback_volumes), 1)
        if avg_pullback_volume < self.MIN_AVG_PULLBACK_VOLUME:
            self._reject(
                symbol,
                "LOW_VOLUME_ENVIRONMENT",
                avg_volume=f"{avg_pullback_volume:.2f}",
                min_volume=f"{self.MIN_AVG_PULLBACK_VOLUME:.2f}",
            )
            return self._rejected("LOW_VOLUME_ENVIRONMENT", inputs)
        trigger_level = max((float(c.high) for c in pullback_window), default=None)
        if trigger_level is None:
            self._reject(symbol, "NO_TRIGGER_LEVEL")
            return self._rejected("NO_TRIGGER_LEVEL", inputs)
        d_projection = c_price + ab_length
        if not all(isfinite(v) for v in (a_price, b_price, c_price, ab_length, retrace, trigger_level, d_projection)):
            return self._rejected("INVALID_CANDLE_DATA", inputs)

        quality_tags = ["valid_retracement", "measured_move_ready"]
        if retrace <= 0.45:
            quality_tags.append("shallow_pullback")
        else:
            quality_tags.append("deep_pullback")
        if ab_length / max(a_price, 1e-9) >= 0.03:
            quality_tags.append("clean_impulse")

        print(
            "[SETUP][ABCD][DETECTED] "
            f"symbol={symbol} A={a_price:.4f} B={b_price:.4f} C={c_price:.4f} "
            f"retracement={retrace:.4f} trigger={trigger_level:.4f} target={d_projection:.4f}"
        )
        return PatternResult(
            setup_id=self.pattern_id or self.name,
            setup_family_id="ABCD",
            pattern_name=self.name,
            pattern_family=self.family,
            detected=True,
            direction=Direction.LONG,
            confidence=0.72,
            setup_quality_tags=quality_tags,
            tags=quality_tags,
            entry_zone="Break above pullback high",
            stop_suggestion="Below C swing low",
            target_suggestion="AB measured move projection from C",
            rationale_text=(
                "ABCD continuation structure detected with valid retracement and measured-move projection.\n"
                f"A={a_price:.4f}, B={b_price:.4f}, C={c_price:.4f}, retracement={retrace:.2%}, "
                f"trigger={trigger_level:.4f}, D={d_projection:.4f}."
            ),
            risk_flags=[],
            data_quality_flags=inputs.data_quality_flags,
            session_valid=inputs.session_context.value in {"PRE", "REGULAR", "AFTER"},
            trigger_type=self.TRIGGER_ID,
            trigger_level=trigger_level,
            stop_level=c_price,
            invalidation_level=c_price,
            anchor_a_price=a_price,
            anchor_b_price=b_price,
            anchor_c_price=c_price,
            anchor_a_index=a_idx,
            anchor_b_index=b_idx,
            anchor_c_index=c_idx,
            ab_length=ab_length,
            retracement_pct=retrace,
            d_projection=d_projection,
            risk_reference_level=c_price,
            setup_metadata={
                "swing_window": self.SWING_WINDOW,
                "max_lookback_bars": self.MAX_LOOKBACK_BARS,
                "lookback_start_index": max(0, len(inputs.candles) - self.MAX_LOOKBACK_BARS),
                "structure_completed_candle_count": completed_count,
                "structure_timeframe": inputs.primary_timeframe,
                "timeframe_provenance": dict(inputs.timeframe_provenance),
                "observed_at_utc": inputs.observed_at_utc.isoformat() if inputs.observed_at_utc else None,
                "source_candle_timestamps": [c.timestamp.isoformat() if c.timestamp else None for c in candles],
            },
        )


class CupHandlePattern(PatternBase):
    pattern_id = "P_CUP_HANDLE"
    name = "Cup and Handle"
    family = PatternFamily.RANGE
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        return detect_cup_handle(inputs)


class HaltResumePattern(PatternBase):
    pattern_id = "P_HALT_RESUME"
    name = "Halt Resume"
    family = PatternFamily.VOL_EVENT
    direction_bias = Direction.NEUTRAL

    @staticmethod
    def _offline_halt_episode(ticks, *, con_id, request_id, what_to_show,
                              done, received_count, observed_at):
        """Measure one normalized, unfiltered historicalTicksLast fixture only.

        IBKR Historical Time & Sales, Halted and Unhalted Ticks. The capture
        envelope supplies request identity, original zero-based ordinal and
        pre-filter count. These consistency checks cannot authenticate a feed.
        Returns UTC marker and first trade times, never trading authority.
        """
        from decimal import Decimal

        if (type(con_id) is not int or con_id <= 0 or type(request_id) is not int
                or request_id < 0 or what_to_show != "TRADES" or done is not True
                or type(ticks) is not tuple or type(received_count) is not int
                or len(ticks) != received_count or not isinstance(observed_at, datetime)
                or observed_at.utcoffset() is None):
            raise ValueError("incomplete historical TRADES request")
        observed = observed_at.astimezone(timezone.utc)
        day = to_ny_time(observed).date()
        previous = halted = resumed = first_trade = None
        for ordinal, tick in enumerate(ticks):
            if type(tick) is not dict or any(
                type(tick.get(key)) is not int or tick[key] != expected
                for key, expected in (("con_id", con_id), ("request_id", request_id),
                                      ("ordinal", ordinal))
            ):
                raise ValueError("foreign or missing tick")
            stamp = tick.get("time")
            if type(stamp) is not int or stamp <= 0 or stamp > observed.timestamp():
                raise ValueError("invalid historical tick timestamp")
            at = datetime.fromtimestamp(stamp, timezone.utc)
            if to_ny_time(at).date() != day or (previous is not None and at < previous):
                raise ValueError("out of order or wrong trading date")
            previous = at
            past = tick.get("pastLimit")
            price, size = tick.get("price"), tick.get("size")
            if (type(past) is not bool or tick.get("unreported") is not False
                    or tick.get("specialConditions") != ""
                    or any(type(v) is not Decimal or not v.is_finite() or v < 0
                           for v in (price, size))):
                raise ValueError("ambiguous historical tick")
            if price == size == 0:
                if halted is None and past:
                    halted = at
                elif halted is not None and resumed is None and not past and at > halted:
                    resumed = at
                else:
                    raise ValueError("ambiguous marker or repeated halt")
            elif past or not price or not size:
                raise ValueError("unclean trade")
            elif any(v.adjusted() > 15 or v.as_tuple().exponent < -12 for v in (price, size)):
                # Excluded partial-minute prints and the completion witness
                # must satisfy the same precision limits as bucketed trades.
                raise ValueError("unsupported trade precision")
            elif Decimal(str(float(price))) != price:
                # HistoricalTicksLast decodes prices as floats. Even a witness
                # outside a candle must be representable by that callback.
                raise ValueError("lossy historical trade price")
            elif halted is not None:
                if resumed is None:
                    raise ValueError("trade interrupts halt marker pair")
                if first_trade is None:
                    # IBKR time has second precision. Original ordinal breaks ties.
                    first_trade = at
        if first_trade is None:
            raise ValueError("missing halt, resume or subsequent trade")
        return halted, resumed, first_trade

    @classmethod
    def _offline_resume_candles(cls, ticks, *, minutes=1, **request) -> tuple[Candle, ...]:
        """First one or two full clock minutes after resumption, in 10s bars.

        Synthetic completed requests only. A print at or past the right edge
        witnesses elapsed tape time. Neither callback completion nor wall time
        establishes coverage. No forward filling across empty intervals.
        """
        from decimal import Context, Decimal, localcontext

        _, resumed, _ = cls._offline_halt_episode(ticks, **request)
        start = int(resumed.timestamp())
        start += (-start) % 60
        if type(minutes) is not int or minutes not in (1, 2):
            raise ValueError("unsupported replay horizon")
        buckets = [[] for _ in range(6 * minutes)]
        if ticks[-1]["time"] < start + 60 * minutes:
            raise ValueError("unwitnessed minute end")
        for tick in ticks:
            offset = tick["time"] - start
            # At a minute-aligned resume the marker shares the first bucket.
            if 0 <= offset < 60 * minutes and tick["size"]:
                buckets[offset // 10].append(tick)

        candles = []
        with localcontext(Context(prec=50)):
            for index, bucket in enumerate(buckets):
                if not bucket:
                    raise ValueError("missing post-resume trades")
                prices = [row["price"] for row in bucket]
                sizes = [row["size"] for row in bucket]
                values = (prices[0], max(prices), min(prices), prices[-1],
                          sum(sizes, Decimal(0)))
                # Shared Candle uses floats. Reject lossy conversion of evidence.
                numbers = tuple(map(float, values))
                if any(Decimal(str(f)) != v for f, v in zip(numbers, values)):
                    raise ValueError("lossy candle measurement")
                at = datetime.fromtimestamp(start + index * 10, timezone.utc)
                candles.append(Candle(*numbers, timestamp=at))
        return tuple(candles)

    @classmethod
    def _offline_resume_liquidity(cls, ticks, *, quotes, quote_request, minutes=1, **request):
        """Join synthetic paired BID_ASK updates to completed trade bars.

        Each result is (bar, update count, widest spread, minimum bid size,
        minimum ask size). Extrema are independent, not a simultaneous book.
        No inference of continuous coverage, entry permission or fill quality.
        """
        from decimal import Context, Decimal, localcontext

        bars = cls._offline_resume_candles(ticks, minutes=minutes, **request)
        _, resumed, _ = cls._offline_halt_episode(ticks, **request)
        if type(quote_request) is not dict or type(quotes) is not tuple:
            raise ValueError("invalid BID_ASK capture")
        # IBKR HistoricalTicksRequest.ignoreSize suppresses size-only updates.
        # The normalized fixture must explicitly retain them. One shared cutoff
        # and a closed schema prevent contradictory aliases or observation times.
        if (quote_request.keys() != {"con_id", "request_id", "what_to_show",
                                     "received_count", "done", "ignore_size"}
                or quote_request["ignore_size"] is not False):
            raise ValueError("require unfiltered BID_ASK size updates")
        qid = quote_request.get("request_id")
        if (type(qid) is not int or qid < 0 or qid == request["request_id"]
                or quote_request.get("what_to_show") != "BID_ASK"
                or quote_request.get("done") is not True
                or type(quote_request.get("con_id")) is not int
                or quote_request["con_id"] != request["con_id"]
                or type(quote_request.get("received_count")) is not int
                or quote_request["received_count"] != len(quotes)):
            raise ValueError("incomplete or foreign BID_ASK request")
        # Both tapes share the replay observation cutoff.
        cutoff = request["observed_at"].timestamp()
        resume = int(resumed.timestamp())
        start = int(bars[0].timestamp.timestamp())
        end = start + 10 * len(bars)
        buckets = [[] for _ in bars]
        previous = 0
        with localcontext(Context(prec=50)):
            for ordinal, row in enumerate(quotes):
                if type(row) is not dict or any(
                    type(row.get(key)) is not int or row[key] != expected
                    for key, expected in (("con_id", request["con_id"]),
                                          ("request_id", qid), ("ordinal", ordinal))
                ):
                    raise ValueError("unmatched BID_ASK update")
                stamp = row.get("time")
                if type(stamp) is not int or not max(previous, resume) <= stamp <= cutoff:
                    raise ValueError("invalid BID_ASK time")
                previous = stamp
                bid, ask, bid_size, ask_size = (
                    row.get(key) for key in ("bid", "ask", "bid_size", "ask_size"))
                if (any(type(v) is not Decimal or not v.is_finite() or v <= 0
                        or v.adjusted() > 15 or v.as_tuple().exponent < -12
                        for v in (bid, ask, bid_size, ask_size))
                        or ask <= bid or row.get("bidPastLow") is not False
                        or row.get("askPastHigh") is not False):
                    raise ValueError("ambiguous BID_ASK update")
                # A spread must survive the SDK's float price representation.
                # Sizes stay Decimal, including size-only updates.
                if any(Decimal(str(float(v))) != v for v in (bid, ask)):
                    raise ValueError("lossy BID_ASK price")
                # Validate but exclude the partial reopening minute. Historical
                # BID_ASK captures can begin at the second-precision resumption
                # marker before the first complete clock minute starts.
                if start <= stamp < end:
                    buckets[(stamp - start) // 10].append((ask - bid, bid_size, ask_size))
        if previous < end or not all(buckets):
            raise ValueError("incomplete post-resume quote window")
        return tuple((bar, len(rows), max(r[0] for r in rows),
                      min(r[1] for r in rows), min(r[2] for r in rows))
                     for bar, rows in zip(bars, buckets))

    @classmethod
    def _offline_resume_structure(cls, ticks, *, quotes, quote_request, **request):
        """Compare two complete minutes without choosing a stability threshold.

        Retain each minute's ten-second evidence, including brief liquidity
        deterioration. A later high and a close above the prior range are
        distinct observations. Neither establishes entry permission.
        """
        from decimal import Context, Decimal, localcontext

        rows = cls._offline_resume_liquidity(
            ticks, quotes=quotes, quote_request=quote_request, minutes=2, **request)
        windows = []
        for group in (rows[:6], rows[6:]):
            bars = [row[0] for row in group]
            with localcontext(Context(prec=50)):
                volume = sum(Decimal(str(bar.volume)) for bar in bars)
            if Decimal(str(float(volume))) != volume:
                raise ValueError("lossy minute volume")
            minute = Candle(bars[0].open, max(b.high for b in bars),
                            min(b.low for b in bars), bars[-1].close,
                            float(volume), timestamp=bars[0].timestamp)
            windows.append((minute, group))
        return tuple(windows)

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        return replace(
            self._rejected(
                "disabled_no_halt_tape_in_pattern_inputs",
                inputs,
                direction=Direction.NEUTRAL,
            ),
            setup_metadata={
                "halt_resume_evidence": inputs.halt_resume_diagnostics.trace_summary(),
            },
        )


class ParabolicExhaustionPattern(PatternBase):
    pattern_id = "P_PARABOLIC_EXHAUSTION"
    name = "Parabolic Exhaustion"
    family = PatternFamily.EXHAUSTION
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        return detect_parabolic_exhaustion(inputs)


class KeyLevelBreakPattern(PatternBase):
    pattern_id = "P_KEY_LEVEL_BREAK"
    name = "Key Level Break"
    family = PatternFamily.BREAKOUT
    direction_bias = Direction.LONG

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        if inputs.session_context not in {SessionContext.PRE, SessionContext.REGULAR}:
            return self._rejected("invalid_session", inputs)
        candles = list(inputs.candles or [])
        if len(candles) < 2:
            return self._rejected("missing_candles", inputs)

        rejection = abcd_candle_rejection(candles, observed_at_utc=inputs.observed_at_utc,
            require_clock=bool(inputs.timeframe_candles))
        if rejection:
            return self._rejected("KEY_LEVEL_BREAK_" + rejection, inputs)
        clock = inputs.observed_at_utc
        if clock is not None:
            if isinstance(clock, str):
                clock = datetime.fromisoformat(clock)
            status = _timeframe_provenance(candles, inputs.timeframe,
                PatternInputPolicy.from_policy_v2(), symbol=inputs.symbol, now_utc=clock)
            if status != "PRESENT":
                return self._rejected("KEY_LEVEL_BREAK_STALE_SOURCE", inputs)

        spread = _safe_float(inputs.liquidity_context.spread)
        if spread is None:
            return self._rejected("missing_price_fields", inputs)
        last = candles[-1]
        prev = candles[-2]
        if any(_safe_float(getattr(last, field, None)) is None for field in ("open", "high", "low", "close")):
            return self._rejected("missing_price_fields", inputs)
        last_open = float(last.open)
        last_high = float(last.high)
        last_low = float(last.low)
        last_close = float(last.close)
        prev_close = float(prev.close)

        candidates = level_candidates_for_inputs(inputs)
        if not candidates:
            return self._rejected("no_relevant_key_level", inputs)
        selected = nearest_relevant_key_level(inputs=inputs, reference_price=prev_close, direction="LONG")
        if selected is None:
            return self._rejected("no_relevant_key_level", inputs)

        level_price = selected.level_price
        if last_close <= level_price and last_high > level_price:
            return self._rejected("wick_through_only", inputs)
        broke_level = last_high >= level_price and last_open <= level_price and last_close > level_price
        if not broke_level:
            return self._rejected("no_relevant_key_level", inputs)

        body_size = max(abs(last_close - last_open), 1e-9)
        upper_wick = max(last_high - max(last_open, last_close), 0.0)
        if upper_wick > body_size * 1.8:
            return self._rejected("failed_acceptance", inputs)
        if prev_close > level_price and last_close < prev_close:
            return self._rejected("key_level_break_exhaustion", inputs)

        rvol = _safe_float(inputs.liquidity_context.rvol)
        avg_vol = _avg_volume(candles, lookback=8)
        volume_confirmed = bool(last.volume >= avg_vol and (rvol is None or rvol >= 1.2))
        if not volume_confirmed:
            return self._rejected("insufficient_volume_confirmation", inputs)

        spread_pct = spread if spread < 1 else spread / max(last_close, 1e-9)
        if spread_pct > 0.08:
            return self._rejected("excessive_spread", inputs)
        float_millions = _safe_float(inputs.liquidity_context.float_millions)
        if float_millions is not None and float_millions < 2.0:
            return self._rejected("low_liquidity", inputs)

        confidence = 0.66 + (0.07 if (rvol or 0.0) >= 2.0 else 0.0) + (0.05 if selected.level_type in {"PREMARKET_HIGH", "HOD", "PRIOR_DAY_HIGH", "MULTI_DAY_HIGH"} else 0.0)
        detected = self._detected(
            inputs,
            direction=Direction.LONG,
            confidence=min(confidence, 0.89),
            rationale=(
                "Decisive break and hold through key level with acceptance/participation confirmation.\n"
                f"level_type={selected.level_type}, level={level_price:.2f}, close={last_close:.2f}, rvol={rvol}, spread={spread:.4f}."
            ),
            entry_zone=f"Continuation above {selected.level_type} {level_price:.2f}",
            stop_suggestion=f"Back below {level_price:.2f}",
            target_suggestion="Expansion to next overhead key level",
            setup_quality_tags=["key_level_break", selected.level_type.lower(), "volume_confirmed"],
        )
        stop_level = min(last_low, level_price - 0.01)
        invalidation_level = level_price
        print(
            "[PATTERN_TRACE][INPUT] "
            f"symbol={inputs.symbol} pattern_id={self.pattern_id} selected_level={level_price:.4f} level_type={selected.level_type}"
        )
        return replace(
            detected,
            setup_family_id="KEY_LEVEL_BREAK",
            trigger_type="XL_KEY_LEVEL_BREAK",
            trigger_level=level_price,
            stop_level=stop_level,
            invalidation_level=invalidation_level,
            setup_metadata={
                **dict(detected.setup_metadata or {}),
                "level_type": selected.level_type,
                "selected_level_source": selected.source,
            },
        )


class OpeningFakeoutPattern(PatternBase):
    pattern_id = "P_OPENING_FAKEOUT"
    name = "Opening Fakeout"
    family = PatternFamily.REVERSAL
    direction_bias = Direction.SHORT

    def evaluate(self, inputs: PatternInputs) -> PatternResult:
        candles = inputs.candles
        if inputs.session_context != SessionContext.REGULAR:
            return self._rejected("not regular session", inputs)
        if len(candles) < 6:
            return self._rejected("insufficient candles", inputs)
        opening, rejection = _opening_fakeout_range(inputs, 1)
        if rejection:
            return self._rejected(rejection, inputs)
        range_high = max(c.high for c in opening)
        range_low = min(c.low for c in opening)
        last = candles[-1]
        if last.high <= range_high or last.close >= range_high:
            return self._rejected("no rejection above opening high", inputs)
        if (last.high - last.close) < (last.close - last.low):
            return self._rejected("rejection wick not dominant", inputs)
        return self._detected(
            inputs,
            direction=Direction.SHORT,
            confidence=0.66,
            rationale=(
                "Early-session break attempt rejected with dominant upper wick back into opening range.\n"
                f"OR high={range_high:.2f}, OR low={range_low:.2f}, close={last.close:.2f}."
            ),
            entry_zone="Back below opening range high after wick rejection",
            stop_suggestion="Above rejection wick high",
            target_suggestion="Opening range midpoint/low",
            setup_quality_tags=["opening_fakeout", "rejection"],
            risk_flags=["OPENING_VOLATILITY"],
        )
