from __future__ import annotations

from copy import deepcopy
from typing import Any

from src.setup_engine.setup_families.ross_families import GapGoPattern
from math import isfinite
from datetime import datetime

from src.setup_engine.registry import CANONICAL_SETUP_REGISTRY, SetupImplementationStatus
from src.strategies.common.watchlist_measurement import finite_measurement
from src.strategies.ross_momentum.patterns.setup_fidelity import claims_gap_go
from src.strategies.common.triggers.execution_cross import (
    execution_cross_candle_rejection, execution_occurrence_context,
)
from src.strategies.common.triggers.trigger_registry import resolve_trigger_evaluator


def _retains_evidence(original, returned):
    """Allow additional execution measurements without replacing source facts."""
    if type(original) is not type(returned):
        return False
    if isinstance(original, dict):
        return all(k in returned and _retains_evidence(v, returned[k]) for k, v in original.items())
    if isinstance(original, (tuple, list)):
        return len(original) == len(returned) and all(
            _retains_evidence(a, b) for a, b in zip(original, returned))
    return original == returned


class TriggerEngine:
    """Shared trigger engine mapping setup candidates to actionability states."""

    _ROUNDING = 6
    _FAMILY_ALIASES = {
        "ORB": "OPENING_RANGE_BREAKOUT",
        "PREMARKET_HIGH_BREAK": "PREMARKET_HIGH_BREAK",
        "PMH_BREAK": "PREMARKET_HIGH_BREAK",
        "MOMENTUM_RECLAIM": "VWAP_RECLAIM_CONTINUATION",
        "ASCENDING_TRIANGLE_BREAKOUT": "ASCENDING_TRIANGLE_BREAKOUT",
        "PENNANT_BREAK": "PENNANT_BREAK",
        "P_THREE_BAR_PULLBACK": "THREE_BAR_PULLBACK",
        "P_SECOND_PULLBACK": "SECOND_PULLBACK",
    }
    _DEFAULT_TRIGGER_TYPE = "BREAKOUT_HIGH"

    def evaluate_triggers(
        self,
        *,
        symbol: str,
        candles: list,
        setups: list[dict],
        levels: dict,
        structure: dict,
    ) -> list[dict]:
        if not setups:
            print(f"[TRIGGER_ENGINE] symbol={symbol} evaluated=0 ready=0")
            return []

        last_candle = candles[-1] if candles else None
        prev_candle = candles[-2] if len(candles) > 1 else None
        last_close = self._safe_float(self._read(last_candle, "close")) if last_candle else None
        last_high = self._safe_float(self._read(last_candle, "high")) if last_candle else None
        last_low = self._safe_float(self._read(last_candle, "low")) if last_candle else None
        prev_close = self._safe_float(self._read(prev_candle, "close")) if prev_candle else None

        outputs: list[dict] = []
        for setup in setups:
            if setup.get("setup_detected", True) is not True:
                continue
            setup_family = str(setup.get("setup_family_id") or "").upper()
            normalized_setup_family = self._FAMILY_ALIASES.get(setup_family, setup_family)
            if normalized_setup_family in {"THREE_BAR_PULLBACK", "SECOND_PULLBACK"} and normalized_setup_family != setup_family:
                setup = {**setup, "setup_family_id": normalized_setup_family, "setup_family": normalized_setup_family}
                setup_family = normalized_setup_family
            invalid_gap = self._invalid_gap_occurrence(setup)
            required_types = ["UNRESOLVED"] if invalid_gap else [
                str(t).upper()
                for t in (setup.get("required_trigger_types") or [])
                if str(t).upper() != "CONFIDENCE_GATE"
            ]
            if not required_types:
                fallback_by_setup = {
                    "GAP_GO": "PMH_BREAK",
                    "MICRO_PULLBACK": "PULLBACK_HIGH_BREAK",
                    "STAIR_STEP": "BREAKOUT_HIGH",
                    "ORB": "ORB_BREAK",
                }
                normalized_setup = self._FAMILY_ALIASES.get(setup_family, setup_family)
                trigger_type = fallback_by_setup.get(normalized_setup, self._DEFAULT_TRIGGER_TYPE)
            else:
                trigger_type = required_types[0]
            print(f"[TRIGGER][TYPE_SELECTED] symbol={symbol} trigger_type={trigger_type}")
            if trigger_type == "CONFIDENCE_GATE":
                raise RuntimeError("CONFIDENCE_GATE MUST NOT REACH TRIGGER ENGINE")

            trigger_price_reference = self._safe_float(setup.get("trigger_level"))
            if trigger_price_reference is None and not invalid_gap:
                trigger_price_reference = self._resolve_level_for_setup(setup_family=setup.get("setup_family_id"), levels=levels)

            invalidation_price_reference = None if invalid_gap else self._resolve_invalidation(
                setup=setup,
                levels=levels,
                structure=structure,
                last_low=last_low,
            )
            if invalid_gap:
                # Preserve the existing GAP_GO fail-closed path verbatim. Its
                # damaged bridge flags cannot replace the bounded reason.
                setup = {**setup, "quality_flags": []}
                trigger_ready_now, trigger_reason = False, "gap_go_invalid_occurrence"
                quality_flags, resolved_trigger = ["BLOCKED"], None
            else:
                trigger_ready_now, trigger_reason, quality_flags, resolved_trigger = self._is_ready(
                    trigger_type=trigger_type,
                    trigger_price_reference=trigger_price_reference,
                    invalidation_price_reference=invalidation_price_reference,
                    last_close=last_close,
                    last_high=last_high,
                    prev_close=prev_close,
                    setup=setup,
                    levels=levels,
                    structure=structure,
                    candles=candles,
                )
            execution_refinement_mode = str(setup.get("execution_refinement_mode") or "NONE")
            if isinstance(resolved_trigger, dict):
                trigger_type = str(resolved_trigger.get("trigger_type") or trigger_type)
                resolved_trigger_reference = self._safe_float(resolved_trigger.get("trigger_price_reference"))
                if resolved_trigger_reference is not None:
                    trigger_price_reference = resolved_trigger_reference
                resolved_invalidation_reference = self._safe_float(
                    resolved_trigger.get("invalidation_price_reference")
                )
                if resolved_invalidation_reference is not None:
                    comparison_trigger_reference = resolved_trigger_reference
                    if comparison_trigger_reference is None:
                        comparison_trigger_reference = trigger_price_reference
                    resolved_invalidation_compatible = (
                        comparison_trigger_reference is None
                        or resolved_invalidation_reference < comparison_trigger_reference
                    )
                    if resolved_invalidation_compatible:
                        invalidation_price_reference = resolved_invalidation_reference
                execution_refinement_mode = str(
                    resolved_trigger.get("execution_refinement_mode") or execution_refinement_mode
                )
            # State, signal and quality must describe the same occurrence.
            # A native veto can survive a closing-price recovery (e.g. the
            # reclaim low broke intrabar). Never turn that into an armed setup.
            supplied = None if invalid_gap else setup.get("quality_flags")
            if supplied is not None:
                if isinstance(supplied, (tuple, list, set, frozenset)) and all(
                    isinstance(flag, str) for flag in supplied
                ):
                    quality_flags.extend(supplied)
                else:
                    quality_flags.extend(["BLOCKED", "INVALID_SETUP_QUALITY_FLAGS"])
            flags = {flag.strip().upper() for flag in quality_flags}
            if "BLOCKED" in flags:
                trigger_state = "BLOCKED"
            elif "INVALIDATED" in flags or "NEAR_INVALIDATION" in flags:
                trigger_state = "INVALIDATED"
            else:
                trigger_state = "FIRED" if trigger_ready_now else "ARMED"
            if trigger_state in {"BLOCKED", "INVALIDATED"}:
                if trigger_ready_now:
                    trigger_reason = "setup_" + trigger_state.lower()
                trigger_ready_now = False
                quality_flags = [f for f in quality_flags if f.strip().upper() not in {"FIRED", "ARMED"}]
            if setup_family == "GAP_GO":
                print(
                    "[TRIGGER][GAP_GO] "
                    f"symbol={symbol} trigger={trigger_type} fired={bool(trigger_ready_now)}"
                )
            output = {
                "symbol": str(symbol),
                "setup_family_id": setup.get("setup_family_id"),
                "setup_name": setup.get("setup_name"),
                "trigger_type": trigger_type,
                "trigger_state": trigger_state,
                "trigger_ready_now": trigger_ready_now,
                "trigger_event_emitted": bool(trigger_ready_now),
                "trigger_reason": trigger_reason,
                "trigger_price_reference": trigger_price_reference,
                "invalidation_price_reference": invalidation_price_reference,
                "stop_price_reference": self._safe_float(setup.get("stop_level")),
                "execution_refinement_mode": execution_refinement_mode,
                "stop_anchor_type": str(setup.get("invalidation_anchor") or "STRUCTURE"),
                "trigger_quality_flags": sorted(set(quality_flags)),
            }
            if type(setup.get("canonical_result_index")) is int:
                output["canonical_result_index"] = setup["canonical_result_index"]
            if isinstance(resolved_trigger, dict) and "execution_stream" in resolved_trigger:
                output["execution_stream"] = resolved_trigger["execution_stream"]
            if "execution_stream" not in output and isinstance(setup.get("execution_stream"), dict):
                output["execution_stream"] = dict(setup["execution_stream"])
            outputs.append(output)

        print(
            "[TRIGGER_ENGINE] "
            f"symbol={symbol} evaluated={len(outputs)} ready={sum(1 for t in outputs if t.get('trigger_ready_now'))}"
        )
        return outputs

    @staticmethod
    def _read(item: Any, field: str) -> Any:
        if isinstance(item, dict):
            return item.get(field)
        return getattr(item, field, None)

    @staticmethod
    def _safe_float(value: Any) -> float | None:
        # Leave supplied NaN/Inf visible to family-specific candle rejection.
        try:
            return None if value is None else float(value)
        except (TypeError, ValueError, OverflowError):
            return None

    def _resolve_level_for_setup(self, *, setup_family: str | None, levels: dict) -> float | None:
        raw_family = str(setup_family or "").upper()
        family = self._FAMILY_ALIASES.get(raw_family, raw_family)
        mapping = {
            "PREMARKET_HIGH_BREAK": "premarket_high",
            "FIRST_PULLBACK": "ema_9",
            "MICRO_PULLBACK": "ema_9",
            "BULL_FLAG": "active_breakout_range.upper",
            "FLAT_TOP_BREAKOUT": "hod",
            "HOD_BREAK": "hod",
            "VWAP_RECLAIM_CONTINUATION": "vwap",
            "VWAP_PULLBACK": "vwap",
            "CONSOLIDATION_BREAKOUT": "active_breakout_range.upper",
            "ASCENDING_TRIANGLE_BREAKOUT": "active_breakout_range.upper",
            "PENNANT_BREAK": "active_breakout_range.upper",
            "MOMENTUM_RECLAIM": "vwap",
        }
        key = mapping.get(family)
        if not key:
            return None
        if "." in key:
            root, child = key.split(".", 1)
            nested = levels.get(root, {}) if isinstance(levels.get(root), dict) else {}
            return self._safe_float(nested.get(child))
        return self._safe_float(levels.get(key))

    @staticmethod
    def _invalid_gap_occurrence(setup: dict) -> bool:
        """A damaged bridge record must never fall back to a legacy diagnostic."""
        if not claims_gap_go(setup):
            return False
        flags = setup.get("quality_flags", [])
        if not isinstance(flags, (list, tuple)) or not all(isinstance(flag, str) for flag in flags):
            return True
        canonical = setup.get("source") == "canonical_pattern_result"
        if (not canonical and "canonical_result_index" not in setup
                and "execution_stream" not in setup and "setup_metadata" not in setup
                and "CANONICAL_PATTERN_TRIGGER_AUTHORITY" not in flags):
            return False
        index = setup.get("canonical_result_index")
        required = setup.get("required_trigger_types")
        return (
            not canonical or str(setup.get("setup_family_id")).upper() != "GAP_GO"
            or type(index) is not int or index < 0
            or not isinstance(required, (list, tuple)) or len(required) != 1
            or not isinstance(required[0], str) or required[0].upper() == "CONFIDENCE_GATE"
        )

    def _resolve_invalidation(self, *, setup: dict, levels: dict, structure: dict, last_low: float | None) -> float | None:
        explicit_invalidation = self._safe_float(setup.get("invalidation_level"))
        canonical_gap_go = (
            str(setup.get("setup_family_id") or "").upper() == "GAP_GO"
            and setup.get("source") == "canonical_pattern_result"
        )
        # Canonical Gap & Go must carry its occurrence's own invalidation level.
        if explicit_invalidation is not None or canonical_gap_go:
            return explicit_invalidation
        anchor = str(setup.get("invalidation_anchor") or "").lower()
        if "premarket_low" in anchor:
            return self._safe_float(levels.get("premarket_low"))
        if "vwap" in anchor:
            return self._safe_float(levels.get("vwap"))
        if "pullback" in anchor or "flag_low" in anchor or "consolidation_low" in anchor:
            return self._safe_float((structure.get("pullback_depth") or {}).get("anchor_low")) or last_low
        return last_low

    def _is_ready(
        self,
        *,
        trigger_type: str,
        trigger_price_reference: float | None,
        invalidation_price_reference: float | None,
        last_close: float | None,
        last_high: float | None,
        prev_close: float | None,
        setup: dict,
        levels: dict,
        structure: dict,
        candles: list,
    ) -> tuple[bool, str, list[str], dict | None]:
        flags: list[str] = []
        resolved_trigger: dict | None = None
        execution_stream_pullback = (
            str(setup.get("setup_family_id") or "").upper() in {"THREE_BAR_PULLBACK", "SECOND_PULLBACK"}
            and "execution_stream" in setup
        )
        stream = setup.get("execution_stream")
        canonical_authority_present = (
            "canonical_result_index" in setup
            or setup.get("ross_occurrence_authority") is True
        )
        if canonical_authority_present:
            valid_occurrence, rejection = execution_occurrence_context(setup)
            if not valid_occurrence or rejection:
                reason = rejection or "INVALID_EXECUTION_CONTEXT"
                if (
                    reason == "INVALID_EXECUTION_CONTEXT"
                    and str(setup.get("setup_family_id") or "").upper() == "GAP_GO"
                ):
                    reason = "GAP_GO_INVALID_EXECUTION_STREAM"
                return False, reason.lower(), ["BLOCKED"], None
        if isinstance(stream, dict) and stream.get("stream_provenance") not in ("PRESENT", "COMPUTED"):
            reason = "execution_stream_" + str(stream.get("stream_provenance") or "MISSING").lower()
            return False, reason, ["BLOCKED", "EXECUTION_STREAM_UNAVAILABLE"], {"execution_stream": stream}
        if last_close is None and not execution_stream_pullback:
            flags.append("MISSING_LAST_CLOSE")
            return False, "last_close_missing", flags, None

        trigger_type = str(trigger_type or "BREAKOUT_HIGH").upper()
        reclaim_state = str(structure.get("reclaim_state") or "NONE").upper()
        consolidation_active = bool(structure.get("consolidation_active"))
        impulse_active = bool(structure.get("impulse_active"))
        structure_is_actionable = bool(structure.get("is_actionable"))

        setup_family = str(setup.get("setup_family_id") or "").upper()
        if setup_family == "GAP_GO":
            canonical = setup.get("source") == "canonical_pattern_result"
            if canonical:
                stream = setup.get("execution_stream")
                if not isinstance(stream, dict):
                    return False, "gap_go_invalid_execution_stream", ["BLOCKED"], None
                rejection, execution_bars = GapGoPattern.validated_candles(
                    candles, clock=stream.get("observed_at_utc"),
                    timeframe=stream.get("execution_trigger_timeframe"), require_clock=True, completed_only=False)
                if rejection or not execution_bars:
                    return False, "gap_go_" + str(rejection or "missing_candles").lower(), ["BLOCKED"], None
                stop = self._safe_float(setup.get("stop_level"))
                prices = (trigger_price_reference, stop, invalidation_price_reference)
                price_fields = ("trigger_level", "stop_level", "invalidation_level")
                if (
                    trigger_type not in {"PMH_BREAK", "HOD_BREAK", "BREAK_AND_HOLD"}
                    or any(isinstance(setup.get(field), bool) for field in price_fields)
                    or any(price is None or not isfinite(price) or price <= 0 for price in prices)
                    or stop >= trigger_price_reference
                    or invalidation_price_reference >= trigger_price_reference
                ):
                    return False, "gap_go_invalid_canonical_contract", ["BLOCKED"], None
                metadata = setup.get("setup_metadata") or {}
                if not isinstance(metadata, dict):
                    return False, "gap_go_invalid_contract_metadata", ["BLOCKED"], None
                if metadata.get("entry_contract_block_reason"):
                    return False, str(metadata["entry_contract_block_reason"]), ["BLOCKED"], None
                try:
                    source_clock = datetime.fromisoformat(metadata.get("observed_at_utc"))
                    execution_clock = datetime.fromisoformat(stream.get("observed_at_utc"))
                except (TypeError, ValueError):
                    return False, "gap_go_observation_context_mismatch", ["BLOCKED"], None
                if source_clock.tzinfo is None or source_clock != execution_clock:
                    return False, "gap_go_observation_context_mismatch", ["BLOCKED"], None
                reference_name = {"PMH_BREAK": "premarket_high", "HOD_BREAK": "hod",
                                  "BREAK_AND_HOLD": "opening_range_high"}.get(trigger_type)
                if metadata.get("trigger_reference_name") != reference_name:
                    return False, "gap_go_reference_kind_mismatch", ["BLOCKED"], None
                if metadata.get("trigger_reference_level") != trigger_price_reference:
                    return False, "gap_go_reference_mismatch", ["BLOCKED"], None
                if trigger_type == "BREAK_AND_HOLD":
                    # The prior close must be the immediate predecessor, not
                    # a stale candle or another partial sample of this bar.
                    rejection = execution_cross_candle_rejection(execution_bars[-2:], stream, canonical=True)
                    if rejection:
                        return False, "gap_go_" + rejection.lower(), ["BLOCKED"], None
                last_close = self._safe_float(self._read(execution_bars[-1], "close"))
                last_high = self._safe_float(self._read(execution_bars[-1], "high"))
                prev_close = self._safe_float(self._read(execution_bars[-2], "close")) if len(execution_bars) > 1 else None
            if trigger_price_reference is None:
                flags.append("MISSING_TRIGGER_REFERENCE")
                return False, "trigger_reference_missing", flags, None
            ready, reason = self._evaluate_gap_go_trigger(
                trigger_type=trigger_type,
                trigger_price_reference=trigger_price_reference,
                last_close=last_close,
                last_high=last_high,
                prev_close=prev_close,
                levels={} if canonical else levels,
            )
        else:
            # An indexed detector result must never reach the legacy breakout
            # path after losing its source, stream or registered family.
            registry_trigger = self._evaluate_registered_trigger(
                setup=setup,
                levels=levels,
                candles=candles,
            )
            if registry_trigger is None and "canonical_result_index" in setup:
                return False, "indexed_trigger_mapping_missing", ["BLOCKED"], None
            if registry_trigger is not None:
                ready = registry_trigger.get("trigger_ready_now") is True
                state = registry_trigger.get("trigger_state")
                emitted_supplied = "trigger_event_emitted" in registry_trigger
                emitted = registry_trigger.get("trigger_event_emitted")
                if ((ready and (state != "FIRED"
                                or (emitted_supplied and emitted is not True)))
                        or (not ready and (state == "FIRED" or emitted is True))):
                    return False, "registered_trigger_state_conflict", ["BLOCKED"], registry_trigger
                reason = str(registry_trigger.get("trigger_reason") or "registered_trigger_not_ready")
                trigger_type = str(registry_trigger.get("trigger_type") or trigger_type)
                flags.append(str(registry_trigger.get("trigger_state") or ("FIRED" if ready else "ARMED")))
                for key in ("trigger_quality_flags", "quality_flags"):
                    supplied = registry_trigger.get(key, ())
                    if not isinstance(supplied, (list, tuple, set, frozenset)) or not all(
                            isinstance(flag, str) for flag in supplied):
                        return False, "invalid_registered_trigger_flags", ["BLOCKED"], None
                    flags.extend(supplied)
                trigger_price_reference = self._safe_float(
                    registry_trigger.get("trigger_price_reference")
                ) or trigger_price_reference
                invalidation_price_reference = self._safe_float(
                    registry_trigger.get("invalidation_price_reference")
                ) or invalidation_price_reference
                resolved_trigger = dict(registry_trigger)
                if (
                    ready
                    and str(setup.get("setup_family_id") or "").upper() == "PREMARKET_HIGH_BREAK"
                    and bool(structure.get("pre_activation_ready"))
                ):
                    symbol = str(structure.get("symbol") or "UNKNOWN")
                    print(f"[ROSS][PRE_TRIGGER_PROMOTION] symbol={symbol} reason=PRE_ACTIVATION_BREAKOUT")
            elif trigger_price_reference is None:
                flags.append("MISSING_TRIGGER_REFERENCE")
                return False, "trigger_reference_missing", flags, None
            elif trigger_type in {"BREAKOUT_HIGH", "HOD_BREAK", "PMH_BREAK", "RANGE_BREAK", "PULLBACK_HIGH_BREAK"}:
                ready, reason = self._evaluate_breakout_trigger(
                    last_close=last_close,
                    last_high=last_high,
                    trigger_price_reference=trigger_price_reference,
                    setup_family=setup.get("setup_family_id"),
                    structure=structure,
                    structure_is_actionable=structure_is_actionable,
                    invalidation_price_reference=invalidation_price_reference,
                    flags=flags,
                )
            elif trigger_type == "BREAK_AND_HOLD":
                ready = last_close >= trigger_price_reference and impulse_active
                reason = "break_and_hold_confirmed" if ready else "break_and_hold_not_confirmed"
            elif trigger_type == "RECLAIM":
                ready = last_close >= trigger_price_reference and "RECLAIM" in reclaim_state
                reason = "reclaim_already_confirmed" if ready else "reclaim_not_confirmed"
            else:
                ready = last_high is not None and last_high >= trigger_price_reference
                reason = "high_tagged_trigger" if ready else "trigger_not_tagged"

        if consolidation_active and trigger_type in {"RANGE_BREAK", "BREAK_AND_HOLD"}:
            flags.append("CONSOLIDATION_CONTEXT")
        if invalidation_price_reference is None:
            flags.append("MISSING_INVALIDATION_REFERENCE")
        invalidation_violated = (
            last_close is not None and invalidation_price_reference is not None
            and last_close <= invalidation_price_reference
        )
        if invalidation_violated:
            flags.append("NEAR_INVALIDATION")
            ready = False
            reason = "at_or_below_invalidation"

        return ready, reason, flags, resolved_trigger

    def _evaluate_registered_trigger(self, *, setup: dict, levels: dict, candles: list) -> dict | None:
        family = str(setup.get("setup_family_id") or "").upper()
        evaluator = resolve_trigger_evaluator(family)
        if evaluator is None:
            spec = CANONICAL_SETUP_REGISTRY.get(family)
            if spec is not None and spec.status in {SetupImplementationStatus.TRADE_READY, SetupImplementationStatus.PROBATIONARY}:
                print(
                    "[PIPELINE][ERROR] "
                    f"SETUP_TRIGGER_MAPPING_MISSING setup_family={family}"
                )
                return {
                    "trigger_type": "UNMAPPED",
                    "trigger_state": "BLOCKED",
                    "trigger_ready_now": False,
                    "trigger_event_emitted": False,
                    "trigger_reason": "setup_trigger_mapping_missing",
                    "trigger_price_reference": self._safe_float(setup.get("trigger_level")),
                    "invalidation_price_reference": self._safe_float(setup.get("invalidation_level")),
                    "trigger_quality_flags": ["BLOCKED", "SETUP_TRIGGER_MAPPING_MISSING"],
                }
            return None
        # Reject malformed explicit prices before any family can substitute
        # a fallback, treat a boolean as a price or overflow and lose its peers.
        for field in ("trigger_level", "stop_level", "invalidation_level"):
            if setup.get(field) is not None:
                measured = finite_measurement(setup[field])
                if measured is None or measured <= 0:
                    return {"trigger_state": "BLOCKED", "trigger_ready_now": False,
                            "trigger_event_emitted": False,
                            "trigger_reason": "invalid_" + field}
        indexed = "canonical_result_index" in setup
        trigger_payload = evaluator(
            deepcopy(setup) if indexed else setup,
            {
                **(levels if isinstance(levels, dict) else {}),
                "candles": list(candles or []),
            },
        )
        if indexed and isinstance(trigger_payload, dict):
            for field, expected in (
                ("execution_stream", setup["execution_stream"]),
                ("canonical_result_index", setup["canonical_result_index"]),
                ("source", setup["source"]),
                ("setup_family_id", setup.get("setup_family_id")),
            ):
                if field in trigger_payload and not _retains_evidence(expected, trigger_payload[field]):
                    return {"trigger_state": "BLOCKED", "trigger_ready_now": False,
                            "trigger_event_emitted": False,
                            "trigger_reason": "registered_trigger_conflict_" + field}
            ready = trigger_payload.get("trigger_ready_now") is True
            state = trigger_payload.get("trigger_state")
            emitted_supplied = "trigger_event_emitted" in trigger_payload
            emitted = trigger_payload.get("trigger_event_emitted")
            if ((ready and (state != "FIRED"
                            or (emitted_supplied and emitted is not True)))
                    or (not ready and (state == "FIRED" or emitted is True))):
                return {"trigger_state": "BLOCKED", "trigger_ready_now": False,
                        "trigger_event_emitted": False,
                        "trigger_reason": "registered_trigger_state_conflict"}
            # Evaluators normalize integral prices to floats. Never normalize
            # booleans or accept a missing price in place of a supplied stop.
            for name in ("trigger", "stop", "invalidation"):
                level = name + "_level"
                for field in (level, name + "_price_reference"):
                    if field not in trigger_payload:
                        continue
                    returned_price = finite_measurement(trigger_payload[field])
                    if returned_price is None or returned_price <= 0:
                        return {"trigger_state": "BLOCKED", "trigger_ready_now": False,
                                "trigger_event_emitted": False,
                                "trigger_reason": "invalid_registered_" + field}
                    expected_price = finite_measurement(setup.get(level))
                    if expected_price is not None and returned_price != expected_price:
                        return {"trigger_state": "BLOCKED", "trigger_ready_now": False,
                                "trigger_event_emitted": False,
                                "trigger_reason": "registered_trigger_conflict_" + field}
        if family == "BULL_FLAG" and not isinstance(trigger_payload, dict):
            print("[PIPELINE][ERROR] BULL_FLAG_WITHOUT_TRIGGER")
        return trigger_payload if isinstance(trigger_payload, dict) else None

    def _evaluate_gap_go_trigger(
        self,
        *,
        trigger_type: str,
        trigger_price_reference: float,
        last_close: float,
        last_high: float | None,
        prev_close: float | None,
        levels: dict,
    ) -> tuple[bool, str]:
        premarket_high = self._safe_float(levels.get("premarket_high"))
        hod = self._safe_float(levels.get("hod"))
        trigger_type = str(trigger_type or "BREAKOUT_HIGH").upper()
        if trigger_type == "PMH_BREAK":
            level = premarket_high if premarket_high is not None else trigger_price_reference
            price = last_close
            if last_high is not None:
                price = max(last_close, last_high)
            ready = price >= level
            return ready, "gap_go_pmh_break" if ready else "gap_go_pmh_not_broken"
        if trigger_type == "HOD_BREAK":
            level = hod if hod is not None else trigger_price_reference
            price = last_close
            if last_high is not None:
                price = max(last_close, last_high)
            ready = price >= level
            return ready, "gap_go_hod_break" if ready else "gap_go_hod_not_broken"
        if trigger_type == "BREAK_AND_HOLD":
            hold_level = trigger_price_reference
            ready = last_close >= hold_level and prev_close is not None and prev_close >= hold_level
            return ready, "gap_go_break_and_hold" if ready else "gap_go_break_and_hold_not_confirmed"
        ready = last_high is not None and last_high > trigger_price_reference
        return ready, "gap_go_prev_high_break" if ready else "gap_go_prev_high_not_broken"

    def _evaluate_breakout_trigger(
        self,
        *,
        last_close: float,
        last_high: float | None,
        trigger_price_reference: float,
        setup_family: str | None,
        structure: dict,
        structure_is_actionable: bool,
        invalidation_price_reference: float | None,
        flags: list[str],
    ) -> tuple[bool, str]:
        price = last_close
        if last_high is not None:
            price = max(last_close, last_high)
        ready = price >= trigger_price_reference
        reason = "breakout_already_through_level" if ready else "BREAKOUT_NOT_CLEARED"
        previous_pullback_high = self._safe_float(structure.get("previous_pullback_high"))
        setup_family_name = str(setup_family or "").upper()
        pre_activation = bool(structure.get("pre_activation_ready"))
        invalidation_violated = (
            last_close is not None and invalidation_price_reference is not None
            and last_close <= invalidation_price_reference
        )
        if (
            bool(structure.get("pullback_active"))
            and last_high is not None
            and previous_pullback_high is not None
            and last_high > previous_pullback_high
        ):
            ready = True
            reason = "FIRST_NEW_HIGH"
            flags.append("FIRST_NEW_HIGH")
        elif (
            setup_family_name == "PREMARKET_HIGH_BREAK"
            and pre_activation
            and structure_is_actionable
            and invalidation_violated is False
            and price >= trigger_price_reference
        ):
            ready = True
            reason = "PRE_ACTIVATION_BREAKOUT"
            flags.append("PRE_ACTIVATION_TRIGGER")
            symbol = str(structure.get("symbol") or "UNKNOWN")
            print(f"[ROSS][PRE_TRIGGER_PROMOTION] symbol={symbol} reason=PRE_ACTIVATION_BREAKOUT")
        return ready, reason

