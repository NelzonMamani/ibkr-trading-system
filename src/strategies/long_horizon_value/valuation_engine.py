from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from src.strategies.long_horizon_value.contracts.watchlist import watchlist_symbol_value

# Layer 4 interim bands until full policy band wiring (later layer).
STRONG_BUY_MOS_THRESHOLD = 0.30
BUY_MOS_THRESHOLD = 0.15
HOLD_MOS_THRESHOLD = 0.05
_AMBIGUOUS_PRICE = object()


@dataclass(frozen=True)
class ValuationSnapshot:
    scenario_set: tuple[str, ...]
    intrinsic_value_by_scenario: dict[str, float]
    weighted_intrinsic_value: float
    price: float | None
    implied_margin_of_safety: float | None
    action_band: str

    @property
    def buy_gate_passed(self) -> bool:
        mos = self.implied_margin_of_safety
        return mos is not None and mos >= STRONG_BUY_MOS_THRESHOLD


def compute_valuation_snapshot(
    *,
    symbol: str,
    context,
    default_scenarios: tuple[str, ...],
) -> tuple[ValuationSnapshot | None, list[str]]:
    price_field = "price_by_symbol"
    price_payload = _context_value(context, price_field)
    if price_payload is None:
        price_field = "last_price_by_symbol"
        price_payload = _context_value(context, price_field)
    if price_payload is not None and not isinstance(price_payload, dict):
        return None, [price_field]

    intrinsic_payload = _context_value(context, "intrinsic_value_by_symbol")

    missing: list[str] = []
    if not isinstance(intrinsic_payload, dict):
        missing.append("intrinsic_value_by_symbol")
        return None, missing

    symbol_intrinsic = watchlist_symbol_value(intrinsic_payload, symbol)
    if not isinstance(symbol_intrinsic, dict):
        missing.append("intrinsic_value_by_symbol")
        return None, missing

    normalized_intrinsic = _normalize_float_map(symbol_intrinsic)
    if not normalized_intrinsic:
        missing.append("intrinsic_value_by_symbol")
        return None, missing

    scenario_set = tuple(s.upper() for s in default_scenarios) or tuple(sorted(normalized_intrinsic.keys()))

    filtered_intrinsic = {scenario: normalized_intrinsic[scenario] for scenario in scenario_set if scenario in normalized_intrinsic}
    if not filtered_intrinsic:
        return None, ["intrinsic_value_by_symbol"]

    weights_payload = _context_value(context, "scenario_weights")
    weights = _resolve_weights(weights_payload=weights_payload, scenario_set=scenario_set)
    if weights is None:
        return None, ["scenario_weights"]
    if not weights.keys() <= filtered_intrinsic.keys():
        return None, ["intrinsic_value_by_symbol"]
    weighted_intrinsic = sum(filtered_intrinsic[scenario] * weight for scenario, weight in weights.items())
    if not isfinite(weighted_intrinsic):
        return None, ["weighted_intrinsic_value"]

    raw_price = (watchlist_symbol_value(price_payload, symbol, ambiguous=_AMBIGUOUS_PRICE)
                 if price_payload is not None else None)
    if raw_price is _AMBIGUOUS_PRICE:
        return None, [price_field]
    price = _safe_float(raw_price)
    mos = None
    if raw_price is not None:
        if price is None or price <= 0:
            return None, [price_field]
        mos = (weighted_intrinsic - price) / price
        if not isfinite(mos):
            return None, ["implied_margin_of_safety"]

    return (
        ValuationSnapshot(
            scenario_set=scenario_set,
            intrinsic_value_by_scenario=filtered_intrinsic,
            weighted_intrinsic_value=float(weighted_intrinsic),
            price=price,
            implied_margin_of_safety=mos,
            action_band=classify_action_band(mos),
        ),
        missing,
    )


def classify_action_band(margin_of_safety: float | None) -> str:
    if margin_of_safety is None:
        return "UNKNOWN_PRICE"
    if margin_of_safety >= STRONG_BUY_MOS_THRESHOLD:
        return "STRONG_BUY_MOS"
    if margin_of_safety >= BUY_MOS_THRESHOLD:
        return "BUY_MOS"
    if margin_of_safety >= HOLD_MOS_THRESHOLD:
        return "HOLD_MOS"
    return "AVOID_MOS"


def _resolve_weights(*, weights_payload, scenario_set: tuple[str, ...]) -> dict[str, float] | None:
    if weights_payload is None:
        equal_weight = 1.0 / float(len(scenario_set))
        return {scenario: equal_weight for scenario in scenario_set}
    if not isinstance(weights_payload, dict):
        return None
    normalized_weights = _normalize_float_map(weights_payload)
    if normalized_weights is None or any(weight < 0 for weight in normalized_weights.values()):
        return None

    if not normalized_weights.keys() <= set(scenario_set):
        return None
    total = sum(normalized_weights.values())
    if not isfinite(total) or total <= 0.0:
        return None
    return {scenario: weight / total for scenario, weight in normalized_weights.items() if weight > 0.0}


def _normalize_float_map(payload: dict) -> dict[str, float] | None:
    normalized: dict[str, float] = {}
    for key, value in payload.items():
        numeric = _safe_float(value)
        scenario = str(key).upper()
        if numeric is None or scenario in normalized:
            return None
        normalized[scenario] = numeric
    return normalized


def _context_value(context, key: str):
    if isinstance(context, dict):
        return context.get(key)
    return getattr(context, key, None)


def _safe_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None
