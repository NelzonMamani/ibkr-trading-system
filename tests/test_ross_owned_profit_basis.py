from decimal import Decimal, FloatOperation, Inexact, ROUND_DOWN, localcontext

import pytest

from src.strategies.ross_momentum.strategy_policy import (
    owned_selected_profit_basis,
    standalone_one_share_profit_basis,
)


def _order(terminal):
    return {
        "request": {
            "setup_family_id": "FIRST_PULLBACK",
            "stop_loss_price": 9.50,
        },
        "filled": 1,
        "requested": 1,
        "terminal": terminal,
    }


@pytest.mark.parametrize(
    "basis", [standalone_one_share_profit_basis, owned_selected_profit_basis]
)
@pytest.mark.parametrize("terminal", ["False", 1, None, False])
def test_profit_basis_requires_literal_terminal_true(basis, terminal):
    assert basis(_order(terminal), 10.01) is None


@pytest.mark.parametrize(
    "basis", [standalone_one_share_profit_basis, owned_selected_profit_basis]
)
@pytest.mark.parametrize("trap_inexact", [False, True])
def test_profit_basis_isolates_exact_2r_from_ambient_decimal_context(basis, trap_inexact):
    with localcontext() as context:
        context.prec = 3
        context.rounding = ROUND_DOWN
        context.traps[Inexact] = trap_inexact
        before = context.copy()

        assert basis(_order(True), 10.01) == (10.01, 9.50, 11.03)

        assert context.prec == before.prec
        assert context.rounding == before.rounding
        assert context.traps == before.traps
        assert context.flags == before.flags


@pytest.mark.parametrize(
    "basis", [standalone_one_share_profit_basis, owned_selected_profit_basis]
)
def test_profit_basis_isolates_mixed_decimal_comparisons(basis):
    order = _order(True)
    order["request"]["stop_loss_price"] = Decimal("9.50")
    with localcontext() as context:
        context.traps[FloatOperation] = True
        before = context.copy()

        assert basis(order, 10.01) == (10.01, Decimal("9.50"), 11.03)

        assert context.traps == before.traps
        assert context.flags == before.flags


@pytest.mark.parametrize(
    "basis", [standalone_one_share_profit_basis, owned_selected_profit_basis]
)
@pytest.mark.parametrize("order", [
    None,
    {"request": None},
    {"request": {"selected_stop_units": True, "relationship_context": "malformed"}},
])
def test_profit_basis_rejects_malformed_ownership_records(basis, order):
    assert basis(order, 10.01) is None


@pytest.mark.parametrize(
    "basis", [standalone_one_share_profit_basis, owned_selected_profit_basis]
)
def test_profit_basis_rejects_target_that_collapses_when_encoded_as_float(basis):
    order = _order(True)
    order["request"]["stop_loss_price"] = Decimal("0.9999999999999999999999999")
    assert basis(order, 1.0) is None
