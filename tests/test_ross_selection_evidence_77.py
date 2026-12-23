from unittest.mock import Mock, patch
import pytest
from src.strategies.ross_momentum import observer_float_cache as cache
from src.strategies.ross_momentum.observation_selection import _VETO

GOOD = dict(provider="YAHOO", shares=20000, status="OK", received_utc="2026-01-01T00:00:00+00:00")


@pytest.mark.parametrize("override", [{"received_utc": None}, {"received_utc": "bad"},
                                      {"requested_utc": "2026-01-01T00:00:01+00:00"}])
def test_invalid_clock_finishes_reservation(tmp_path, override):
    fetch = Mock(side_effect=[dict(GOOD, **override), GOOD])
    path = tmp_path / "db"
    with patch.object(cache.time, "time", return_value=1767225600) as clock:
        for _ in range(2):
            assert cache.lookup("YAHOO", "XYZ", 42, fetch, path=path)["status"] == "INVALID_CLOCK"
        clock.return_value += 2
        assert cache.lookup("YAHOO", "ABC", 43, fetch, path=path)["shares"] == 20000
        clock.return_value -= 3
        assert cache.lookup("YAHOO", "ABC", 43, fetch, path=path)["status"] == "INVALID_CLOCK"
        assert fetch.call_count == 2


@pytest.mark.parametrize("event", ["REVERSE STOCK SPLIT", "REVERSE SHARE SPLIT", "OFFERINGS"])
def test_mixed_catalyst(event):
    assert _VETO.search("XYZ WINS CONTRACT AND ANNOUNCES " + event)
    assert not _VETO.search("XYZ WINS CONTRACT")
