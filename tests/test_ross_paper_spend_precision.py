from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from types import SimpleNamespace

from src.core.capital_management_authority import PaperEntryCapital, PaperEntryFeeCeiling


NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def capital(cash):
    result = SimpleNamespace(currency_evidence=SimpleNamespace(settled_cash=Decimal(cash)),
                             facts=tuple(SimpleNamespace(value=Decimal("100")) for _ in range(3)))
    fee = PaperEntryFeeCeiling("DU123", Decimal("20"), Decimal("0.001"), NOW + timedelta(days=1), "0" * 64)
    return PaperEntryCapital(None, "DU123", result, require_settled_usd=True, entry_fee_ceiling=fee)


def test_fee_cannot_disappear_under_low_precision():
    with localcontext() as ctx:
        ctx.prec = 3
        assert capital("2.01").bounded_entry_spend("2.01", 1, "BUY", now=NOW) == (
            "PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT", None
        )
        assert ctx.prec == 3


def test_exact_cash_boundary_includes_the_entire_fee():
    with localcontext() as ctx:
        ctx.prec = 3
        assert capital("2.011").bounded_entry_spend("2.01", 1, "BUY", now=NOW) == (None, Decimal("2.011"))


def test_inexact_sum_is_rejected_even_at_standard_precision():
    with localcontext() as ctx:
        ctx.prec = 28
        assert capital("2.001").bounded_entry_spend("2.00000000000000000000000000001", 1, "BUY", now=NOW) == (
            "PAPER_RELEASE_LIMIT_PRICE_INVALID", None
        )
