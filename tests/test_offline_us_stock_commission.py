from decimal import Decimal, localcontext

import pytest

from src.execution.commission_model import CommissionModel


estimate = CommissionModel.estimate_us_stock_base_commission


@pytest.mark.parametrize("plan,shares,price,expected", [
    ("FIXED", 10, "0.20", "0.02"),  # IBKR note 6
    ("FIXED", 1, "1", "0.01"),
    ("FIXED", 1, "20", "0.20"),
    ("TIERED_FIRST", 1, "20", "0.20"),
    ("TIERED_FIRST", 1, "1.90", "0.019"),
    ("FIXED", 100, "10", "1.00"),
    ("TIERED_FIRST", 50, "10", "0.35"),
    ("FIXED", 500, "10", "2.50"),
    ("TIERED_FIRST", 500, "10", "1.75"),
    ("TIERED_FIRST", 300000, "1", "1050"),
])
def test_one_order_base_only(plan, shares, price, expected):
    with localcontext() as ctx:
        ctx.prec = 1
        result = estimate(plan=plan, quantity=shares, price_usd=Decimal(price))
    assert type(result) is Decimal and result == Decimal(expected)


@pytest.mark.parametrize("change", [
    {"plan": "MOMENTUM"}, {"plan": "TIERED"}, {"plan": None},
    *({"quantity": q} for q in (True, 0, -1, 1.5, 300001)),
    *({"price_usd": p} for p in (1.90, "2", None, Decimal("NaN"), Decimal("sNaN"),
                                  Decimal("Infinity"), Decimal(0), Decimal(-1),
                                  Decimal("1e-9"), Decimal("1e9"))),
])
def test_refuse_unsupported_inputs(change):
    with pytest.raises(ValueError):
        estimate(**({"plan": "FIXED", "quantity": 1, "price_usd": Decimal("1")} | change))


def test_legacy_replay_unchanged():
    assert CommissionModel.calculate_commission("MOMENTUM", 1) == 0.014
