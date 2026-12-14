"""Synthetic account facts exercised at the shared Ross risk/submission boundary."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from src.adapters.brokers.ibkr.ibkr_client import (
    AccountCapitalFact, AccountCapitalResult, AccountCurrencyResult, IbkrClient,
)
from src.core.capital_management_authority import PaperEntryCapital, PaperEntryFeeCeiling


NOW = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
TAGS = ("NetLiquidation", "AvailableFunds", "BuyingPower")


def snapshot(tag=None, value="20"):
    client = Mock(spec=IbkrClient)
    client.account_capital_scope.return_value = (71, 2, 1)
    common = dict(account="DU123", status="COMPLETE", client_id=71, connection_epoch=2,
                  account_scope_generation=1, completed_at=NOW, cancellation_attempted=True)
    currency = AccountCurrencyResult(
        **common, request_id=5, currency="USD", tags=("SettledCashByDate-S",),
        settled_cash=Decimal("20"), source="IBKR_ACCOUNT_UPDATES_MULTI_USD_SECURITIES",
    )
    facts = tuple(AccountCapitalFact("DU123", key, Decimal(value if key == tag else "20"), "USD", NOW)
                  for key in TAGS)
    result = AccountCapitalResult(**common, request_id=6, started_at=NOW, currency_evidence=currency, facts=facts)
    fee = PaperEntryFeeCeiling("DU123", Decimal("20"), Decimal("0.001"), NOW + timedelta(hours=1), "0"*64)
    return PaperEntryCapital(client, "DU123", result, require_settled_usd=True, entry_fee_ceiling=fee)


@pytest.mark.parametrize("tag", TAGS)
@pytest.mark.parametrize("value", ["2.010999999999999999", "2.011"])
def test_full_debit_respects_original_decimal_account_facts(tag, value):
    capital = snapshot(tag, value)
    assert capital.inspect(NOW)[0] is None
    outcome = capital.bounded_entry_spend("2.01", 1, "BUY", now=NOW)
    if value == "2.011":
        assert outcome == (None, Decimal("2.011"))
    else:
        assert outcome == ("PAPER_RELEASE_CASH_ONLY_SPEND_UNAVAILABLE", None)


@pytest.mark.parametrize("field", ["cleanup_complete", "cancellation_attempted", "capital_cancellation"])
@pytest.mark.parametrize("malformed", ["false", 1])
def test_account_receipt_requires_explicit_boolean_completion(field, malformed):
    capital = snapshot()
    result = capital.result
    if field == "capital_cancellation":
        result = replace(result, cancellation_attempted=malformed)
    else:
        currency = replace(result.currency_evidence, **{field: malformed})
        result = replace(result, currency_evidence=currency)
    assert replace(capital, result=result).inspect(NOW) == ("PAPER_CAPITAL_INCOMPLETE", {})
