from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from src.strategies.trend_following_classic.excess_monthly import MonthlyGrossReturn, detect_excess_12m

NOW = datetime(2026, 2, 2, 15, tzinfo=timezone.utc)


def rows():
    out = []
    for i in range(13):
        year, month = divmod(2025 * 12 + i, 12)
        next_year, next_month = divmod(2025 * 12 + i + 1, 12)
        out.append(MonthlyGrossReturn(
            7, date(year, month + 1, 1), 1 if i == 0 else 1.02 if i == 12 else 1.01,
            1.01, datetime(next_year, next_month + 1, 1, 12, tzinfo=timezone.utc), "USD_TBILL_TOTAL_RETURN",
        ))
    return out


def check(data):
    return detect_excess_12m(data, con_id=7, as_of=NOW)


def test_positive_cash_excess_cross_fresh_and_order_independent():
    data = rows()
    assert check(list(reversed(data)))
    assert not check([replace(row, stock_gross=1.02) for row in data])  # Already above cash.
    assert not check([replace(row, stock_gross=1.009) for row in data])  # Positive USD return, below cash.


@pytest.mark.parametrize("changes", [
    {"known_at": NOW + timedelta(seconds=1)}, {"known_at": datetime(2026, 1, 15, tzinfo=timezone.utc)},
    {"currency": "CAD"}, {"con_id": 8}, {"cash_index": "OTHER"}, {"cash_gross": 0.},
    {"stock_gross": float("inf")}, {"month": date(2026, 1, 10)},
])
def test_bad_or_unpublished_inputs(changes):
    data = rows()
    data[-1] = replace(data[-1], **changes)
    assert not check(data)


def test_no_missing_or_duplicate_months():
    data = rows()
    assert not check(data[:-1])
    assert not check(data + data[:1])
    assert check(data + [replace(data[0], known_at=NOW + timedelta(days=1))])


@pytest.mark.parametrize("field", ["stock_gross", "cash_gross"])
def test_unrepresentable_monthly_gross_return_is_refused(field):
    data = rows()
    data[-1] = replace(data[-1], **{field: 10**400})
    assert check(data) is False
