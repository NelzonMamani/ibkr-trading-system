"""The IBKR missing-size marker is finite and must never become shares."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.ibkr.market_data_client import average_daily_bar_volume
from src.ibkr.volume_calibration import _same_number

UNSET = 2**127 - 1


@pytest.mark.parametrize("value", [UNSET, Decimal(UNSET), float(UNSET)])
def test_one_missing_size_must_not_be_diluted_by_averaging(value):
    bars = [SimpleNamespace(date="20261214", volume=value),
            SimpleNamespace(date="20261215", volume=200)]
    now = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    assert average_daily_bar_volume(bars, 20, now=now) == (None, None)


@pytest.mark.parametrize("value", [UNSET, float(UNSET)])
def test_matching_missing_values_cannot_verify_share_units(value):
    assert not _same_number(value, int(value))


def test_large_exact_integers_do_not_round_trip_through_float():
    assert _same_number(2**53 + 1, 2**53 + 1)
    assert not _same_number(float(2**53 + 1), 2**53 + 1)


@pytest.mark.parametrize("value", [UNSET, Decimal(UNSET), float(UNSET)])
def test_missing_size_outside_selected_window_is_not_imported(value):
    bars = [
        SimpleNamespace(date="20261213", volume=value),
        SimpleNamespace(date="20261214", volume=200),
        SimpleNamespace(date="20261215", volume=400),
    ]
    now = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    assert average_daily_bar_volume(bars, 2, now=now) == (300, 2)
