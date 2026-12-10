"""
Strategy Runner for Long Horizon Value.
Orchestrator calls this runner; it emits TradeIntents only.
"""

from __future__ import annotations

import math
from typing import Iterable

from src.config.runtime_config import RunMode
from src.market_data.session_pct_change import resolve_market_session_context
from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import aware_time
from src.strategies.long_horizon_value.contracts.watchlist import normalize_watchlist_symbol, watchlist_symbol_value
from src.strategies.long_horizon_value.deep_value_research import DeepValueReplayCandidate, observe_deep_value
from src.strategies.long_horizon_value.strategy_policy_v2 import POLICY_V2
from src.strategies.long_horizon_value.valuation_engine import ValuationSnapshot, compute_valuation_snapshot


class LongHorizonValueRunner:
    def run(self, context):
        """Evaluate the existing watchlist preview without admitting trades."""
        watchlist = self._coerce_watchlist(context)
        mode = self._resolve_mode(context)
        mode_label = mode.value if mode is not None else "UNKNOWN"
        session_label = self._resolve_session_label(context)
        replay_candidates = [row for row in watchlist if isinstance(row, DeepValueReplayCandidate)]
        reports = [
            {
                "status": "DIAGNOSTIC_ONLY",
                "reason": "Watchlist preview has no underwriting or execution authority.",
                "watchlist_k": len(watchlist),
            }
        ]

        underwriting_report = self._evaluate_underwriting_session_gate(
            session_label=session_label,
            watchlist=watchlist,
            context=context,
        )
        reports.append(underwriting_report)
        if replay_candidates:
            reports.extend(self._observe_deep_value(replay_candidates, context, mode, session_label))
        preview_rows = [row for row in watchlist if not isinstance(row, DeepValueReplayCandidate)]

        candidates: list[TradeIntent] = []
        fallback_allowed = mode in {RunMode.SIM, RunMode.PAPER}
        if not fallback_allowed:
            reports.append(
                {
                    "status": "FALLBACK_DISABLED",
                    "reason": "Deterministic fallback is only allowed in SIM/PAPER.",
                    "mode": mode_label,
                }
            )

        found_symbol = False
        for row in preview_rows:
            if not fallback_allowed:
                break
            symbol = self._symbol_of(row)
            if not symbol:
                continue
            found_symbol = True
            flags = row.get("data_quality_flags") if isinstance(row, dict) else getattr(row, "data_quality_flags", None)
            if flags is None:
                flags = ()
            if (not isinstance(flags, (list, tuple, set, frozenset))
                    or any(not isinstance(flag, str) or not flag.strip() for flag in flags)):
                reports.append({"status": "INVALID_WATCHLIST_QUALITY_FLAGS", "symbol": symbol})
                continue
            candidate = TradeIntent(
                symbol=symbol,
                direction="LONG",
                strategy_name="LongHorizonValue",
                confidence=0.55,
                rationale="Watchlist-only placeholder for a long-horizon value preview.",
                trader_type="LONG_HORIZON_VALUE",
                pattern_name="LHV_DETERMINISTIC_FALLBACK",
                data_quality_flags=list(flags),
                synthetic=True,
            )
            candidates.append(candidate)
            # Keep the preview deterministic: one candidate per cycle.
            break

        if fallback_allowed and not found_symbol and preview_rows:
            reports.append(
                {
                    "status": "NO_SYMBOLS",
                    "reason": "Watchlist has no nonblank text symbol.",
                }
            )

        candidates, approval_reports = self._enforce_manual_approval_gate(intents=candidates, context=context, mode=mode)
        reports.extend(approval_reports)
        candidates, allocation_reports = self._apply_capital_allocation_layer(intents=candidates, context=context)
        reports.extend(allocation_reports)
        candidates, valuation_reports = self._apply_valuation_scenario_layer(watchlist=preview_rows, intents=candidates, context=context)
        reports.extend(valuation_reports)
        reports.extend({
            "status": "FALLBACK_DIAGNOSTIC",
            "symbol": candidate.symbol,
            "direction": candidate.direction,
            "reason": candidate.rationale,
            "synthetic": candidate.synthetic,
            "executable": False,
        } for candidate in candidates)

        reports.append(
            {
                "status": "SUMMARY",
                "mode": mode_label,
                "session_label": session_label,
                "trade_intents": 0,
                "diagnostic_candidates": len(candidates),
            }
        )
        return {"trade_intents": [], "reports": reports, "metrics": {"watchlist_k": len(watchlist)}}

    @staticmethod
    def _observe_deep_value(
        candidates: list[DeepValueReplayCandidate], context, mode: RunMode | None, session_label: str,
    ) -> list[dict]:
        timestamp = context.get("timestamp_utc") if isinstance(context, dict) else getattr(context, "timestamp_utc", None)
        assessed_at = aware_time(timestamp)
        allowed = POLICY_V2.long_horizon_underwriting_batch.allowed_sessions
        skipped = {"status": "SIM_DEEP_VALUE_SKIPPED", "reason": "SIM_CLOSED_OR_OVN_REQUIRED"}
        if mode != RunMode.SIM or assessed_at is None or session_label not in allowed:
            return [skipped]
        try:
            actual_session = resolve_market_session_context(assessed_at).coarse
        except (OverflowError, ValueError):
            return [skipped]
        if actual_session not in (*allowed, "WEEKEND"):
            return [skipped]
        return [observe_deep_value(candidate, assessed_at=assessed_at) for candidate in candidates]

    def _enforce_manual_approval_gate(
        self,
        *,
        intents: list[TradeIntent],
        context,
        mode: RunMode | None,
    ) -> tuple[list[TradeIntent], list[dict]]:
        if not intents:
            return intents, []

        reports: list[dict] = []
        mode_label = str(getattr(mode, "value", mode) or "").upper()
        manual_approval = (context.get("manual_approval") if isinstance(context, dict)
                           else getattr(context, "manual_approval", None))
        gated_actions = {str(action).upper() for action in POLICY_V2.long_horizon_underwriting_batch.manual_approval_required_for}

        for intent in intents:
            action = self._resolve_intent_action(intent)

            if mode_label == RunMode.READ_ONLY.value:
                setattr(intent, "executable", False)
                reports.append({"status": "READ_ONLY_BLOCK"})

            if action not in gated_actions:
                continue

            if mode_label == RunMode.READ_ONLY.value or manual_approval is not True:
                setattr(intent, "executable", False)
                setattr(intent, "approval_status", "PENDING_MANUAL_APPROVAL")
                reports.append(
                    {
                        "status": "MANUAL_APPROVAL_REQUIRED",
                        "action": action,
                        "reason": "Manual approval required by long-horizon underwriting doctrine.",
                    }
                )

        return intents, reports

    def _apply_capital_allocation_layer(self, *, intents: list[TradeIntent], context) -> tuple[list[TradeIntent], list[dict]]:
        if not intents:
            return intents, []

        policy_model = POLICY_V2.long_horizon_capital_allocation
        portfolio_constraints = POLICY_V2.long_horizon_portfolio_constraints
        max_position_pct = min(POLICY_V2.risk_model.max_position_pct, portfolio_constraints.max_single_position_pct)
        max_new_allocation_pct = portfolio_constraints.max_new_allocation_pct
        tier_order = tuple(str(tier).upper() for tier in policy_model.conviction_tiers)
        tier_target_weights = {str(tier).upper(): float(weight) for tier, weight in policy_model.tier_target_weights.items()}
        default_tier = tier_order[-1] if tier_order else ""

        reports: list[dict] = []
        for intent in intents:
            action = self._resolve_intent_action(intent)
            if action not in {"BUY", "ADD"}:
                continue

            tier = self._resolve_conviction_tier(context=context, symbol=getattr(intent, "symbol", None), default_tier=default_tier)
            target_weight = tier_target_weights.get(tier)
            if target_weight is None:
                reports.append({"status": "INVALID_CONVICTION_TIER", "symbol": intent.symbol, "action": action})
                continue
            target_weight = min(float(target_weight), max_position_pct)
            existing_position_weight = self._resolve_existing_position_weight(context=context, symbol=getattr(intent, "symbol", None))
            if existing_position_weight is None:
                reports.append({"status": "INVALID_EXISTING_POSITION_WEIGHT",
                                "symbol": getattr(intent, "symbol", None), "action": action})
                continue
            remaining_weight = max(target_weight - existing_position_weight, 0.0)

            if action == "BUY" or existing_position_weight <= 0.0:
                proposed_weight = 0.5 * target_weight
            else:
                proposed_weight = remaining_weight / 3.0
            tranche_weight = min(proposed_weight, remaining_weight, max_new_allocation_pct)

            setattr(intent, "target_weight", float(target_weight))
            setattr(intent, "proposed_tranche_weight", float(tranche_weight))
            setattr(intent, "conviction_tier", tier)

            reports.append(
                {
                    "status": "CAPITAL_ALLOCATION_SNAPSHOT",
                    "symbol": getattr(intent, "symbol", None),
                    "conviction_tier": tier,
                    "target_weight": float(target_weight),
                    "proposed_tranche_weight": float(tranche_weight),
                    "max_position_pct": max_position_pct,
                }
            )

        return intents, reports

    def _apply_valuation_scenario_layer(self, *, watchlist: list[object], intents: list[TradeIntent], context) -> tuple[list[TradeIntent], list[dict]]:
        reports: list[dict] = [
            {
                "status": "VALUATION_LAYER_APPLIED",
                "watchlist_k": len(watchlist),
                "intents_n": len(intents),
                "sequence": "manual_approval_gate -> capital_allocation_layer -> valuation_scenario_layer",
            }
        ]

        default_scenarios = tuple(str(s).upper() for s in POLICY_V2.long_horizon_valuation_scenarios.scenarios)

        watchlist_symbols: list[str] = []
        for row in watchlist:
            symbol = self._symbol_of(row)
            if not symbol:
                continue
            if symbol not in watchlist_symbols:
                watchlist_symbols.append(symbol)

        snapshots_by_symbol: dict[str, ValuationSnapshot | None] = {}
        for symbol in watchlist_symbols:
            snapshot, missing = compute_valuation_snapshot(symbol=symbol, context=context, default_scenarios=default_scenarios)
            snapshots_by_symbol[symbol] = snapshot
            if snapshot is None:
                reports.append({"status": "VALUATION_DATA_MISSING", "symbol": symbol, "missing": missing})
                continue

            reports.append(
                {
                    "status": "VALUATION_SCENARIO_SNAPSHOT",
                    "symbol": symbol,
                    "scenario_set": snapshot.scenario_set,
                    "weighted_intrinsic": snapshot.weighted_intrinsic_value,
                    "price": snapshot.price,
                    "mos": snapshot.implied_margin_of_safety,
                    "band": snapshot.action_band,
                    "buy_gate_passed": snapshot.buy_gate_passed,
                }
            )

        for intent in intents:
            action = self._resolve_intent_action(intent)
            if action not in {"BUY", "ADD"}:
                continue

            symbol = self._symbol_of(intent)
            if not symbol:
                continue

            if symbol not in snapshots_by_symbol:
                snapshot, missing = compute_valuation_snapshot(symbol=symbol, context=context, default_scenarios=default_scenarios)
                snapshots_by_symbol[symbol] = snapshot
                if snapshot is None:
                    reports.append({"status": "VALUATION_DATA_MISSING", "symbol": symbol, "missing": missing})
                    continue
                reports.append(
                    {
                        "status": "VALUATION_SCENARIO_SNAPSHOT",
                        "symbol": symbol,
                        "scenario_set": snapshot.scenario_set,
                        "weighted_intrinsic": snapshot.weighted_intrinsic_value,
                        "price": snapshot.price,
                        "mos": snapshot.implied_margin_of_safety,
                        "band": snapshot.action_band,
                        "buy_gate_passed": snapshot.buy_gate_passed,
                    }
                )

            snapshot = snapshots_by_symbol[symbol]
            if snapshot is None:
                continue
            setattr(intent, "valuation_weighted_intrinsic", float(snapshot.weighted_intrinsic_value))
            setattr(intent, "valuation_mos", snapshot.implied_margin_of_safety)
            setattr(intent, "valuation_band", snapshot.action_band)
            setattr(intent, "valuation_scenarios", dict(snapshot.intrinsic_value_by_scenario))
            setattr(intent, "buy_gate_passed", snapshot.buy_gate_passed)

        return intents, reports

    def _evaluate_underwriting_session_gate(self, *, session_label: str, watchlist: list[object], context) -> dict:
        policy_model = POLICY_V2.long_horizon_underwriting_batch
        normalized_session = str(session_label or "UNKNOWN").upper()
        allowed_sessions = tuple(str(label).upper() for label in policy_model.allowed_sessions)
        forbid_sessions = tuple(str(label).upper() for label in policy_model.forbid_sessions)

        should_run_underwriting = normalized_session in allowed_sessions and normalized_session not in forbid_sessions
        if not should_run_underwriting:
            return {
                "status": "UNDERWRITING_SKIPPED_SESSION_GUARD",
                "reason": "Long-horizon underwriting batch is restricted to CLOSED/OVN runtime windows.",
                "session_label": normalized_session,
                "allowed_sessions": allowed_sessions,
                "forbid_sessions": forbid_sessions,
            }

        return self._run_underwriting_batch(
            session_label=normalized_session,
            watchlist=watchlist,
            context=context,
        )

    def _run_underwriting_batch(self, *, session_label: str, watchlist: list[object], context) -> dict:
        del context
        return {
            "status": "UNDERWRITING_UNAVAILABLE",
            "session_label": session_label,
            "reason": "The runner has no underwriting source integration.",
            "candidate_count": len(watchlist),
        }

    @staticmethod
    def _coerce_watchlist(context) -> list[object]:
        if isinstance(context, dict):
            payload = context.get("watchlist")
        else:
            payload = getattr(context, "watchlist", None)
        if isinstance(payload, list):
            return payload
        if isinstance(payload, Iterable):
            return list(payload)
        return []

    @staticmethod
    def _resolve_mode(context) -> RunMode | None:
        raw = context.get("mode") if isinstance(context, dict) else getattr(context, "mode", None)
        if isinstance(raw, RunMode):
            return raw
        return RunMode.__members__.get(str(raw or "").strip().upper())

    @staticmethod
    def _resolve_session_label(context) -> str:
        raw = None
        if isinstance(context, dict):
            raw = context.get("session_label")
        else:
            raw = getattr(context, "session_label", None)
        return str(raw or "UNKNOWN").upper()

    def _resolve_conviction_tier(self, *, context, symbol: str | None, default_tier: str) -> str:
        if isinstance(context, dict):
            payload = context.get("conviction_tier")
        else:
            payload = getattr(context, "conviction_tier", None)

        if isinstance(payload, dict):
            payload = watchlist_symbol_value(payload, symbol, missing=payload.get("default", default_tier))
        elif payload is None:
            return default_tier
        return str(payload).upper()

    def _resolve_existing_position_weight(self, *, context, symbol: str | None) -> float | None:
        if isinstance(context, dict):
            payload = context.get("existing_position_weight", 0.0)
        else:
            payload = getattr(context, "existing_position_weight", 0.0)

        if isinstance(payload, dict):
            payload = watchlist_symbol_value(payload, symbol, missing=payload.get("default", 0.0))

        if isinstance(payload, bool):
            return None
        try:
            weight = float(payload)
        except (TypeError, ValueError, OverflowError):
            return None
        return weight if math.isfinite(weight) and 0.0 <= weight <= 1.0 else None

    @staticmethod
    def _symbol_of(row: object) -> str | None:
        symbol = row.get("symbol") if isinstance(row, dict) else getattr(row, "symbol", None)
        return normalize_watchlist_symbol(symbol) or None

    @staticmethod
    def _resolve_intent_action(intent: TradeIntent) -> str:
        action = getattr(intent, "action", None)
        if action:
            return str(action).upper()
        direction = str(getattr(intent, "direction", "") or "").upper()
        if direction == "LONG":
            return "BUY"
        if direction == "SHORT":
            return "SELL"
        return direction
