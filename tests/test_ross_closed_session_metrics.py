"""Calendar and volume regression cases. All data is local and synthetic."""
from datetime import datetime, timedelta, timezone

import pytest

from src.config import config_resolver
from src.market_data.market_metrics_context import build_market_metrics_context
from src.market_data.reference_resolver import HistoricalDailyBar, _completed_display
from src.scanner.scanner_runner import _resolve_rvol_for_focus_gate


def metrics(session, **changes):
    values = dict(symbol="FIX", session_label=session, last_price=6.6, bid=None,
                  ask=None, spread_abs=None, spread_pct=None, current_volume=8000000,
                  avg_volume_20d=1000000, last_rth_close=6., rth_open_price=7.2,
                  rth_close_price=6., ibkr_change_pct=99., persisted_pct_change=50.,
                  persisted_rvol=8., float_shares=None)
    return build_market_metrics_context(**dict(values, **changes))


@pytest.mark.parametrize("session", ["CLOSED", "WEEKEND", "HOLIDAY", "OVN"])
def test_closed_metrics_are_preparation_only(session):
    item = metrics(session)
    assert (item.pct_change, item.rvol) == (50., 8.)
    assert item.expected_volume is item.time_normalized_rvol is None
    assert item.opening_gap_pct is item.open_relative_pct_change is None
    assert _resolve_rvol_for_focus_gate(dict(session=session, scanner_rvol=8.))[1] is None
    zero = metrics(session, persisted_pct_change=0., persisted_rvol=0.)
    assert (zero.pct_change, zero.rvol) == (0., 0.)
    for bad in (None, -1, True, float("nan"), 10**400):
        assert metrics(session, persisted_rvol=bad).rvol is None


def test_reopen_ignores_frozen_metrics_and_separates_price_references():
    assert metrics("PRE", last_price=7.2).pct_change == 20
    regular = metrics("RTH_OPEN", last_price=7.8)
    assert (regular.pct_change, regular.opening_gap_pct, regular.open_relative_pct_change) == (30, 20, 8.33)
    assert regular.rvol_source != "PERSISTED_RVOL"
    assert metrics("AH", last_rth_close=4.).after_hours_pct == 10


def test_weekend_and_holiday_roll_back_by_trading_day(monkeypatch):
    # Synthetic Monday closure. A same-series RVOL has no live tick dependency.
    monday = datetime(2026, 12, 14, 18, tzinfo=timezone.utc)
    monkeypatch.setattr(config_resolver, "get_config", lambda key: {monday.date()})
    days = [(monday.date() - timedelta(days=i)) for i in range(1, 38)]
    days = [d for d in days if d.weekday() < 5]
    bars = [HistoricalDailyBar(d.isoformat(), 4., 1000000) for d in days]
    bars[0] = HistoricalDailyBar(days[0].isoformat(), 6., 8000000)
    expected = dict(completed_date="2026-12-11", completed_pct=50., completed_rvol=8.)
    for offset in (0, 1, 2):
        assert _completed_display(list(reversed(bars)), monday-timedelta(days=offset)) == expected
    assert "completed_rvol" not in _completed_display(bars[:20], monday)
    assert not _completed_display(bars[1:], monday)
    assert not _completed_display(bars + [bars[0]], monday)


def test_matched_clock_cannot_mix_minutes_contracts_or_units():
    from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
    from src.market_data.market_metrics_context import matched_clock_rvol
    today = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
    dates = [(today - timedelta(days=i)).date() for i in range(1, 38)]
    dates = [d for d in dates if d.weekday() < 5 and d.isoformat() != "2026-11-26"][:20]

    def tick(day, volume):
        stamp = today.replace(day=day.day, month=day.month).isoformat()
        return dict(symbol="FIX", con_id=13, client_id=71, connection_epoch=1, server_version=226,
                    request_id=5, unit="SHARES", calibration_id=str(day), sdk_distribution=OFFICIAL_SDK_VERSION,
                    source="IBKR_NATIVE_TICK_SIZE", session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                    security_type="STK", currency="USD", primary_exchange="NASDAQ", tick_type=8,
                    market_data_status="LIVE", raw_value=volume, shares=volume,
                    unit_source="TWS_WATCHLIST_SHARE_COMPARISON", scanner_session="RTH_OPEN",
                    market_timestamp_utc=stamp, received_at_utc=stamp)

    now = tick(today.date(), 500000)
    history = [tick(day, 50000) for day in dates]
    assert matched_clock_rvol(now, history, prior_dates=dates) == 10
    assert matched_clock_rvol(now, history[:-1], prior_dates=dates) is None
    for changes in (dict(con_id=14), dict(unit="UNKNOWN"), dict(scanner_session="PRE"),
                    dict(market_timestamp_utc=history[0]["market_timestamp_utc"].replace("15:00", "15:01"))):
        assert matched_clock_rvol(now, [dict(history[0], **changes), *history[1:]], prior_dates=dates) is None
