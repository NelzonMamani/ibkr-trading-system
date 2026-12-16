"""Offline one-share fee authority across risk and submission."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json

import pytest

from src.core.capital_management_authority import PaperEntryFeeCeiling
from test_ross_paper_capital_facts import NOW, snapshot


@pytest.fixture
def approved(tmp_path):
    receipt = tmp_path / "synthetic-fee.json"
    receipt.write_text(json.dumps(dict(
        schema="IBKR_CONFIRMED_USD_ENTRY_FEE_CEILING_V1", account="DU123",
        currency="USD", security_type="STK", exchange="SMART", side="BUY", quantity=1,
        max_limit_price="19.65", max_fee="0.35", broker_reference="synthetic",
        valid_until_utc=(NOW + timedelta(seconds=1)).isoformat(),
    )), encoding="utf-8")
    fee = PaperEntryFeeCeiling.load(receipt, expected_account="DU123", now=NOW)
    capital = replace(snapshot(), entry_fee_ceiling=fee)
    assert capital.inspect(NOW)[0] is None
    assert capital.bounded_entry_spend("19.65", 1, "LONG", now=NOW) == (None, Decimal("20.00"))
    return capital


def test_receipt_expires_exactly_at_dispatch(approved):
    expiry = approved.entry_fee_ceiling.valid_until_utc
    spend = approved.bounded_entry_spend
    assert spend("19.65", 1, "BUY", now=expiry - timedelta(microseconds=1)) == (None, Decimal("20"))
    assert spend("19.65", 1, "BUY", now=expiry) == ("PAPER_RELEASE_ENTRY_COST_AUTHORITY_EXPIRED", None)


def test_refreshed_cash_shortfall_hidden_by_float_projection(approved):
    currency = replace(approved.result.currency_evidence, settled_cash=Decimal("19.99999999999999999"))
    refreshed = replace(approved, result=replace(approved.result, currency_evidence=currency))
    assert refreshed.inspect(NOW) == approved.inspect(NOW)
    assert refreshed.bounded_entry_spend("19.65", 1, "BUY", now=NOW) == (
        "PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT", None)


@pytest.mark.parametrize("qty,side", [(True, "BUY"), (1.0, "BUY"), (2, "BUY"), (1, "SELL")])
def test_one_share_receipt_cannot_cover_changed_order(approved, qty, side):
    assert approved.bounded_entry_spend("2", qty, side, now=NOW) == (
        "PAPER_RELEASE_CASH_ONLY_ONE_SHARE_BUY_REQUIRED", None)


def test_price_change_outside_receipt_precedes_cash_check(approved):
    assert approved.bounded_entry_spend("19.66", 1, "BUY", now=NOW) == (
        "PAPER_RELEASE_LIMIT_OUTSIDE_COST_AUTHORITY", None)
