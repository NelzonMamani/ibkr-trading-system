"""Capital allocation governance utilities (not wired)."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from math import isfinite, nextafter

from .reason_codes import ReasonCode


@dataclass(frozen=True)
class AllocationConfig:
    strategy_id: str
    allocation_pct: float
    max_allocation_usd: float | None = None
    enabled: bool = True


@dataclass(frozen=True)
class AllocationResult:
    strategy_id: str
    enabled: bool
    budget_usd: float
    reason_codes: list[str] = field(default_factory=list)


def _finite_budget(value: float, name: str) -> float:
    try:
        finite = not isinstance(value, bool) and isfinite(value)
    except (TypeError, OverflowError, ValueError):
        finite = False
    if not finite:
        raise ValueError(f"{name} must be a finite number")
    return value


def compute_global_risk_budget(
    account_equity: float,
    global_max_risk_pct: float | None = None,
    global_max_risk_usd: float | None = None,
) -> float:
    if global_max_risk_usd is not None:
        return max(_finite_budget(global_max_risk_usd, "Global USD cap"), 0.0)
    if global_max_risk_pct is None:
        raise ValueError("Must supply global_max_risk_pct or global_max_risk_usd")
    equity = _finite_budget(account_equity, "Account equity")
    percentage = _finite_budget(global_max_risk_pct, "Global percentage cap")
    if equity <= 0.0 or percentage <= 0.0:
        return 0.0
    return _finite_budget(equity * percentage, "Computed global budget")


def allocate(
    global_budget_usd: float,
    configs: list[AllocationConfig],
) -> list[AllocationResult]:
    _finite_budget(global_budget_usd, "Global allocation budget")
    results: list[AllocationResult] = []
    strategy_ids: set[str] = set()
    for config in configs:
        strategy_id = config.strategy_id
        if not isinstance(strategy_id, str) or not strategy_id or strategy_id.strip() != strategy_id:
            raise ValueError("Strategy ID must be a nonempty, unpadded string")
        if strategy_id in strategy_ids:
            raise ValueError(f"Duplicate strategy ID: {strategy_id}")
        if type(config.enabled) is not bool:
            raise ValueError(f"Allocation for {strategy_id} enabled must be a boolean")
        strategy_ids.add(strategy_id)
    ordered_configs = sorted(configs, key=lambda entry: entry.strategy_id)
    if global_budget_usd <= 0.0:
        for config in ordered_configs:
            if not config.enabled:
                results.append(
                    AllocationResult(
                        strategy_id=config.strategy_id,
                        enabled=False,
                        budget_usd=0.0,
                        reason_codes=[ReasonCode.ALLOCATION_DISABLED.value],
                    )
                )
            else:
                results.append(
                    AllocationResult(
                        strategy_id=config.strategy_id,
                        enabled=True,
                        budget_usd=0.0,
                        reason_codes=[ReasonCode.ALLOCATION_EXHAUSTED.value],
                    )
                )
        return results

    preliminary: list[AllocationResult] = []
    for config in ordered_configs:
        if not config.enabled:
            preliminary.append(
                AllocationResult(
                    strategy_id=config.strategy_id,
                    enabled=False,
                    budget_usd=0.0,
                    reason_codes=[ReasonCode.ALLOCATION_DISABLED.value],
                )
            )
            continue

        label = f"Allocation for {config.strategy_id}"
        percentage = _finite_budget(config.allocation_pct, f"{label} percentage")
        budget = max(global_budget_usd * percentage, 0.0)
        if config.max_allocation_usd is not None:
            cap = _finite_budget(config.max_allocation_usd, f"{label} USD cap")
            budget = min(budget, max(cap, 0.0))
        _finite_budget(budget, f"{label} computed budget")

        preliminary.append(
            AllocationResult(
                strategy_id=config.strategy_id,
                enabled=True,
                budget_usd=budget,
            )
        )

    total_allocated = sum(Fraction(result.budget_usd) for result in preliminary)
    _finite_budget(total_allocated, "Total requested allocation")
    if total_allocated <= global_budget_usd:
        return preliminary

    scaling_ratio = Fraction(global_budget_usd) / total_allocated
    for result in preliminary:
        if not result.enabled:
            results.append(result)
            continue

        proportional_budget = Fraction(result.budget_usd) * scaling_ratio
        scaled_budget = float(proportional_budget)
        if scaled_budget > proportional_budget:
            # Round down so the exported budgets cannot exceed the fixed cap.
            scaled_budget = nextafter(scaled_budget, 0.0)
        reason_codes = list(result.reason_codes)
        if scaled_budget == 0.0:
            reason_codes.append(ReasonCode.ALLOCATION_EXHAUSTED.value)
        results.append(
            AllocationResult(
                strategy_id=result.strategy_id,
                enabled=True,
                budget_usd=scaled_budget,
                reason_codes=reason_codes,
            )
        )

    return results
