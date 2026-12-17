"""Offline Ross reference qualification using dated synthetic daily bars."""
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from src.market_data import reference_resolver as refs, session_pct_change as sessions
from src.market_data.candidate_identity import CandidateIdentity


@pytest.mark.parametrize("session", ["PRE", "RTH_OPEN"])
@pytest.mark.parametrize("holiday,days,expected", [
    (False, (23, 24, 25, 28), 25),
    (True, (23, 24, 28), 24),
    (True, (23, 24, 25, 27, 28), 24),
    (True, (24, 23, 28), 24),
    (True, (23, 28), None),
    (True, (28,), None),
    (True, (23, 24, 24, 28), None),
])
def test_ross_dated_close_qualification(monkeypatch, tmp_path, session, holiday, days, expected):
    now = datetime(2026, 12, 28, 9, 15, tzinfo=ZoneInfo("America/New_York"))
    monkeypatch.setattr(refs, "get_us_eastern_now", lambda: now)
    original = sessions.get_config
    holidays = {date(2026, 12, 25)} if holiday else set()
    monkeypatch.setattr(sessions, "get_config",
                        lambda key: holidays if key == "MARKET_HOLIDAYS" else original(key))

    class Provider:
        def get_daily_bars(self, identity, **kwargs):
            return [SimpleNamespace(date=f"202612{day}", close=day / 10, volume=1000)
                    for day in days]

    for _ in range(2):
        resolver = refs.CanonicalReferenceResolver(refs.PersistentReferenceCache(tmp_path / "cache.json"))
        result = resolver.resolve(
            identity=CandidateIdentity(symbol="FIXTURE", con_id=123), provider=Provider(),
            session_label=session, current_volume=5000, intraday_avg_volume_20d=None,
            current_last_price=2.8, rth_open_price=None, rth_close_price=None,
            ibkr_change_pct=None, persisted_pct_change=None)
        usable = expected is not None
        assert result.qualification_usable_reference is usable
        assert result.execution_usable_reference is usable
        assert result.reference_is_previous_completed_session is usable
        if usable:
            assert result.reference_price == expected / 10
        else:
            assert result.reference_degraded
