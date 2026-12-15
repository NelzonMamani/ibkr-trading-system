from dataclasses import replace

import pytest

from src.strategies.statistical_intraday_momentum.risk_policy import build_risk_request
from src.strategies.statistical_intraday_momentum.strategy_policy import default_policy
from src.strategy_portfolio.reason_codes import ReasonCode


def test_risk_request_missing_context_disabled():
    policy = default_policy()
    request = build_risk_request(policy, context={}, symbol="AAPL")
    assert request.enabled is False
    assert request.reasons == [ReasonCode.MISSING_FIELD_DEFAULT.value]


def test_risk_request_deterministic():
    policy = default_policy()
    request = build_risk_request(policy, context={"last_price": 100.0}, symbol="AAPL")
    assert request.enabled is True
    assert request.per_trade_risk_usd == policy.risk.per_trade_risk_usd


@pytest.mark.parametrize("price", [
    None, True, False, "100", 0, -0.01, float("nan"), float("inf"), -float("inf"), 10**400,
])
def test_invalid_last_price_disables_risk_request(price):
    request = build_risk_request(default_policy(), {"last_price": price}, "AAPL")
    assert request.enabled is False
    assert request.per_trade_risk_usd is None
    assert request.reasons == [ReasonCode.MISSING_FIELD_DEFAULT.value]


@pytest.mark.parametrize("amount", [
    None, True, "50", 0, -1, float("nan"), float("inf"), 10**400,
])
def test_invalid_policy_risk_amount_disables_risk_request(amount):
    policy = default_policy()
    invalid = replace(policy, risk=replace(policy.risk, per_trade_risk_usd=amount))
    request = build_risk_request(invalid, {"last_price": 100.0}, "SYNTH")
    assert request.enabled is False
    assert request.per_trade_risk_usd is None
    assert request.max_concurrent_positions == policy.risk.max_concurrent_positions
    assert request.reasons == [ReasonCode.MISSING_POLICY_FIELDS.value]


@pytest.mark.parametrize("limit", [None, True, "1", 1.0, 0, -1])
def test_invalid_policy_position_limit_disables_risk_request(limit):
    policy = default_policy()
    invalid = replace(policy, risk=replace(policy.risk, max_concurrent_positions=limit))
    request = build_risk_request(invalid, {"last_price": 100.0}, "SYNTH")
    assert request.enabled is False
    assert request.per_trade_risk_usd is None
    assert type(request.max_concurrent_positions) is int and request.max_concurrent_positions == 0
    assert request.reasons == [ReasonCode.MISSING_POLICY_FIELDS.value]


def test_positive_custom_risk_policy_is_preserved():
    policy = default_policy()
    custom = replace(policy, risk=replace(policy.risk, per_trade_risk_usd=12.5, max_concurrent_positions=2))
    request = build_risk_request(custom, {"last_price": 100.0}, "SYNTH")
    assert request.enabled is True
    assert request.per_trade_risk_usd == 12.5
    assert request.max_concurrent_positions == 2
    assert request.reasons == []
