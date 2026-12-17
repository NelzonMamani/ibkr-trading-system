"""Decision mapping for statistical intraday momentum."""

from __future__ import annotations

from typing import Mapping

from src.strategy_portfolio.contracts import AllowState, DecisionIntent, SignalIntent
from src.strategy_portfolio.reason_codes import ReasonCode

from .regime import _minute_bucket, evaluate_regime, finite_signal_features
from .scoring import compute_score
from ..strategy_policy import StatisticalIntradayMomentumPolicy


REQUIRED_CONTEXT_FIELDS = {
    "last_price",
    "day_volume",
    "minutes_since_open",
    "bars_1m",
    "bars_5m",
}


def decide_intent(
    context: Mapping[str, object],
    policy: StatisticalIntradayMomentumPolicy,
    in_position: bool = False,
) -> DecisionIntent:
    if not REQUIRED_CONTEXT_FIELDS.issubset(context.keys()):
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.MISSING_FIELD_DEFAULT.value],
        )

    if not policy.activation.allow:
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.ACTIVATION_DISALLOW.value],
        )

    last_price = float(context["last_price"])
    day_volume = float(context["day_volume"])
    dollar_volume = last_price * day_volume
    if not (policy.universe.min_price <= last_price <= policy.universe.max_price):
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.UNIVERSE_REJECT.value],
        )
    if dollar_volume < policy.universe.min_dollar_volume:
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.UNIVERSE_REJECT.value],
        )

    allow_state, reasons, regime_state = evaluate_regime(
        context=context,
        activation=policy.activation,
        regime=policy.regime,
    )
    if allow_state == AllowState.DISALLOW or regime_state is None:
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=reasons or [ReasonCode.DATA_QUALITY_FAIL.value],
        )

    minutes_since_open = int(context["minutes_since_open"])
    # Reuse the exact current features that passed volatility screening.
    score_state = compute_score(regime_state.features, policy.signal)

    if in_position:
        if score_state.is_exit():
            return DecisionIntent(
                allow_state=AllowState.ALLOW,
                signal_intent=SignalIntent.EXIT_ONLY,
                reasons=[],
            )
        if score_state.is_hold():
            return DecisionIntent(
                allow_state=AllowState.ALLOW,
                signal_intent=SignalIntent.HOLD,
                reasons=[],
            )
        return DecisionIntent(
            allow_state=AllowState.ALLOW,
            signal_intent=SignalIntent.EXIT_ONLY,
            reasons=[],
        )

    # Confirmation is entry-only. Existing positions use the current score
    # immediately, even when a new entry would be awaiting confirmation.
    required = policy.signal.confirmation_minutes
    if type(required) is not int or not 1 <= required <= 3:
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.MISSING_POLICY_FIELDS.value],
            metadata={"context_rejection": "INVALID_CONFIRMATION_MINUTES"},
        )

    minutes = context["bars_1m"]
    # Each 15-minute close-to-close return requires sixteen completed closes.
    # Do not let a short slice stand in for the earliest required lookback.
    if len(minutes) < 16 + required - 1:
        return DecisionIntent(
            allow_state=AllowState.DISALLOW,
            signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.DATA_QUALITY_FAIL.value],
            metadata={"context_rejection": "ENTRY_SCORE_WARMUP_INCOMPLETE"},
        )

    scores = []
    for lag in range(required - 1, 0, -1):
        # Completed five-minute blocks are open-aligned. Exclude any block
        # that was still forming at this prefix's decision time.
        prefix = minutes[:-lag]
        five = context["bars_5m"][:len(prefix) // 5]
        earlier = finite_signal_features(prefix, five, _minute_bucket(minutes_since_open - lag))
        if earlier is None:
            return DecisionIntent(
                allow_state=AllowState.DISALLOW,
                signal_intent=SignalIntent.NO_TRADE,
                reasons=[ReasonCode.DATA_QUALITY_FAIL.value],
            )
        scores.append(compute_score(earlier, policy.signal))
    scores.append(score_state)
    confirmed = all(state.is_entry() for state in scores)
    return DecisionIntent(
        allow_state=AllowState.ALLOW,
        signal_intent=SignalIntent.ENTER_LONG if confirmed else SignalIntent.NO_TRADE,
        reasons=[],
        metadata={"confirmation_minutes": required, "entry_scores": tuple(s.score for s in scores)},
    )


def decide_completed_intent(context, policy, *, assessed_at, in_position=False):
    """Consume completed component facts; never construct an executable intent.

    Activation and native signal thresholds remain unchanged. A signal-component
    ENTER_LONG is not SF/XL/ATR/risk permission or a native Core entry contract.
    """
    from .features import CompletedSignalContext, CompletedContextError
    if not isinstance(context, CompletedSignalContext):
        return DecisionIntent(allow_state=AllowState.DISALLOW, signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.DATA_QUALITY_FAIL.value], metadata={"context_rejection": "CONTEXT_TYPE_UNKNOWN"})
    try:
        values = context.revalidated(assessed_at=assessed_at)
    except (CompletedContextError, TypeError, ValueError, KeyError, OverflowError, AttributeError) as exc:
        return DecisionIntent(allow_state=AllowState.DISALLOW, signal_intent=SignalIntent.NO_TRADE,
            reasons=[ReasonCode.DATA_QUALITY_FAIL.value], metadata={"context_rejection": str(exc)})
    return decide_intent(values, policy, in_position=in_position)
