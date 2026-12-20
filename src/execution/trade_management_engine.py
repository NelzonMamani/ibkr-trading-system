from __future__ import annotations

import os
import math
from decimal import Decimal
import hashlib
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Callable

from src.core.take_profit_authority import TakeProfitAuthority
from src.core.trailing_stop_authority import TrailingStopAuthority, TrailingStopDecisionStatus
from src.strategies.ross_momentum.exit_intelligence import ExitDecision, RossExitIntelligence


def _valid_share_count(qty, requested: int) -> bool:
    whole = (type(qty) is int
             or (type(qty) is float and qty.is_integer())
             or (type(qty) is Decimal and qty.is_finite() and qty == qty.to_integral_value()))
    return whole and 0 <= qty <= requested


@dataclass
class PositionState:
    symbol: str
    entry_price: float
    quantity: int
    entry_timestamp: datetime
    highest_price_seen: float
    lowest_price_seen: float
    current_price: float
    unrealized_pnl: float
    holding_time_seconds: int
    strategy_name: str
    setup_family: str
    entry_reason: str
    stop_loss_price: float
    break_even_price: float
    last_trail_price: float
    first_target_price: float | None
    second_target_price: float | None
    target_type: str
    exit_stage: str = "NONE"  # NONE / PARTIAL / FINAL
    reference_order_id: str | None = None
    partial_taken: bool = False
    trailing_active: bool = False
    target_model: str | None = None
    relationship_id: str | None = None


@dataclass
class BullFlagMicroPlan:
    """Durable facts for the approved relationship, owned by the fill manager."""
    relationship_id: str
    symbol: str
    security_id: str
    parent_id: str
    initial_order_id: str
    original_stop: float
    entry_quantity: int = 0
    entry_notional: float = 0.0
    entry_terminal: bool = False
    reconciled: bool = False
    e0: float | None = None
    r0: float | None = None
    milestone_price: float | None = None
    milestone_quantity: int | None = None
    milestone_filled: int = 0
    milestone_order_id: str | None = None
    milestone_consumed: bool = False
    final_exit_order_id: str | None = None
    final_exit_reason: str | None = None
    protection_trade_id: str | None = None
    protection_broker_order_id: str | None = None
    pending_stop_cancel: str | None = None
    pending_stop_resize: bool = False
    add_count: int = 0
    consumed_children: list[str] = field(default_factory=list)
    orders: dict = field(default_factory=dict)
    paused: bool = False

    def freeze(self) -> None:
        if self.e0 is not None or not self.entry_terminal or not self.reconciled or self.entry_quantity <= 0:
            return
        entry = self.entry_notional / self.entry_quantity
        risk = entry - self.original_stop
        if not math.isfinite(risk) or risk <= 0:
            self.paused = True
            return
        self.e0, self.r0 = entry, risk
        self.milestone_price = entry + 2 * risk


@dataclass(frozen=True)
class TradeIntent:
    symbol: str
    direction: str
    quantity: int
    strategy_name: str
    rationale: str
    reference_order_id: str | None
    exit_type: str | None = None
    action: str = "EXIT"
    reason: str = ""
    relationship_id: str | None = None
    management_action_id: str | None = None

    def __post_init__(self) -> None:
        if self.action != "EXIT" and self.direction.upper() == "SELL":
            object.__setattr__(self, "action", "EXIT")
        if not self.reason:
            object.__setattr__(self, "reason", self.rationale)


class TradeManagementEngine:
    """Deterministic post-fill position management using broker-truth fills."""

    def __init__(
        self,
        price_lookup: Callable[[str], float] | None = None,
        exit_intelligence: RossExitIntelligence | None = None,
        *,
        quick_profit_threshold: float = 0.15,
        max_hold_time_seconds: int = 120,
        trail_buffer: float = 0.01,
        fast_failure_seconds: int = 20,
        fast_failure_min_progress: float = 0.01,
        stall_candles_without_high: int = 3,
        stall_rejections_threshold: int = 2,
        stop_update_callback: Callable | None = None,
        cancel_order_callback: Callable | None = None,
        persistence_adapter=None,
        state_namespace: str = "SIM",
    ) -> None:
        self._persistence = persistence_adapter
        self._state_namespace = "ross-bull-micro:" + state_namespace
        self._relationship_plans: dict[str, BullFlagMicroPlan] = {}
        self._parents: dict[str, dict] = {}
        self._stop_update_callback = stop_update_callback
        self._cancel_order_callback = cancel_order_callback
        self._positions: dict[str, PositionState] = {}
        self._seen_exec_ids: set[str] = set()
        self._pending_exit: set[str] = set()
        self._price_lookup = price_lookup
        self._quick_profit_threshold = float(quick_profit_threshold)
        self._max_hold_time_seconds = int(max_hold_time_seconds)
        self._trail_buffer = float(trail_buffer)
        self._fast_failure_seconds = int(fast_failure_seconds)
        self._fast_failure_min_progress = float(fast_failure_min_progress)
        self._stall_candles_without_high = int(stall_candles_without_high)
        self._stall_rejections_threshold = int(stall_rejections_threshold)
        self.trailing_stop_authority = TrailingStopAuthority()
        self._exit_intelligence_enabled = os.getenv("TRADE_MGMT_EXIT_INTELLIGENCE_ENABLED", "1").lower() in {"1", "true", "yes", "on"}
        self._exit_intelligence = exit_intelligence or RossExitIntelligence(
            max_hold_time_seconds=self._max_hold_time_seconds,
            fast_failure_seconds=self._fast_failure_seconds,
            fast_failure_min_progress=self._fast_failure_min_progress,
            stall_candles_without_high=self._stall_candles_without_high,
            stall_rejections_threshold=self._stall_rejections_threshold,
        )

    def _save_relationship_state(self) -> None:
        if self._persistence is None:
            return
        if not getattr(self._persistence, "enabled", True) or getattr(self._persistence, "backend", "sqlite") != "sqlite":
            raise RuntimeError("relationship_persistence_disabled")
        payload = {
            "version": 1, "parents": self._parents,
            "plans": {key: asdict(value) for key, value in self._relationship_plans.items()},
            "positions": {key: asdict(value) for key, value in self._positions.items() if value.relationship_id},
            "seen_exec_ids": sorted(self._seen_exec_ids),
            "pending_exit": sorted(self._pending_exit),
        }
        self._persistence.store_management_state(self._state_namespace, payload)

    def restore_relationship_state(self) -> None:
        if self._persistence is None:
            return
        payload = self._persistence.fetch_management_state(self._state_namespace)
        if payload is None:
            return
        if payload.get("version") != 1:
            raise ValueError("unsupported_relationship_state")
        self._parents = payload["parents"]
        self._relationship_plans = {key: BullFlagMicroPlan(**value) for key, value in payload["plans"].items()}
        for plan in self._relationship_plans.values():
            plan.reconciled = False  # persistence is not current broker truth
        for key, value in payload["positions"].items():
            value["entry_timestamp"] = datetime.fromisoformat(value["entry_timestamp"])
            self._positions[key] = PositionState(**value)
        self._seen_exec_ids.update(payload["seen_exec_ids"])
        self._pending_exit.update(payload["pending_exit"])

    def compose_bull_flag(self, pattern, inputs, *, security_id: str, now: datetime, allow_standalone: bool = False):
        """Compose a relationship; active registry may also admit native standalone proof."""
        from dataclasses import replace
        from src.setup_engine.setup_families.micro_pullback import MicroPullbackPattern
        from src.strategies.common.patterns.pullback_utils import has_contiguous_candle_history
        from src.strategies.ross_momentum.patterns.setup_fidelity import blocking_input_reason
        from src.strategies.ross_momentum.strategy_policy import BULL_FLAG_MICRO_MANAGEMENT_PROFILE
        if not security_id:
            return pattern._rejected("relationship_security_unavailable", inputs)
        from src.core.engines.execution_mode_engine import ExecutionModeEngine
        session = str(inputs.session_label or "").upper()
        # Core reports these phases separately, but they share Ross's early-session scope.
        if session in {"OPENING_0_30", "MORNING"}:
            session = "RTH_OPEN"
        block = ExecutionModeEngine().ross_exposure_block_reason(session_label=session,
            rvol=inputs.liquidity_context.rvol, spread=inputs.liquidity_context.spread)
        if block:
            return pattern._rejected(block, inputs)
        key = f"RossMomentumStrategyV1:{security_id}"
        primary = inputs.primary_timeframe
        refinement = inputs.execution_refinement_timeframe
        seconds = {"10s": 10, "1m": 60, "3m": 180, "5m": 300}
        # Use one observation boundary for stream closure and native child
        # validation. A later composition call cannot finish a bar in the
        # already-observed snapshot or establish a newer parent from it.
        clock = inputs.observed_at_utc if inputs.observed_at_utc is not None else now
        if any(not isinstance(value, datetime) or value.tzinfo is None for value in (clock, now)):
            return pattern._rejected("relationship_observation_clock_unavailable", inputs)
        if clock > now:
            return pattern._rejected("relationship_observation_clock_future", inputs)
        def closed(candles, timeframe):
            width = seconds.get(timeframe)
            return bool(width and candles and all(isinstance(c.timestamp, datetime) and c.timestamp.tzinfo
                and c.timestamp.timestamp() + width <= clock.timestamp() for c in candles))
        # Runtime streams can contain an in-progress bar. Only actual closed bars
        # participate; no synthetic close or timeframe substitution is permitted.
        def closed_stream(candles, timeframe):
            width = seconds.get(timeframe)
            if not width or any(not isinstance(c.timestamp, datetime) or not c.timestamp.tzinfo for c in candles):
                return []
            return [c for c in candles if c.timestamp.timestamp() + width <= clock.timestamp()]

        native_inputs = inputs
        streams = {tf: closed_stream(list(rows), tf) for tf, rows in inputs.timeframe_candles.items()}
        inputs = replace(inputs, candles=closed_stream(inputs.candles, primary), timeframe_candles=streams)

        def contiguous_parent_structure(origin, completed):
            retained = [c for c in inputs.candles if origin <= c.timestamp.isoformat() <= completed]
            return (bool(retained) and retained[0].timestamp.isoformat() == origin
                    and retained[-1].timestamp.isoformat() == completed
                    and has_contiguous_candle_history(retained, seconds[primary]))

        parent = self._parents.get(key)
        if (session not in {"PRE", "RTH_OPEN", "RTH_MID", "RTH_LATE"}
                or inputs.timeframe_provenance.get(primary) != "PRESENT"
                or not closed(inputs.candles, primary)):
            return pattern._rejected("parent_input_unavailable", inputs)
        formation = pattern.evaluate_formation(inputs)
        if formation.detected and not contiguous_parent_structure(
                formation.setup_metadata["origin_timestamp"].isoformat(),
                formation.setup_metadata["structure_completed_timestamp"].isoformat()):
            formation = pattern._rejected("gapped_flag_structure", inputs)
        if parent:
            timestamps = {c.timestamp.isoformat() for c in inputs.candles}
            if (parent["symbol"] != inputs.symbol or parent["origin_timestamp"] not in timestamps or parent["session"] != session
                    or min((c.low for c in inputs.candles if c.timestamp.isoformat() >= parent["completed_timestamp"]), default=float("inf")) < parent["invalidation"]):
                parent["state"] = "INVALIDATED"
                self._save_relationship_state()
            if parent["state"] != "ARMED":
                if formation.detected and formation.setup_metadata["origin_timestamp"].isoformat() > parent["completed_timestamp"]:
                    parent = None
                else:
                    return pattern._rejected("parent_invalidated_or_expired", inputs)
            elif (parent["structure_timeframe"] != primary or not contiguous_parent_structure(
                    parent["origin_timestamp"], parent["completed_timestamp"])):
                return pattern._rejected("parent_structure_gap", inputs)
        if parent is None and formation.detected:
            metadata = formation.setup_metadata
            origin = metadata["origin_timestamp"].isoformat()
            parent_id = hashlib.sha256(f"{key}:{session}:{primary}:{origin}".encode()).hexdigest()[:24]
            parent = {"parent_id": parent_id, "security_id": security_id, "symbol": inputs.symbol,
                "session": session, "origin_timestamp": origin,
                "completed_timestamp": metadata["structure_completed_timestamp"].isoformat(),
                "structure_timeframe": primary, "invalidation": formation.invalidation_level,
                "flag_high": formation.trigger_level, "state": "ARMED", "consumed_children": []}
            self._parents[key] = parent
            self._save_relationship_state()
        if parent is None:
            # Optional Micro composition must not erase an independently confirmed
            # standalone Bull Flag. Never escape an existing relationship's state
            # or ownership through this path; its invalidation/replay guards above
            # and its retained plans remain authoritative.
            if (allow_standalone and inputs.symbol not in self._positions
                    and not any(plan.security_id == security_id for plan in self._relationship_plans.values())):
                standalone = pattern.evaluate(native_inputs)
                if standalone.detected:
                    return standalone
            return pattern._rejected("relationship_parent_unavailable", inputs)
        if (inputs.timeframe_provenance.get(refinement) != "PRESENT"
                or not closed(streams.get(refinement), refinement)
                or blocking_input_reason(inputs, "P_MICRO_PULLBACK")
                or blocking_input_reason(inputs, "P_BULL_FLAG")):
            return pattern._rejected("child_input_unavailable", inputs)
        child_candles = streams[refinement]
        child = MicroPullbackPattern().evaluate(replace(
            inputs, candles=child_candles, timeframe=refinement,
            # Preserve the original acquisition clock when bound. Legacy
            # component composition already supplies its authoritative `now`.
            observed_at_utc=clock,
        ))
        if not child.detected:
            return pattern._rejected("parent_armed_no_eligible_child", inputs)
        parent_end = datetime.fromisoformat(parent["completed_timestamp"]).timestamp() + seconds[primary]
        if child_candles[-1].timestamp.timestamp() < parent_end:
            return pattern._rejected("child_predates_closed_parent", inputs)
        child_id = hashlib.sha256(f"{parent['parent_id']}:{refinement}:{child_candles[-1].timestamp.isoformat()}".encode()).hexdigest()[:24]
        if child_id in parent["consumed_children"]:
            return pattern._rejected("child_already_consumed", inputs)
        if child.stop_level < parent["invalidation"]:
            return pattern._rejected("child_below_parent_invalidation", inputs)
        context = {"profile": BULL_FLAG_MICRO_MANAGEMENT_PROFILE,
            "parent_id": parent["parent_id"], "child_id": child_id, "security_id": security_id,
            "parent_invalidation": parent["invalidation"], "parent_origin": parent["origin_timestamp"],
            "parent_completed": parent["completed_timestamp"], "structure_timeframe": primary,
            "child_timeframe": refinement, "child_timestamp": child_candles[-1].timestamp.isoformat()}
        return replace(child, setup_id=pattern.pattern_id, setup_family_id="BULL_FLAG", pattern_name=pattern.name,
            target_suggestion=BULL_FLAG_MICRO_MANAGEMENT_PROFILE,
            rationale_text="Armed Bull Flag with confirmed same-security Micro Pullback. " + child.rationale_text,
            setup_metadata={**child.setup_metadata, "relationship": context})

    def prepare_relationship_intent(self, intent, context: dict) -> bool:
        parent = next((p for p in self._parents.values() if p["parent_id"] == context["parent_id"]), None)
        if parent is None or parent["state"] != "ARMED" or context.get("warning") or context["child_id"] in parent["consumed_children"]:
            return False
        position = self._positions.get(intent.symbol)
        action = "ENTRY"
        relationship_id = context["parent_id"] + ":" + context["child_id"]
        if position:
            if not position.relationship_id:
                return False
            plan = self._relationship_plans[position.relationship_id]
            if plan.parent_id != context["parent_id"] or plan.security_id != context["security_id"]:
                return False
            quantity = self.relationship_add_quantity(position.relationship_id, price=float(intent.entry_price),
                warning=False, parent_valid=True, child_id=context["child_id"])
            if quantity <= 0:
                return False
            action, relationship_id = "ADD", position.relationship_id
            intent.quantity = quantity
            intent.requested_quantity = quantity
        elif parent["consumed_children"]:
            prior = [p for p in self._relationship_plans.values() if p.security_id == context["security_id"]]
            if any(not p.reconciled or p.paused or any(not o["terminal"] for o in p.orders.values()) for p in prior):
                return False
            action = "REENTRY"
        # Prevent same-event intents across cycles, including rejected attempts.
        parent["consumed_children"].append(context["child_id"])
        intent.relationship_context = {**context, "relationship_id": relationship_id, "action": action}
        self._save_relationship_state()
        return True

    def is_relationship_add(self, intent) -> bool:
        context = getattr(intent, "relationship_context", None) or {}
        plan = self._relationship_plans.get(context.get("relationship_id"))
        position = self._positions.get(intent.symbol)
        return bool(context.get("profile") == "BULL_FLAG_MICRO_2R_V1" and context.get("action") == "ADD"
            and plan and position and position.quantity > 0 and position.relationship_id == plan.relationship_id
            and (plan.symbol, plan.security_id, plan.parent_id) == (intent.symbol, context.get("security_id"), context.get("parent_id")))

    def risk_quantity(self, intent, *, quantity_cap: int, value_cap: float,
                      risk_cap: float | None = None, max_adds: int | None = None,
                      incremental_value_cap: float | None = None) -> int:
        context = intent.relationship_context
        if context.get("profile") != "BULL_FLAG_MICRO_2R_V1" or context.get("warning"):
            return 0
        price = float(intent.entry_price)
        if not math.isfinite(price) or price <= 0:
            return 0
        position = self._positions.get(intent.symbol)
        confirmed = position.quantity if position else 0
        pending = sum(max(0, o["requested"] - o["filled"])
            for p in self._relationship_plans.values() if p.symbol == intent.symbol
            for o in p.orders.values() if not o["terminal"] and o["action"] in {"ENTRY", "REENTRY", "ADD"})
        if pending:
            return 0
        requested = int(getattr(intent, "quantity", 1) or 0)
        if context["action"] == "ADD":
            if not self.is_relationship_add(intent):
                return 0
            if max_adds is not None and self._relationship_plans[context["relationship_id"]].add_count >= max_adds:
                return 0
            requested = min(requested, self.relationship_add_quantity(context["relationship_id"],
                price=price, warning=False, parent_valid=True, child_id=context["child_id"]))
        elif confirmed:
            return 0
        if incremental_value_cap is not None:
            requested = min(requested, max(0, int(incremental_value_cap // price)))
        if risk_cap is not None:
            stop = float(position.stop_loss_price if position else intent.stop_loss_price)
            if not math.isfinite(stop) or stop <= 0:
                return 0
            existing_risk = max(0.0, position.entry_price - stop) * confirmed if position else 0.0
            incremental_risk = max(0.0, price - stop)
            if risk_cap < existing_risk or incremental_risk <= 0:
                return 0
            requested = min(requested, int((risk_cap - existing_risk) // incremental_risk))
        return max(0, min(requested, quantity_cap - confirmed - pending,
                          int(value_cap // price) - confirmed - pending))

    def register_relationship_order(self, *, relationship_id: str, symbol: str, security_id: str,
                                    parent_id: str, child_id: str, order_id: str, quantity: int,
                                    stop: float, action: str = "ENTRY") -> bool:
        from src.strategies.ross_momentum.strategy_policy import POLICY_V2
        if quantity <= 0 or not all((relationship_id, security_id, parent_id, child_id, order_id)):
            return False
        plan = self._relationship_plans.get(relationship_id)
        if plan is None:
            if action not in {"ENTRY", "REENTRY"} or not math.isfinite(stop) or stop <= 0:
                return False
            plan = BullFlagMicroPlan(relationship_id, symbol, security_id, parent_id, order_id, stop)
            self._relationship_plans[relationship_id] = plan
        if (plan.symbol, plan.security_id, plan.parent_id) != (symbol, security_id, parent_id):
            return False
        if child_id in plan.consumed_children or order_id in plan.orders:
            return False
        if action == "ADD":
            if not plan.reconciled or plan.paused or plan.e0 is None or plan.add_count >= POLICY_V2.position_management.max_adds_per_position:
                return False
            plan.add_count += 1  # logical action, not each partial fill
        plan.consumed_children.append(child_id)
        plan.orders[order_id] = {"action": action, "requested": quantity, "filled": 0, "notional": 0.0, "terminal": False}
        self._save_relationship_state()  # reservation durable before dispatch
        return True

    def bind_recovered_protection(self, lifecycle) -> None:
        if not self._relationship_plans:
            return
        for plan in self._relationship_plans.values():
            position = self._positions.get(plan.symbol)
            if position is None or position.relationship_id != plan.relationship_id:
                continue
            matches = [trade for trade in lifecycle._trades.values()
                       if trade.symbol == plan.symbol and trade.filled_qty == position.quantity
                       and trade.stop is not None and (trade.stop.quantity == position.quantity or plan.pending_stop_resize)
                       and plan.protection_broker_order_id
                       and str(trade.stop.broker_order_id) == plan.protection_broker_order_id
                       and trade.stop.trigger_price >= plan.original_stop and trade.target is None]
            if len(matches) != 1:
                plan.paused = True
                continue
            trade = matches[0]
            trade.strategy_id = position.strategy_name
            trade.preserve_selected_protection = True
            trade.selected_stop_price = plan.original_stop
            trade.target_model = "BULL_FLAG_MICRO_2R_V1"
            plan.protection_trade_id = trade.trade_id
            position.reference_order_id = trade.trade_id
        self._save_relationship_state()

    def reconcile_broker_snapshot(self, *, positions: dict, open_orders: list,
                                  complete: bool, as_of: datetime, orders_as_of: datetime | None = None) -> None:
        """Consume an existing coherent broker snapshot; never perform broker I/O."""
        def read(item, key, default=None):
            return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)
        for plan in self._relationship_plans.values():
            observed = {}
            unknown = False
            for order in open_orders:
                if str(read(order, "symbol", "")).upper() != plan.symbol:
                    continue
                if str(read(order, "order_type", "")).upper() in {"STP", "STOP", "STOP_LIMIT"}:
                    continue
                metadata = read(order, "metadata", {})
                if not isinstance(metadata, dict):
                    unknown = True
                    continue
                identity = str(metadata.get("client_order_id") or metadata.get("order_ref") or read(order, "order_id", ""))
                remaining = metadata.get("remaining_quantity", metadata.get("remaining"))
                if (identity not in plan.orders or identity in observed
                        or not _valid_share_count(remaining, plan.orders[identity]["requested"])):
                    unknown = True
                    continue
                observed[identity] = int(remaining)
            broker = positions.get(plan.symbol)
            # Coercion can turn a bool or a fractional Decimal into an exact match.
            quantity = read(broker, "quantity") if broker is not None else 0
            con_id = read(broker, "con_id") if broker is not None else None
            same_security = broker is None or (type(con_id) is int and con_id > 0 and plan.security_id == f"conId:{con_id}")
            position = self._positions.get(plan.symbol)
            local_qty = position.quantity if position and position.relationship_id == plan.relationship_id else 0
            if (complete is True and not unknown and same_security
                    and _valid_share_count(quantity, local_qty) and quantity == local_qty):
                for order_id, order in plan.orders.items():
                    uncertain_at = order.get("submission_uncertain_at")
                    if uncertain_at and not order["terminal"] and order_id not in observed and orders_as_of is not None:
                        failed_at = datetime.fromisoformat(uncertain_at)
                        if as_of >= failed_at and orders_as_of >= failed_at:
                            order.update(terminal=True, status="RECONCILED_ABSENT", release_reservation=True)
                            self._pending_exit.discard(plan.symbol)
            self.reconcile_relationship(plan.relationship_id, confirmed_quantity=quantity,
                pending_orders=observed, complete=complete is True and not unknown and same_security)

    def reconcile_relationship(self, relationship_id: str, *, confirmed_quantity: int,
                               pending_orders: dict[str, int], complete: bool) -> bool:
        plan = self._relationship_plans[relationship_id]
        position = self._positions.get(plan.symbol)
        local_qty = position.quantity if position and position.relationship_id == relationship_id else 0
        expected_pending = {key: max(0, order["requested"] - order["filled"])
                            for key, order in plan.orders.items() if not order["terminal"] and order.get("close_role") != "PROTECTION"}
        plan.reconciled = bool(complete is True and not plan.pending_stop_resize and not plan.pending_stop_cancel
                               and _valid_share_count(confirmed_quantity, local_qty)
                               and isinstance(pending_orders, dict)
                               and all(key in expected_pending and _valid_share_count(value, expected_pending[key])
                                       for key, value in pending_orders.items())
                               and confirmed_quantity == local_qty and expected_pending == pending_orders)
        plan.freeze()
        self._save_relationship_state()
        return plan.reconciled

    def on_relationship_order_update(self, *, relationship_id: str, order_id: str,
                                     cumulative_quantity: int, average_price: float | None,
                                     terminal: bool, status: str) -> None:
        plan = self._relationship_plans[relationship_id]
        order = plan.orders[order_id]
        # A partial or malformed callback must never truncate to a whole-share
        # fill or release a working stop as an apparent zero-fill terminal.
        qty = cumulative_quantity
        if not _valid_share_count(qty, order["requested"]):
            plan.paused = True
            plan.reconciled = False
            self._save_relationship_state()
            return
        total = int(qty)
        if order["terminal"] and not terminal and 0 <= total <= order["filled"]:
            return  # late nonterminal snapshots cannot reopen confirmed terminal truth
        if total < order["filled"] or total > order["requested"]:
            plan.paused = True
            self._save_relationship_state()
            return
        delta = total - order["filled"]
        if order["terminal"] and not terminal:
            terminal = True  # late fill facts still count; terminal state is monotonic
            status = order.get("status", status)
        if delta:
            try:
                price = float(average_price) if type(average_price) in (float, int, Decimal) else math.nan
                notional = total * price if price > 0 else math.nan
                delta_price = (notional - order["notional"]) / delta
            except (ValueError, OverflowError):
                delta_price = math.nan
            if not math.isfinite(delta_price) or delta_price <= 0:
                plan.paused = True
                plan.reconciled = False
                self._save_relationship_state()
                return
            coordinated_milestone = bool(order_id == plan.milestone_order_id
                and order.get("close_role") == "REDUCTION"
                and (order.get("unit_amendment") or {}).get("coordination_profile")
                    == "RELATIONSHIP_ONE_SHARE_2R_SAME_ID_V1")
            reduction = order["action"] in {"REDUCE", "EXIT"}
            position = self.on_exec_details(symbol=plan.symbol, shares=-delta if reduction else delta,
                price=delta_price, exec_id=f"{relationship_id}:{order_id}:{total}",
                strategy_name="RossMomentumStrategyV1", setup_family="BULL_FLAG",
                stop_loss_price=plan.original_stop, reference_order_id=plan.initial_order_id,
                target_model="BULL_FLAG_MICRO_2R_V1",
                apply_partial_management=not bool(order.get("request", {}).get("relationship_context", {}).get("protective_stop_fill")))
            if position is not None:
                position.relationship_id = relationship_id
                position.reference_order_id = plan.protection_trade_id or plan.initial_order_id
                position.first_target_price = None  # only the frozen milestone owns profit-taking
                position.second_target_price = None
            order["filled"], order["notional"] = total, notional
            if order_id == plan.initial_order_id:
                plan.entry_quantity, plan.entry_notional = total, notional
            if order["action"] == "REDUCE" or coordinated_milestone:
                plan.milestone_filled += delta
                plan.milestone_consumed = plan.milestone_filled >= int(plan.milestone_quantity or 0)
        order["terminal"] = bool(terminal)
        order["status"] = status
        if order_id == plan.initial_order_id:
            plan.entry_terminal = bool(terminal)
        if terminal:
            self._pending_exit.discard(plan.symbol)
        elif order["action"] in {"REDUCE", "EXIT"}:
            self._pending_exit.add(plan.symbol)
        # Every changed order requires fresh reconciliation before exposure or milestone.
        plan.reconciled = False
        self._save_relationship_state()
        self.cancel_excess_milestone_orders(plan)

    def cancel_excess_milestone_orders(self, plan: BullFlagMicroPlan) -> None:
        """Cancel oversized retries after late fills; never presume cancellation filled."""
        if plan.milestone_quantity is None:
            return
        position = self._positions.get(plan.symbol)
        owned_quantity = position.quantity if position and position.relationship_id == plan.relationship_id else 0
        allowance = min(max(0, owned_quantity), max(0, plan.milestone_quantity - plan.milestone_filled))
        for order in plan.orders.values():
            if order["action"] != "REDUCE" or order["terminal"]:
                continue
            remaining = max(0, order["requested"] - order["filled"])
            if remaining <= allowance:
                allowance -= remaining
                continue
            if not order.get("request") and not order.get("broker_order_id"):
                order.update(terminal=True, status="SUPERSEDED_BEFORE_DISPATCH")
            elif order.get("broker_order_id") and not order.get("cancel_requested") and self._cancel_order_callback:
                order["cancel_requested"] = True
                self._save_relationship_state()
                try:
                    self._cancel_order_callback(broker_order_id=order["broker_order_id"])
                except Exception as exc:
                    order["cancel_requested"] = False
                    order["cancel_error"] = type(exc).__name__
            self._save_relationship_state()

    def relationship_add_quantity(self, relationship_id: str, *, price: float,
                                  warning: bool, parent_valid: bool, child_id: str) -> int:
        from src.strategies.ross_momentum.strategy_policy import POLICY_V2
        plan = self._relationship_plans[relationship_id]
        position = self._positions.get(plan.symbol)
        if (position is None or not plan.reconciled or plan.paused or plan.pending_stop_resize or plan.e0 is None or warning
                or not parent_valid or child_id in plan.consumed_children
                or plan.add_count >= POLICY_V2.position_management.max_adds_per_position
                or any(not order["terminal"] for order in plan.orders.values())
                or not math.isfinite(price) or price <= position.entry_price):
            return 0
        return position.quantity // 4  # zero is deliberately not promoted to one

    def _relationship_milestone(self, position: PositionState) -> TradeIntent | None:
        plan = self._relationship_plans[position.relationship_id]
        if (not plan.reconciled or plan.paused or plan.pending_stop_resize or plan.pending_stop_cancel
                or plan.milestone_price is None or plan.milestone_consumed
                or plan.final_exit_order_id):
            return None
        # A retained native one-share stop is working protection, not an
        # outstanding management action. The pre-existing one-share 2R path
        # already coordinates its aggregate stop outside plan.orders; admit
        # the exact equivalent selected-unit record without ignoring any other
        # live ENTRY/ADD/REDUCE/EXIT request or malformed protection record.
        working_orders = [(order_id, order) for order_id, order in plan.orders.items() if not order["terminal"]]
        unit_protection = bool(working_orders
                and type(position.quantity) is int
                and position.quantity == 1
                and len(working_orders) == 1
                and self._one_share_unit_protection(plan, working_orders[0][1]))
        if working_orders and not unit_protection:
            return None
        if position.current_price < plan.milestone_price:
            return None
        if plan.milestone_quantity is None:
            plan.milestone_quantity = 1 if position.quantity == 1 else position.quantity // 2
        remaining = min(position.quantity, plan.milestone_quantity - plan.milestone_filled)
        if remaining <= 0:
            plan.milestone_consumed = True
            self._save_relationship_state()
            return None
        if unit_protection:
            # Reuse the sole owned protective identity. Execution may convert
            # that exact STP to MKT, but must never submit a second SELL.
            action_id = working_orders[0][0]
            if plan.milestone_order_id not in {None, action_id}:
                return None
            plan.milestone_order_id = action_id
            self._pending_exit.add(position.symbol)
            self._save_relationship_state()
            return TradeIntent(symbol=position.symbol, direction="SELL", quantity=remaining,
                strategy_name=position.strategy_name, rationale="BULL_FLAG_MICRO_2R",
                reference_order_id=position.reference_order_id, exit_type="TARGET",
                relationship_id=plan.relationship_id, management_action_id=action_id)
        # A cancelled partial may resume only its unfilled balance, after reconciliation.
        attempt = sum(order["action"] == "REDUCE" for order in plan.orders.values())
        action_id = f"{plan.relationship_id}:2R:{attempt}"
        plan.milestone_order_id = action_id
        plan.orders[action_id] = {"action": "REDUCE", "requested": remaining, "filled": 0, "notional": 0.0, "terminal": False}
        self._pending_exit.add(position.symbol)
        self._save_relationship_state()
        return TradeIntent(symbol=position.symbol, direction="SELL", quantity=remaining,
            strategy_name=position.strategy_name, rationale="BULL_FLAG_MICRO_2R",
            reference_order_id=position.reference_order_id, exit_type="TARGET",
            relationship_id=plan.relationship_id, management_action_id=action_id)

    @staticmethod
    def _one_share_unit_protection(plan: BullFlagMicroPlan, order: dict) -> bool:
        from src.strategies.ross_momentum.strategy_policy import (
            RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE,
            RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE,
            selected_relationship_one_share_2r_profile,
        )

        original = plan.orders.get(plan.initial_order_id, {})
        request = original.get("request")
        request = request if isinstance(request, dict) else {}
        context = request.get("relationship_context")
        context = context if isinstance(context, dict) else {}
        child_request = order.get("request")
        child_request = child_request if isinstance(child_request, dict) else {}
        child_context = child_request.get("relationship_context")
        child_context = child_context if isinstance(child_context, dict) else {}
        trade_id = order.get("protection_trade_id")
        exact_initial = (
            type(original.get("owner_effect_version")) is int
            and original["owner_effect_version"] == 1
            and type(original.get("requested")) is int
            and original["requested"] == 1
            and type(original.get("filled")) is int
            and original["filled"] == 1
            and original.get("terminal") is True
            and str(original.get("status") or "").upper() == "FILLED"
            and original.get("unit_initial_protection_profile")
                == RELATIONSHIP_UNIT_INITIAL_PROTECTION_PROFILE
            and original.get("side") in {"LONG", "BUY"}
            and not any(key in original for key in (
                "quarantine", "cached_update_in_progress", "owner_effect_pending",
                "lifecycle_application_rejected", "unit_reconciliation_pending"))
            and type(original.get("decision_id")) is str and bool(original["decision_id"])
            and type(original.get("account")) is str and bool(original["account"])
            and type(original.get("unit_connection_epoch")) is int
            and type(original.get("unit_client_id")) is int
            and request.get("client_order_id") == plan.initial_order_id
            and request.get("symbol") == plan.symbol
            and request.get("direction") == "LONG"
            and request.get("selected_stop_units") is True
            and type(request.get("quantity")) is int
            and request["quantity"] == 1
            and original.get("action") == context.get("action")
            and context.get("action") in {"ENTRY", "REENTRY"}
            and context.get("relationship_id") == plan.relationship_id
            and context.get("parent_id") == plan.parent_id
            and context.get("security_id") == plan.security_id
            and selected_relationship_one_share_2r_profile(request)
                == RELATIONSHIP_ONE_SHARE_2R_COORDINATION_PROFILE
        )
        return bool(
            exact_initial
            and order.get("action") == "EXIT"
            and order.get("close_role") == "PROTECTION"
            and order.get("protection_parent_order_id") == plan.initial_order_id
            and type(trade_id) is str and trade_id
            and trade_id == plan.protection_trade_id
            and type(order.get("owner_effect_version")) is int
            and order["owner_effect_version"] == 1
            and type(order.get("requested")) is int and order["requested"] == 1
            and type(order.get("filled")) is int and order["filled"] == 0
            and order.get("terminal") is False
            and not any(key in order for key in (
                "quarantine", "cached_update_in_progress", "owner_effect_pending",
                "lifecycle_application_rejected", "submission_uncertain_at",
                "shutdown_cancel_sent", "unit_amendment", "stop_price_revision"))
            and str(order.get("status") or "").upper() in {"SUBMITTED", "PRESUBMITTED"}
            and type(order.get("broker_order_id")) is str
            and order["broker_order_id"].isdigit() and int(order["broker_order_id"]) > 0
            and order.get("account") == original.get("account")
            and order.get("mode") == original.get("mode") == "PAPER"
            and order.get("symbol") == original.get("symbol") == plan.symbol
            and order.get("side") == "SELL"
            and order.get("decision_id") == original.get("decision_id")
            and plan.orders.get(child_request.get("client_order_id")) is order
            and child_request.get("client_order_id") != plan.initial_order_id
            and child_request.get("symbol") == plan.symbol
            and child_request.get("direction") == "SELL"
            and type(child_request.get("quantity")) is int and child_request["quantity"] == 1
            and child_request.get("order_type") == "STP"
            and child_context == {
                "relationship_id": plan.relationship_id,
                "action": "EXIT",
                "protective_stop_fill": True,
            }
        )

    def on_exec_details(
        self, *, symbol: str, shares: int, price: float, exec_id: str | None,
        strategy_name: str | None = None, setup_family: str | None = None,
        stop_loss_price: float | None = None, take_profit_price: float | None = None,
        reference_order_id: str | None = None,
        target_model: str | None = None,
        apply_partial_management: bool = True,
    ) -> PositionState | None:
        normalized = str(symbol or "").upper()
        if not normalized or shares == 0 or price <= 0:
            return None
        if exec_id and exec_id in self._seen_exec_ids:
            return self._positions.get(normalized)
        if exec_id:
            self._seen_exec_ids.add(exec_id)

        position = self._positions.get(normalized)
        if position is None and shares > 0:
            now = datetime.now(timezone.utc)
            first_target, second_target, target_type = self._calculate_profit_targets(float(price))
            selected_stop = float(price) - self._trail_buffer
            if stop_loss_price is not None and "ROSS" in str(strategy_name or "").upper():
                selected_stop = float(stop_loss_price)
                first_target = take_profit_price
                second_target = None
                target_type = "SELECTED_PRICE" if take_profit_price is not None else "DESCRIPTIVE_ONLY"

            position = PositionState(
                symbol=normalized,
                entry_price=float(price),
                quantity=int(shares),
                entry_timestamp=now,
                highest_price_seen=float(price),
                lowest_price_seen=float(price),
                current_price=float(price),
                unrealized_pnl=0.0,
                holding_time_seconds=0,
                strategy_name=strategy_name or "ROSS_MOMENTUM",
                setup_family=setup_family or "UNKNOWN",
                entry_reason="EXECUTION_FILL",
                stop_loss_price=selected_stop,
                break_even_price=float(price),
                last_trail_price=selected_stop,
                first_target_price=first_target,
                second_target_price=second_target,
                target_type=target_type,
                exit_stage="NONE",
                reference_order_id=reference_order_id or exec_id,
                partial_taken=False,
                target_model=target_model,
            )
            self._positions[normalized] = position
            self._pending_exit.discard(normalized)
            print(f"[POSITION][OPEN] symbol={normalized} qty={position.quantity} entry={position.entry_price:.4f}")
            return position

        if position is None:
            return None

        if shares > 0:
            total_cost = (position.entry_price * position.quantity) + (float(price) * int(shares))
            position.quantity += int(shares)
            position.entry_price = total_cost / max(position.quantity, 1)
            position.highest_price_seen = max(position.highest_price_seen, float(price))
            position.lowest_price_seen = min(position.lowest_price_seen, float(price))
            position.break_even_price = position.entry_price
        else:
            reduce_qty = min(position.quantity, abs(int(shares)))
            position.quantity -= reduce_qty
            self._pending_exit.discard(normalized)
            if position.quantity <= 0:
                del self._positions[normalized]
                self._pending_exit.discard(normalized)
                print(f"[POSITION][CLOSED] symbol={normalized}")
                return None
            position.current_price = float(price)
            if apply_partial_management:
                position.partial_taken = True
                self._apply_authorized_stop_update(
                    position,
                    proposed_stop_price=max(position.stop_loss_price, position.break_even_price),
                    reason="confirmed_partial_break_even",
                )
            position.exit_stage = "PARTIAL"
            print(f"[POSITION][PARTIAL_EXIT] symbol={normalized} qty_remaining={position.quantity}")

        position.current_price = float(price)
        position.unrealized_pnl = (position.current_price - position.entry_price) * position.quantity
        position.holding_time_seconds = int((datetime.now(timezone.utc) - position.entry_timestamp).total_seconds())
        print(
            "[POSITION][UPDATE] "
            f"symbol={normalized} qty={position.quantity} px={position.current_price:.4f} "
            f"u_pnl={position.unrealized_pnl:.4f} hold_s={position.holding_time_seconds}"
        )
        return position

    def _evaluate_selected_completed_exit(self, order, bars, *, observed_at, session_plan, profit=False, entry_fill_price=None, micro_cost=False, revision_proof=False, micro_tighten=False, bull_tighten=False):
        """Pure occurrence-bound rule; execution owns the durable dispatch latch."""
        if micro_tighten and bull_tighten:
            return None
        tightening = micro_tighten or bull_tighten
        if tightening:
            from src.strategies.ross_momentum.strategy_policy import selected_first_original_stop_retention_profile
            if selected_first_original_stop_retention_profile(order.get("request", {})):
                return None
        from datetime import timedelta
        from src.strategies.common.candles.candle_types import Candle
        from src.strategies.common.triggers.trigger_abcd_continuation import abcd_candle_rejection
        from src.strategies.ross_momentum.patterns.pattern_inputs import normalize_timestamp_utc, _timeframe_provenance
        from src.strategies.ross_momentum.policy.pattern_input_policy import PatternInputPolicy
        from src.strategies.ross_momentum.strategy_policy import selected_completed_failure_profile, PMH_COMPLETED_BAR_FAILURE_PROFILE
        request = order.get("request", {})
        profile = selected_completed_failure_profile(request)
        from src.strategies.ross_momentum.strategy_policy import (selected_owned_profit_profile, owned_selected_profit_basis,
            selected_relationship_unit_profit_profile)
        basis = owned_selected_profit_basis(order, entry_fill_price) if profit else None
        if profit and basis is None:
            return None
        from src.strategies.ross_momentum.strategy_policy import (standalone_micro_cost_failure_basis,
            selected_micro_cost_failure_profile)
        cost_basis = standalone_micro_cost_failure_basis(order, entry_fill_price) if micro_cost else None
        if micro_cost and cost_basis is None:
            return None
        tightening_basis = None
        if tightening:
            from src.strategies.ross_momentum.strategy_policy import (standalone_cost_tightening_basis,
                selected_micro_cost_tightening_profile, selected_bull_cost_tightening_profile)
            selector = selected_micro_cost_tightening_profile if micro_tighten else selected_bull_cost_tightening_profile
            tightening_basis = standalone_cost_tightening_basis(order, entry_fill_price) if selector(request) else None
            if not tightening_basis:
                return None
        failure_profile = profile
        if micro_cost:
            profile = selected_micro_cost_failure_profile(request)
        if profit:
            profile = selected_owned_profit_profile(request)
        if revision_proof:
            from src.strategies.ross_momentum.strategy_policy import selected_unit_management_profile
            profile = "STOP_REVISION_PREREQUISITE" if selected_unit_management_profile(request) else None
        if tightening:
            from src.strategies.ross_momentum.strategy_policy import selected_cost_tightening_profile
            profile = selected_cost_tightening_profile(request)
        metadata = request.get("setup_metadata") or {}
        stream = metadata.get("execution_stream") or {}
        timeframe = stream.get("execution_trigger_timeframe")
        seconds = {"10s": 10, "1m": 60}.get(timeframe)
        if (not profile or order.get("pmh_management_expired")
                or (request.get("relationship_context") and not (revision_proof or (profit and selected_relationship_unit_profit_profile(request))))
                or request.get("take_profit_price") is not None or not seconds
                or not request.get("management_session_plan") or request["management_session_plan"] != session_plan
                or order.get("terminal") is not True
                or (order.get("protection_confirmed") is not True
                    and order.get("unit_close_coverage_confirmed") is not True)
                or type(metadata.get("canonical_result_index")) is not int
                or metadata["canonical_result_index"] < 0
                or not metadata.get("source_metadata") or not order.get("last_accounted_entry_fill_at")):
            return None
        try:
            from src.utils.time_utils import to_ny_time
            stamp = datetime.fromisoformat(order["last_accounted_entry_fill_at"])
            origin = datetime.fromisoformat(stream["observed_at_utc"])
            if (origin.tzinfo is None or origin > stamp
                    or to_ny_time(origin).date() != to_ny_time(observed_at).date()):
                return None
            if micro_cost or tightening:
                partial_stamp = datetime.fromisoformat((tightening_basis if tightening else cost_basis)[2])
                if partial_stamp < stamp or partial_stamp > observed_at:
                    return None
                stamp = partial_stamp
            level = metadata["trigger_level"]
            if (stamp.tzinfo is None or observed_at.tzinfo is None or stamp > observed_at
                    or isinstance(level, bool) or not math.isfinite(level) or level <= 0
                    or (failure_profile == PMH_COMPLETED_BAR_FAILURE_PROFILE and level != request.get("invalidation_level"))
                    or (failure_profile != PMH_COMPLETED_BAR_FAILURE_PROFILE
                        and metadata.get("invalidation_level") != request.get("invalidation_level"))
                    or metadata.get("stop_level") != request.get("stop_loss_price")):
                return None
            normalized = []
            for bar in bars:
                values = [getattr(bar, key, None) for key in ("open", "high", "low", "close", "volume")]
                if any(isinstance(v, bool) for v in values):
                    return None
                raw_stamp = getattr(bar, "timestamp", None) or getattr(bar, "date", None)
                parsed_stamp = datetime.fromisoformat(raw_stamp) if isinstance(raw_stamp, str) else raw_stamp
                if not isinstance(parsed_stamp, datetime) or parsed_stamp.tzinfo is None:
                    return None
                normalized.append(Candle(*[float(v) for v in values], timestamp=normalize_timestamp_utc(raw_stamp)))
            if abcd_candle_rejection(normalized, observed_at_utc=observed_at, require_clock=True):
                return None
            # Increasing timestamps can still describe overlapping retained
            # bars. Reject the entire ambiguous stream before choosing a close.
            interval = timedelta(seconds=seconds)
            if any(current.timestamp - previous.timestamp < interval
                   for previous, current in zip(normalized, normalized[1:])):
                return None
            for bar in normalized:
                if bar.timestamp < stamp or bar.timestamp + interval > observed_at:
                    continue
                if _timeframe_provenance([bar], timeframe, PatternInputPolicy.from_policy_v2(),
                        symbol=order["symbol"], now_utc=observed_at) != "PRESENT":
                    continue
                qualifies = (bar.close > tightening_basis[0]) if tightening else revision_proof or (bar.close >= basis[2] if profit else
                    bar.close < cost_basis[0] if micro_cost else bar.close < level)
                if qualifies:
                    return ({"entry_fill_price": basis[0], "original_stop": basis[1], "milestone": basis[2]} if profit else
                        {"entry_fill_price": cost_basis[0], "original_stop": cost_basis[1],
                            "last_accounted_profit_fill_at": cost_basis[2]} if micro_cost else {"entry_fill_price": tightening_basis[0], "original_stop": tightening_basis[1],
                            "last_accounted_profit_fill_at": tightening_basis[2]} if tightening else {}) | {"profile": profile,
                        "bar_start": bar.timestamp.isoformat(), "close": bar.close,
                        ("selected_pmh" if profile == PMH_COMPLETED_BAR_FAILURE_PROFILE else "selected_entry"): level, "occurrence": metadata, "session_plan": session_plan}
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            return None
        return None

    def evaluate_selected_completed_failure(self, order, bars, *, observed_at, session_plan):
        return self._evaluate_selected_completed_exit(order, bars, observed_at=observed_at, session_plan=session_plan)

    def evaluate_selected_completed_profit(self, order, bars, *, observed_at, session_plan, entry_fill_price):
        return self._evaluate_selected_completed_exit(order, bars, observed_at=observed_at,
            session_plan=session_plan, profit=True, entry_fill_price=entry_fill_price)

    def inspect_stop_revision_prerequisite(self, order, bars, *, observed_at, session_plan):
        """Pure fresh-bar/binding inspection; NOT a strategy/repricing policy.

        No Core dispatcher calls this. A later adopter must choose its own price
        and trigger; prerequisite proofs supply an explicit synthetic proposal.
        """
        return self._evaluate_selected_completed_exit(order, bars, observed_at=observed_at,
            session_plan=session_plan, revision_proof=True)

    def evaluate_selected_micro_cost_failure(self, order, bars, *, observed_at, session_plan, entry_fill_price):
        return self._evaluate_selected_completed_exit(order, bars, observed_at=observed_at,
            session_plan=session_plan, micro_cost=True, entry_fill_price=entry_fill_price)

    def evaluate_selected_micro_cost_tightening(self, order, bars, *, observed_at, session_plan, entry_fill_price):
        # Family failure then PR1207 cost failure retain priority, even when a
        # recovered quote would hold the latter; never race a newer repricing.
        if (self.evaluate_selected_completed_failure(order,bars,observed_at=observed_at,session_plan=session_plan)
                or self.evaluate_selected_micro_cost_failure(order,bars,observed_at=observed_at,
                    session_plan=session_plan,entry_fill_price=entry_fill_price)):
            return None
        return self._evaluate_selected_completed_exit(order,bars,observed_at=observed_at,
            session_plan=session_plan,entry_fill_price=entry_fill_price,micro_tighten=True)

    def evaluate_selected_bull_cost_tightening(self, order, bars, *, observed_at, session_plan, entry_fill_price):
        # Bull structural failure stays first; Micro cost failure is NOT Bull policy.
        if self.evaluate_selected_completed_failure(order,bars,observed_at=observed_at,session_plan=session_plan):
            return None
        return self._evaluate_selected_completed_exit(order,bars,observed_at=observed_at,
            session_plan=session_plan,entry_fill_price=entry_fill_price,bull_tighten=True)

    # Compatibility entry point; one implementation and explicit policy scope.
    evaluate_pmh_completed_failure = evaluate_selected_completed_failure

    def evaluate_cycle(self, market_state: dict[str, dict]) -> list[TradeIntent]:
        intents: list[TradeIntent] = []
        for symbol in sorted(self._positions.keys()):
            position = self._positions[symbol]
            state = market_state.get(symbol)
            if not state:
                print(f"[ROSS][EXIT_INTELLIGENCE][SKIP] symbol={position.symbol} reason=MISSING_INTRADAY_CANDLES")
                continue
            print(
                "[ROSS][EXIT_INTELLIGENCE][EVAL] "
                f"symbol={position.symbol} qty={position.quantity} avg_price={position.entry_price:.4f}"
            )

            price = self._resolve_price(symbol, state)
            if price is None or price <= 0:
                price = float(position.current_price)

            self._update_position_cycle(position, state, price)
            print(
                "[POSITION][UPDATE] "
                f"symbol={symbol} px={position.current_price:.4f} high={position.highest_price_seen:.4f} "
                f"stop={position.stop_loss_price:.4f} stage={position.exit_stage} "
                f"target1={position.first_target_price} target2={position.second_target_price} "
                f"target_type={position.target_type}"
            )

            if symbol in self._pending_exit and not position.relationship_id:
                continue

            intent = self._evaluate_exit_rules(position, state)
            if intent is not None:
                intents.append(intent)

        return intents

    def bind_recovered_native_position(
        self,
        *,
        symbol: str,
        quantity: int,
        entry_price: float,
        entry_timestamp: str,
        strategy_name: str,
        setup_family: str,
        stop_loss_price: float,
        take_profit_price: float | None,
        target_model: str | None,
        reference_order_id: str,
        execution_ids: tuple[str, ...],
    ) -> PositionState:
        """Bind one already-accounted standalone position after exact broker recovery."""
        normalized = str(symbol or "").upper()
        opened_at = datetime.fromisoformat(entry_timestamp)
        identifiers = tuple(execution_ids)
        if (not normalized or type(quantity) is not int or quantity != 1
                or not math.isfinite(float(entry_price)) or float(entry_price) <= 0
                or not math.isfinite(float(stop_loss_price))
                or not 0 < float(stop_loss_price) < float(entry_price)
                or opened_at.tzinfo is None or opened_at.utcoffset() is None
                or not isinstance(strategy_name, str) or "ROSS" not in strategy_name.upper()
                or setup_family != "ABCD"
                or not isinstance(reference_order_id, str) or not reference_order_id
                or any(not isinstance(item, str) or not item for item in identifiers)
                or len(identifiers) != len(set(identifiers))
                or self._positions or self._pending_exit or self._relationship_plans
                or self._parents or self._seen_exec_ids.intersection(identifiers)):
            raise RuntimeError("NATIVE_ORDER_RESTART_RECONCILIATION_REQUIRED")
        position = PositionState(
            symbol=normalized,
            entry_price=float(entry_price),
            quantity=quantity,
            entry_timestamp=opened_at,
            highest_price_seen=float(entry_price),
            lowest_price_seen=float(entry_price),
            current_price=float(entry_price),
            unrealized_pnl=0.0,
            holding_time_seconds=max(
                0, int((datetime.now(timezone.utc) - opened_at).total_seconds())),
            strategy_name=strategy_name,
            setup_family=setup_family,
            entry_reason="STARTUP_NATIVE_RECONCILIATION",
            stop_loss_price=float(stop_loss_price),
            break_even_price=float(entry_price),
            last_trail_price=float(stop_loss_price),
            first_target_price=(
                float(take_profit_price) if take_profit_price is not None else None),
            second_target_price=None,
            target_type=(
                "SELECTED_PRICE" if take_profit_price is not None else "DESCRIPTIVE_ONLY"),
            exit_stage="NONE",
            reference_order_id=reference_order_id,
            partial_taken=False,
            target_model=target_model,
        )
        self._positions[normalized] = position
        self._seen_exec_ids.update(identifiers)
        return position

    def snapshot_positions(self) -> dict[str, PositionState]:
        return dict(self._positions)

    def _update_position_cycle(self, position: PositionState, state: dict, price: float) -> None:
        position.current_price = float(price)
        position.highest_price_seen = max(position.highest_price_seen, price)
        position.lowest_price_seen = min(position.lowest_price_seen, price)
        position.unrealized_pnl = (position.current_price - position.entry_price) * position.quantity
        position.holding_time_seconds = int((datetime.now(timezone.utc) - position.entry_timestamp).total_seconds())

        pullback_low = float(state.get("last_pullback_low", position.last_trail_price) or position.last_trail_price)
        candle_low = float(state.get("recent_candle_low", pullback_low) or pullback_low)
        candidate_trail = max(position.stop_loss_price, min(pullback_low, candle_low) - float(state.get("trail_buffer", self._trail_buffer) or self._trail_buffer))
        if position.current_price >= position.highest_price_seen:
            position.last_trail_price = max(position.last_trail_price, candidate_trail)
            if position.partial_taken:
                self._apply_authorized_stop_update(
                    position,
                    proposed_stop_price=max(position.stop_loss_price, position.break_even_price, position.last_trail_price),
                    reason="cycle_partial_trail",
                )
            else:
                self._apply_authorized_stop_update(
                    position,
                    proposed_stop_price=max(position.stop_loss_price, position.last_trail_price),
                    reason="cycle_trail",
                )

    def _evaluate_exit_rules(self, position: PositionState, state: dict) -> TradeIntent | None:
        if position.relationship_id:
            plan = self._relationship_plans.get(position.relationship_id)
            final_order_id = getattr(plan, "final_exit_order_id", None)
            if final_order_id:
                reason = getattr(plan, "final_exit_reason", None)
                child = plan.orders.get(final_order_id) if isinstance(getattr(plan, "orders", None), dict) else None
                from src.strategies.ross_momentum.strategy_policy import (
                    RELATIONSHIP_ONE_SHARE_EXIT_REASONS,
                )
                if (
                    reason in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
                    and reason != "TARGET_HIT"
                    and isinstance(child, dict)
                    and self._one_share_unit_protection(plan, child)
                ):
                    return self._emit_exit_intent(
                        position,
                        qty=1,
                        rationale=reason,
                        exit_type=self._exit_type_from_reason(reason),
                        stage="FINAL",
                    )
                return None
        if not self._exit_intelligence_enabled:
            print(f"[EXIT][SKIP] symbol={position.symbol} action=DISABLED reason=EXIT_INTELLIGENCE_DISABLED")
            return None
        decision = self._exit_intelligence.evaluate(
            trade=position,
            current_price=float(position.current_price),
            current_volume=state.get("current_volume"),
            time_in_trade_sec=float(position.holding_time_seconds),
            market_state=state,
        )
        print(
            "[ROSS][EXIT_DECISION] "
            f"symbol={position.symbol} action={decision.action} reason={decision.reason} "
            f"price={position.current_price:.4f} hold_s={position.holding_time_seconds}"
        )
        if decision.should_exit:
            print(f"[ROSS][EXIT_SIGNAL] symbol={position.symbol} reason={decision.reason}")
        intent = self._apply_exit_decision(position, decision)
        if intent is None and position.relationship_id:
            return self._relationship_milestone(position)
        return intent

    def _apply_exit_decision(self, position: PositionState, decision: ExitDecision) -> TradeIntent | None:
        action = str(decision.action or "HOLD").upper()
        if action == "HOLD":
            return None
        if action == "EXIT_MARKET":
            return self._emit_exit_intent(
                position,
                qty=position.quantity,
                rationale=decision.reason,
                exit_type=self._exit_type_from_reason(decision.reason),
                stage="FINAL",
            )
        if action == "SCALE_OUT":
            requested_qty = int(decision.scale_quantity or max(1, position.quantity // 2))
            max_partial_qty = max(1, position.quantity - 1) if position.quantity > 1 else 1
            qty = min(max(requested_qty, 1), max_partial_qty)
            if qty >= position.quantity:
                return self._emit_exit_intent(
                    position,
                    qty=position.quantity,
                    rationale=decision.reason,
                    exit_type=self._exit_type_from_reason(decision.reason),
                    stage="FINAL",
                )
            return self._emit_exit_intent(
                position,
                qty=qty,
                rationale=decision.reason,
                exit_type=self._exit_type_from_reason(decision.reason),
                stage="PARTIAL",
            )
        if action == "MOVE_STOP":
            if decision.new_stop_price is None:
                print(f"[EXIT][SKIP] symbol={position.symbol} action=MOVE_STOP reason=MISSING_NEW_STOP")
                return None
            candidate = float(decision.new_stop_price)
            if candidate <= position.stop_loss_price:
                print(
                    f"[EXIT][SKIP] symbol={position.symbol} action=MOVE_STOP "
                    f"reason=NON_PROTECTIVE candidate={candidate:.4f} current={position.stop_loss_price:.4f}"
                )
                return None
            if not self._apply_authorized_stop_update(
                position,
                proposed_stop_price=candidate,
                reason="exit_decision_move_stop",
            ):
                return None
            print(f"[EXIT][EXECUTE] symbol={position.symbol} action=MOVE_STOP stop={position.stop_loss_price:.4f} reason={decision.reason}")
            return None
        if action == "ACTIVATE_TRAILING":
            if position.trailing_active:
                print(f"[EXIT][SKIP] symbol={position.symbol} action=ACTIVATE_TRAILING reason=ALREADY_ACTIVE")
                return None
            position.trailing_active = True
            print(f"[EXIT][EXECUTE] symbol={position.symbol} action=ACTIVATE_TRAILING reason={decision.reason}")
            return None
        print(f"[EXIT][SKIP] symbol={position.symbol} action={action} reason=UNSUPPORTED_ACTION")
        return None

    def _apply_authorized_stop_update(
        self,
        position: PositionState,
        *,
        proposed_stop_price: float,
        reason: str,
    ) -> bool:
        decision = self.trailing_stop_authority.evaluate_update(
            symbol=position.symbol,
            side="LONG",
            current_stop_price=position.stop_loss_price,
            proposed_stop_price=proposed_stop_price,
            quantity=int(position.quantity),
            live_position_quantity=int(position.quantity),
            has_active_stop=float(position.stop_loss_price or 0.0) > 0.0,
            recovery_complete=True,
            run_mode="SIM",
            trigger_price=position.current_price,
            reference_price=position.highest_price_seen,
            source=f"trade_management:{reason}",
        )
        print(
            "[TRAILING_STOP][DECISION] "
            f"symbol={decision.symbol} status={decision.status.value} reason={decision.reason}"
        )
        if decision.approved:
            if self._stop_update_callback is not None:
                try:
                    installed = self._stop_update_callback(
                        trade_id=position.reference_order_id,
                        requested_by_strategy=position.strategy_name,
                        new_stop_price=float(decision.proposed_stop_price),
                    )
                except Exception as exc:
                    print(f"[TRAILING_STOP][BLOCKED] symbol={position.symbol} reason=protection_update_failed:{type(exc).__name__}")
                    return False
                if not installed.get("allowed"):
                    return False
            position.stop_loss_price = float(decision.proposed_stop_price)
            print(f"[TRAILING_STOP][MODIFY] symbol={position.symbol} stop={position.stop_loss_price:.4f} reason={reason}")
            return True
        if decision.status == TrailingStopDecisionStatus.NO_ACTION:
            print(f"[TRAILING_STOP][BLOCKED] symbol={position.symbol} reason={decision.reason}")
        else:
            stage = "BLOCKED" if decision.status == TrailingStopDecisionStatus.BLOCKED else "REJECT"
            print(f"[TRAILING_STOP][{stage}] symbol={position.symbol} reason={decision.reason}")
        return False

    def _resolve_price(self, symbol: str, state: dict) -> float | None:
        raw = state.get("current_price")
        if raw is not None:
            return float(raw)
        if self._price_lookup is None:
            return None
        return float(self._price_lookup(symbol))

    def _emit_exit_intent(self, position: PositionState, *, qty: int, rationale: str, exit_type: str, stage: str) -> TradeIntent:
        context = None
        action_id = None
        if position.relationship_id:
            from src.strategies.ross_momentum.strategy_policy import (
                RELATIONSHIP_ONE_SHARE_EXIT_REASONS,
            )
            plan = self._relationship_plans[position.relationship_id]
            pending = [(order_id, order) for order_id, order in plan.orders.items()
                       if not order["terminal"]]
            unit_protection = bool(
                len(pending) == 1
                and type(position.quantity) is int
                and position.quantity == 1
                and type(qty) is int
                and qty == 1
                and rationale in RELATIONSHIP_ONE_SHARE_EXIT_REASONS
                and rationale != "TARGET_HIT"  # Frozen relationship 2R remains the profit owner.
                and plan.milestone_price is not None
                and self._one_share_unit_protection(plan, pending[0][1])
            )
            if (unit_protection and plan.reconciled and not plan.paused
                    and not plan.pending_stop_resize and not plan.pending_stop_cancel):
                # The exit trigger remains owned by this manager. Transport
                # reuses the already-working protective child so a failure
                # exit cannot overlap it with a second SELL.
                action_id = pending[0][0]
                if ((plan.final_exit_order_id, plan.final_exit_reason)
                        not in ((None, None), (action_id, rationale))):
                    return None
                plan.final_exit_order_id = action_id
                plan.final_exit_reason = rationale
                context = plan.relationship_id
            elif pending:
                # A failure exit may preempt profit-taking, but cancellation is
                # not a fill/terminal acknowledgement. Wait for callback facts.
                for _, order in pending:
                    if order["action"] != "EXIT" and not order.get("cancel_requested") and order.get("broker_order_id") and self._cancel_order_callback:
                        order["cancel_requested"] = True
                        self._save_relationship_state()
                        try:
                            self._cancel_order_callback(broker_order_id=order["broker_order_id"])
                        except Exception as exc:
                            # Cancel is idempotent, but dispatch failure is not
                            # terminal proof. Keep the reservation and retry later.
                            order["cancel_requested"] = False
                            order["cancel_error"] = type(exc).__name__
                            self._save_relationship_state()
                return None
            if not plan.reconciled or plan.paused or plan.pending_stop_resize or plan.pending_stop_cancel:
                return None
            if action_id is None:
                action_id = f"{plan.relationship_id}:exit:{len(plan.orders)}"
                plan.orders[action_id] = {"action": "EXIT", "requested": qty, "filled": 0, "notional": 0.0, "terminal": False}
                context = plan.relationship_id
        self._pending_exit.add(position.symbol)
        position.exit_stage = stage
        if context:
            self._save_relationship_state()
        self._log_exit_reason(position.symbol, rationale, qty)
        print(f"[EXIT][INTENT] symbol={position.symbol} qty={qty} rationale={rationale} type={exit_type}")
        return TradeIntent(
            symbol=position.symbol,
            direction="SELL",
            quantity=int(qty),
            strategy_name="ROSS_MOMENTUM",
            rationale=rationale,
            reference_order_id=position.reference_order_id,
            relationship_id=context, management_action_id=action_id,
            exit_type=exit_type,
            action="EXIT",
            reason=rationale,
        )

    @staticmethod
    def _calculate_profit_targets(entry_price: float) -> tuple[float, float, str]:
        return TakeProfitAuthority.fixed_staged_targets(entry_price=entry_price, side="LONG")

    @staticmethod
    def _exit_type_from_reason(rationale: str) -> str:
        mapping = {
            "STOP_LOSS_HIT": "STOP",
            "STOP_LOSS_BREAK": "STOP",
            "TARGET_HIT": "TARGET",
            "NO_IMMEDIATE_FOLLOW_THROUGH": "FAST_FAILURE",
            "STALL_AT_LEVEL": "WEAKNESS",
            "MOMENTUM_WEAKNESS": "WEAKNESS",
            "VOLUME_REVERSAL": "WEAKNESS",
            "MACD_INVALID": "WEAKNESS",
            "TRAILING_STOP_BROKEN": "TRAIL",
            "MAX_HOLD_TIME_EXCEEDED": "TIME",
            "TIME_STOP": "TIME",
        }
        return mapping.get(rationale, "RULE")

    @staticmethod
    def _log_exit_reason(symbol: str, rationale: str, qty: int) -> None:
        tag_map = {
            "TARGET_HIT": "TARGET_HIT",
            "NO_IMMEDIATE_FOLLOW_THROUGH": "FAST_FAILURE",
            "STALL_AT_LEVEL": "STALL",
            "MOMENTUM_WEAKNESS": "WEAKNESS",
            "STOP_LOSS_HIT": "STOP",
            "STOP_LOSS_BREAK": "STOP",
            "VOLUME_REVERSAL": "WEAKNESS",
            "MACD_INVALID": "WEAKNESS",
            "TIME_STOP": "TIME_STOP",
        }
        tag = tag_map.get(rationale)
        if tag:
            print(f"[EXIT][{tag}] symbol={symbol} qty={qty} rationale={rationale}")
