"""Offline cross-receipt regressions at the Ross PAPER volume boundary."""
from datetime import datetime, timedelta, timezone

import pytest

from src.domain.volume_evidence import ross_entry_volume_rejection
from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION


@pytest.mark.parametrize("side,patch,expected", [
    ("tick", {"primary_exchange": []}, "ROSS_VOLUME_SOURCE_UNSUPPORTED"),
    ("tick", {"sdk_distribution": {}}, "ROSS_VOLUME_SOURCE_UNSUPPORTED"),
    ("history", {"con_id": 4322}, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
    ("history", {"client_id": 72}, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
    ("history", {"server_version": 225}, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
    ("history", {"calibration_id": "different"}, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
    ("history", {"end_received": 1}, "ROSS_RVOL_ADV20_BASIS_MISMATCH"),
    ("history", {"unit": "LOTS"}, "ROSS_RVOL_ADV20_UNIT_UNVERIFIED"),
    ("tick", {"unit": "LOTS"}, "ROSS_VOLUME_UNIT_UNVERIFIED"),
    ("tick", {"shares": 150_000_000}, "ROSS_VOLUME_UNIT_UNVERIFIED"),
    ("tick", {"calibration_id": None}, "ROSS_VOLUME_CALIBRATION_UNAVAILABLE"),
    ("tick", {"symbol": "OTHER"}, "ROSS_VOLUME_SCOPE_MISMATCH"),
])
def test_one_changed_fact_cannot_join_current_shares_to_daily_history(monkeypatch, side, patch, expected):
    monkeypatch.setenv("ROSS_PAPER_RELEASE_ENABLED", "1")
    stamp = datetime.now(timezone.utc).isoformat()
    common = dict(con_id=4321, client_id=71, connection_epoch=3, server_version=226,
                  calibration_id="fixture", unit="SHARES")
    completed = datetime.fromisoformat(stamp)
    identity = dict(symbol="FIX", con_id=4321, sec_type="STK", exchange="SMART",
                    primary_exchange="NASDAQ", trading_class="NMS", currency="USD",
                    local_symbol="FIX")
    history = dict(common, basis="IBKR_RTH_TRADES_DAILY", request_id=5, average=400000,
                   total_shares=8_000_000,
                   sample_count=20, end_received=True, contract_identity=identity,
                   sdk_distribution=OFFICIAL_SDK_VERSION, request_duration="35 D",
                   request_end="", request_bar_size="1 day", request_what_to_show="TRADES",
                   request_use_rth=1, request_format_date=1, request_keep_up_to_date=False,
                   request_chart_options_empty=True, completed_at_utc=stamp,
                   selected_dates=tuple(
                       (completed.date() - timedelta(days=28 - index)).isoformat()
                       for index in range(20)))
    tick = dict(common, symbol="FIX", source="IBKR_NATIVE_TICK_SIZE", request_id=8,
                sdk_distribution=OFFICIAL_SDK_VERSION, session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                security_type="STK", exchange="SMART", currency="USD", primary_exchange="NASDAQ",
                trading_class="NMS", local_symbol="FIX", tick_type=8,
                market_data_status="LIVE", raw_value=1500000, shares=1500000,
                unit_source="TWS_WATCHLIST_SHARE_COMPARISON", scanner_session="PRE",
                market_timestamp_utc=stamp, received_at_utc=stamp, scanner_execution_eligible=True,
                adv20_volume_basis=history)
    intent = dict(symbol="FIX", strategy_name="ross_momentum", volume_evidence=tick)
    owner = dict(con_id=4321, client_id=71, connection_epoch=3)
    assert ross_entry_volume_rejection(intent, "PAPER", **owner) is None
    (history if side == "history" else tick).update(patch)
    assert ross_entry_volume_rejection(intent, "PAPER", **owner) == expected
