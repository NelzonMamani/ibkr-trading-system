from datetime import date, datetime, time, timedelta, timezone

import pytest

from ross_rvol_test_support import strict_rvol_receipts
from src.ibkr.sdk_profile import LEGACY_SDK_VERSION, OFFICIAL_SDK_VERSION
from src.market_data import session_pct_change
from src.market_data.market_metrics_context import matched_clock_rvol


@pytest.mark.parametrize("sdk_distribution", [LEGACY_SDK_VERSION, OFFICIAL_SDK_VERSION])
@pytest.mark.parametrize("clock,phase,half_day,expected", [
    (time(17, 59, 59), "RTH_MID", True, 5.0),
    (time(18), "RTH_MID", True, None),
    (time(20), "RTH_LATE", True, None),
    (time(20), "RTH_LATE", False, 5.0),
    (time(14, 29, 59), "RTH_OPEN", False, None),
    (time(14, 30), "RTH_OPEN", False, 5.0),
])
def test_matched_clock_respects_session_at_market_time(
    monkeypatch, sdk_distribution, clock, phase, half_day, expected,
):
    day = date(2026, 12, 14)
    holidays = {date(2026, 11, 26)}
    half_days = {date(2026, 12, 11)} if half_day else set()
    original = session_pct_change.get_config
    calendar = {
        "MARKET_HOLIDAYS": holidays,
        "MARKET_HALF_DAYS": half_days,
        "MARKET_EARLY_CLOSE_TIME": time(13),
    }
    monkeypatch.setattr(session_pct_change, "get_config",
                        lambda key: calendar[key] if key in calendar else original(key))
    preceding = [day - timedelta(days=i) for i in range(1, 36)]
    dates = [d for d in preceding if d.weekday() < 5 and d not in holidays][:20]

    def receipt(session_date, shares):
        at = datetime.combine(session_date, clock, tzinfo=timezone.utc)
        tick, _ = strict_rvol_receipts(
            symbol="TEST", con_id=13, shares=shares, average=400000,
            request_id=5, observed_at=at, sdk_distribution=sdk_distribution,
        )
        tick["scanner_session"] = phase
        tick["received_at_utc"] = (at + timedelta(seconds=1)).isoformat()
        return tick

    current = receipt(day, 1_800_000)
    history = [receipt(prior, 360_000) for prior in dates]
    assert matched_clock_rvol(current, history, prior_dates=dates) == expected
