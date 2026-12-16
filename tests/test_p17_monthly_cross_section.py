from datetime import datetime, timezone, timedelta
from dataclasses import replace
import pytest
from src.strategies.time_based_seasonality.monthly_cross_section import MonthlyReturn, monthly_seasonal_ranks

T = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
ROWS = [MonthlyReturn(cid, 99, year, 12, datetime(year+1, 1, 2, tzinfo=timezone.utc),
                      .03 if cid == 1 else .01, .02) for year in (2024,2025) for cid in (1,2)]


def ranks(rows):
    return monthly_seasonal_ranks(rows, (2,1), benchmark_id=99, target_year=2026, target_month=12,
                                  as_of=T, membership_known_at=T, years=2)


def test_same_month_rank():
    result = ranks(reversed(ROWS))
    assert tuple(k for k,_ in result) == (1,2)
    assert result[0][1] == pytest.approx(.01)


@pytest.mark.parametrize("bad", [ROWS[:-1], ROWS + ROWS[:1], [replace(ROWS[0], month=11)] + ROWS[1:],
    [replace(ROWS[0], known_at=T+timedelta(days=1))] + ROWS[1:],
    [replace(ROWS[0], benchmark_return=.1)] + ROWS[1:]])
def test_invalid_receipts(bad):
    with pytest.raises(ValueError):
        ranks(bad)


@pytest.mark.parametrize(
    ("field", "value"),
    [("con_id", True), ("con_id", 1.0), ("benchmark_id", 99.0), ("month", 12.0)],
)
def test_monthly_receipt_fields_require_literal_integers(field, value):
    bad = [replace(ROWS[0], **{field: value}), *ROWS[1:]]
    with pytest.raises(ValueError, match="invalid annual-lag monthly receipt"):
        ranks(bad)


def test_unhashable_member_uses_declared_universe_refusal():
    with pytest.raises(ValueError, match="invalid declared stock universe"):
        monthly_seasonal_ranks(
            ROWS, (1, [2]), benchmark_id=99, target_year=2026, target_month=12,
            as_of=T, membership_known_at=T, years=2,
        )
