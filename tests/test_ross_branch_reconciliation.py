"""Prevent stacked research PRs from weakening the current P01 admission contract."""
from datetime import datetime, timedelta, timezone, time
import pytest
from ross_rvol_test_support import strict_rvol_receipts
from src.scanner.scanner_runner import _strict_ross_rvol_20d
from src.strategies.ross_momentum.policy.contextual_selection import replay_watchlist
from src.market_data.reference_resolver import _completed_display, HistoricalDailyBar


@pytest.mark.parametrize("hour", [1, 6, 16])
@pytest.mark.parametrize("extra", [0, 1])
def test_contract_and_exact_denominator_across_ny_midnight(hour, extra):
    at = datetime(2026, 12, 22, hour, tzinfo=timezone.utc)
    tick, basis = strict_rvol_receipts(symbol="ABC", con_id=42, shares=2000000, average=400000,
                                      request_id=11, observed_at=at, total_shares=8000000+extra)
    row = dict(symbol="ABC", con_id=42, volume_evidence=tick, adv20_volume_basis=basis,
               volume=2000000, avg_volume_20d=400000, average_daily_volume_window_days=20,
               quote_request_id=11)
    value, issue = _strict_ross_rvol_20d(row, sim_clock=at)
    assert issue is None and value == 40000000/(8000000+extra)
    assert (value >= 5) == (extra == 0)
    for change in [dict(con_id=None), dict(con_id=42.), dict(con_id_is_synthetic=True), dict(symbol="")]:
        assert _strict_ross_rvol_20d(dict(row, **change), sim_clock=at)[0] is None


def test_ambiguous_watch_symbol_cannot_share_inputs():
    rows = [dict(symbol="ABC", con_id=cid) for cid in (123, 456)]
    result = replay_watchlist(rows, [], {}, {}, as_of=datetime.now(timezone.utc))
    assert len(result) == 2
    assert all(r["replay_status"] == "AMBIGUOUS_SYMBOL" and not r["execution_allowed"] for r in result)


def test_configured_early_close(monkeypatch):
    from src.config import config_resolver
    at = datetime(2026, 12, 22, 18, tzinfo=timezone.utc)
    config = dict(MARKET_HOLIDAYS=[], MARKET_HALF_DAYS=[at.date()], MARKET_EARLY_CLOSE_TIME=time(13))
    monkeypatch.setattr(config_resolver, "get_config", config.get)
    bars = [HistoricalDailyBar(d, 2., 1000) for d in ("2026-12-22", "2026-12-21", "2026-12-18")]
    assert _completed_display(bars, at)["completed_date"] == "2026-12-22"
    assert _completed_display(bars, at-timedelta(seconds=1))["completed_date"] == "2026-12-21"
