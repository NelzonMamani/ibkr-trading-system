"""Risk request policy for Statistical Intraday Momentum (interface-only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from src.strategy_portfolio.reason_codes import ReasonCode

from .strategy_policy import RiskSpec, StatisticalIntradayMomentumPolicy, _finite_number


@dataclass(frozen=True)
class StopModelSpec:
    """Stop model specification (placeholder for risk engine)."""

    model_name: str
    atr_multiple: float | None = None  # Conservative default if ATR-based.


@dataclass(frozen=True)
class RiskRequest:
    """Risk request intent sent to risk governance (non-binding)."""

    enabled: bool
    per_trade_risk_usd: float | None
    max_concurrent_positions: int
    stop_model: StopModelSpec
    daily_loss_limit_usd: float | None = None
    reasons: list[str] = field(default_factory=list)


def _build_stop_model(risk_spec: RiskSpec) -> StopModelSpec:
    return StopModelSpec(model_name=risk_spec.stop_model, atr_multiple=1.5)


def build_risk_request(
    policy: StatisticalIntradayMomentumPolicy,
    context: Mapping[str, object],
    symbol: str,
) -> RiskRequest:
    price = context.get("last_price")
    risk = policy.risk
    amount = risk.per_trade_risk_usd
    limit = risk.max_concurrent_positions
    price_valid = _finite_number(price) and price > 0
    limit_valid = type(limit) is int and limit > 0
    amount_valid = _finite_number(amount) and amount > 0
    if not (price_valid and limit_valid and amount_valid):
        reason = ReasonCode.MISSING_POLICY_FIELDS if price_valid else ReasonCode.MISSING_FIELD_DEFAULT
        return RiskRequest(
            enabled=False,
            per_trade_risk_usd=None,
            max_concurrent_positions=limit if limit_valid else 0,
            stop_model=_build_stop_model(risk),
            reasons=[reason.value],
        )

    return RiskRequest(
        enabled=True,
        per_trade_risk_usd=amount,
        max_concurrent_positions=limit,
        stop_model=_build_stop_model(risk),
        daily_loss_limit_usd=None,
        reasons=[],
    )
