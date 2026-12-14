from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from src.strategies.long_horizon_quality_compounder.industry_scope import IssuerSector, supports_operating_cash_model


NOW = datetime(2026, 12, 10, 1, tzinfo=timezone.utc)  # still Dec 9 in New York
ROW = IssuerSector(123, 456, 45, NOW, date(2026, 12, 9), "dated classification")


def qualifies(row):
    return supports_operating_cash_model(row, issuer_cik=123, con_id=456, as_of=NOW)


def test_published_operating_company():
    assert qualifies(ROW)


@pytest.mark.parametrize('bad', [
    {'issuer_cik':321}, {'con_id':654}, {'gics_sector':40}, {'gics_sector':60},
    {'gics_sector':99}, {'known_at':NOW + timedelta(seconds=1)},
    {'effective_at':date(2026,12,10)}, {'known_at':NOW.replace(tzinfo=None)}, {'source':''},
])
def test_unqualified_or_unavailable_classification(bad):
    assert not qualifies(replace(ROW, **bad))
