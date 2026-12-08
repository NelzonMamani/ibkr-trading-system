from fractions import Fraction

import pytest

from src.strategy_portfolio.allocation import (
    AllocationConfig,
    allocate,
    compute_global_risk_budget,
)
from src.strategy_portfolio.reason_codes import ReasonCode


def test_compute_global_risk_budget_pct():
    assert compute_global_risk_budget(1000.0, global_max_risk_pct=0.1) == 100.0


def test_compute_global_risk_budget_usd():
    assert compute_global_risk_budget(1000.0, global_max_risk_usd=50.0) == 50.0


@pytest.mark.parametrize(("equity", "risk_pct"), [(-1000.0, 0.1), (1000.0, -0.1), (-1000.0, -0.1)])
def test_negative_equity_or_percentage_cannot_create_a_positive_budget(equity, risk_pct):
    assert compute_global_risk_budget(equity, global_max_risk_pct=risk_pct) == 0.0


def test_compute_global_risk_budget_requires_input():
    with pytest.raises(ValueError):
        compute_global_risk_budget(1000.0)


def test_allocate_with_caps_and_disabled():
    configs = [
        AllocationConfig(strategy_id="alpha", allocation_pct=0.5, max_allocation_usd=40.0),
        AllocationConfig(strategy_id="beta", allocation_pct=0.5, enabled=False),
    ]
    results = allocate(100.0, configs)
    assert results[0].budget_usd == 40.0
    assert results[0].enabled is True
    assert results[1].budget_usd == 0.0
    assert results[1].reason_codes == [ReasonCode.ALLOCATION_DISABLED.value]


def test_allocate_deterministic_across_input_order():
    configs_a = [
        AllocationConfig(strategy_id="beta", allocation_pct=0.3),
        AllocationConfig(strategy_id="alpha", allocation_pct=0.7),
    ]
    configs_b = list(reversed(configs_a))
    results_a = allocate(100.0, configs_a)
    results_b = allocate(100.0, configs_b)
    assert results_a == results_b
    assert [result.strategy_id for result in results_a] == ["alpha", "beta"]


def test_allocate_risk_bounded_when_overallocated():
    configs = [
        AllocationConfig(strategy_id="alpha", allocation_pct=0.7),
        AllocationConfig(strategy_id="beta", allocation_pct=0.7),
    ]
    results = allocate(100.0, configs)
    assert sum(result.budget_usd for result in results) == pytest.approx(100.0)
    assert results[0].budget_usd == pytest.approx(50.0)
    assert results[1].budget_usd == pytest.approx(50.0)


@pytest.mark.parametrize(("cap", "percentages", "expected"), [
    (100.0, (.2, .2, .9), (200 / 13, 200 / 13, 900 / 13)),
    (1.0, (.1, .1, .8), (.1, .1, .8)),
])
def test_proportional_allocations_do_not_round_over_the_global_cap(cap, percentages, expected):
    configs = [
        AllocationConfig(strategy_id, pct)
        for strategy_id, pct in zip(("alpha", "beta", "gamma"), percentages, strict=True)
    ]
    results = allocate(cap, configs)

    assert sum(Fraction(result.budget_usd) for result in results) <= cap
    assert [result.budget_usd for result in results] == pytest.approx(expected)
    assert allocate(cap, list(reversed(configs))) == results


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), True, "50", 10**1000])
def test_global_risk_budget_refuses_invalid_cap_values(value):
    with pytest.raises(ValueError):
        compute_global_risk_budget(100.0, global_max_risk_usd=value)


@pytest.mark.parametrize(("equity", "pct"), [(float("nan"), .1), (100.0, float("inf")), (1e308, 2.0), (100, True)])
def test_global_risk_budget_refuses_invalid_percent_outputs(equity, pct):
    with pytest.raises(ValueError):
        compute_global_risk_budget(equity, global_max_risk_pct=pct)


@pytest.mark.parametrize(("budget", "pct", "limit"), [
    (float("nan"), .5, None),
    (100.0, float("nan"), None),
    (100.0, .5, float("nan")),
    (100.0, .5, float("inf")),
    (100.0, True, None),
    (1e308, 2.0, None),
])
def test_allocation_refuses_invalid_arithmetic(budget, pct, limit):
    with pytest.raises(ValueError):
        allocate(budget, [AllocationConfig("alpha", pct, max_allocation_usd=limit)])


def test_allocation_refuses_an_unrepresentable_total_instead_of_scaling_to_zero():
    with pytest.raises(ValueError):
        allocate(1e308, [AllocationConfig("alpha", 1), AllocationConfig("beta", 1)])


def test_fixed_and_candidate_allocations_share_both_caps_and_keep_the_rest_unallocated():
    budget = compute_global_risk_budget(1_000.0, global_max_risk_usd=100.0)
    fixed = allocate(budget, [
        AllocationConfig("alpha", .5, max_allocation_usd=55.0),
        AllocationConfig("beta", .5, max_allocation_usd=70.0),
    ])
    candidate = allocate(budget, [
        AllocationConfig("alpha", .65, max_allocation_usd=55.0),
        AllocationConfig("beta", .35, max_allocation_usd=70.0),
    ])
    assert [allocation.budget_usd for allocation in fixed] == [50.0, 50.0]
    assert [allocation.budget_usd for allocation in candidate] == [55.0, 35.0]
    assert budget - sum(allocation.budget_usd for allocation in candidate) == 10.0


@pytest.mark.parametrize("budget", [0.0, 100.0])
@pytest.mark.parametrize("enabled", [True, False])
def test_duplicate_strategy_rows_cannot_apply_the_same_cap_twice(budget, enabled):
    configs = [
        AllocationConfig("alpha", .6, max_allocation_usd=40.0),
        AllocationConfig("alpha", .6, max_allocation_usd=40.0, enabled=enabled),
    ]
    with pytest.raises(ValueError, match="Duplicate strategy ID"):
        allocate(budget, configs)


@pytest.mark.parametrize("strategy_id", ["", "  ", " alpha ", 123])
def test_allocation_rejects_invalid_strategy_identity(strategy_id):
    with pytest.raises(ValueError, match="Strategy ID"):
        allocate(100.0, [AllocationConfig(strategy_id, .5)])


@pytest.mark.parametrize("enabled", ["false", 1, None])
def test_allocation_requires_explicit_boolean_enablement(enabled):
    with pytest.raises(ValueError, match="enabled"):
        allocate(100.0, [AllocationConfig("alpha", .5, enabled=enabled)])
