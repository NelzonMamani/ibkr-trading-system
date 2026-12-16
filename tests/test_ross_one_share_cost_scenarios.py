from decimal import Decimal, localcontext
import json

import pytest

from src.execution.commission_model import one_share_cost_scenarios


def test_capped_plans_can_match_and_spread_is_paid_once():
    scenarios = one_share_cost_scenarios(bid=1.94, ask=1.96)
    assert json.loads(json.dumps(scenarios, allow_nan=False)) == scenarios
    assert set(scenarios) == {"FIXED", "TIERED_FIRST"}
    assert scenarios["FIXED"] == scenarios["TIERED_FIRST"] == {
        "source": "OFFLINE_MODEL", "quantity": 1, "currency": "USD",
        "spread": .02, "slippage": .04, "base_commission": .039,
        "round_trip_cost": .099,
    }


def test_per_order_caps_apply_to_modeled_entry_and_exit_separately():
    with localcontext() as ctx:
        ctx.prec = 1
        scenarios = one_share_cost_scenarios(bid=35, ask=35)
    # Modeled entry 35.02 exceeds the tiered minimum cap boundary, exit 34.98 does not.
    assert scenarios["FIXED"]["round_trip_cost"] == .74
    assert scenarios["TIERED_FIRST"]["round_trip_cost"] == .7398


def test_subcent_slippage_includes_existing_model_rounding():
    cases = one_share_cost_scenarios(bid=Decimal("1.283"), ask=Decimal("1.288"))
    # Exit rounds to 1.26 and entry to 1.31. Do not count the spread twice.
    assert cases["FIXED"]["slippage"] == .045
    assert cases["FIXED"]["round_trip_cost"] == .0757


@pytest.mark.parametrize("bad", [
    None, True, 0, -2, "2", float("nan"), float("inf"), Decimal("sNaN"),
    Decimal("1.999999999"), 10 ** 12,
])
def test_bad_quote_never_falls_back_to_free_or_observed_cost(bad):
    assert one_share_cost_scenarios(bid=bad, ask=2) == {}
    assert one_share_cost_scenarios(bid=1, ask=bad) == {}


@pytest.mark.parametrize("bid,ask", [(2, 1), (.02, .03), (1, 999999999.99)])
def test_crossed_or_unrepresentable_fill(bid, ask):
    assert one_share_cost_scenarios(bid=bid, ask=ask) == {}
