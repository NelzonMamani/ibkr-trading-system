"""Authenticated historical evidence must back the exact selected denominator."""
import pytest

from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
from src.market_data.session_pct_change import compute_phase_aware_rvol
from src.strategies.ross_momentum.policy.contextual_selection import assess


@pytest.mark.parametrize("average, days, reason", [
    (400000, 20, "FAIL"),
    (4000, 20, "ROSS_RVOL_ADV20_VALUE_MISMATCH"),
    (400000, 10, "ROSS_RVOL_ADV20_WINDOW_MISMATCH"),
    (400000, True, "ROSS_RVOL_ADV20_WINDOW_MISMATCH"),
    (266, 20, "BASELINE_REVIEW"),
])
def test_shadow_rvol_uses_selected_daily_receipt(average, days, reason):
    stamp = "2026-12-15T16:00:00+00:00"
    scope = dict(con_id=4321, client_id=71, connection_epoch=3, server_version=226,
                 calibration_id="fixture", unit="SHARES")
    history = dict(scope, basis="IBKR_RTH_TRADES_DAILY", request_id=5, average=400000,
                   sample_count=20, end_received=True)
    tick = dict(scope, symbol="FIX", source="IBKR_NATIVE_TICK_SIZE", request_id=8,
                sdk_distribution=OFFICIAL_SDK_VERSION, session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                security_type="STK", currency="USD", primary_exchange="NASDAQ", tick_type=8,
                market_data_status="LIVE", raw_value=1500000, shares=1500000,
                unit_source="TWS_WATCHLIST_SHARE_COMPARISON", scanner_session="RTH_MID",
                market_timestamp_utc=stamp, received_at_utc=stamp)
    phase = compute_phase_aware_rvol(session_label="RTH_MID", session_volume=1500000, avg_volume_20d=average)
    row = dict(symbol="FIX", session="RTH_MID", quote_request_id=8, con_id=4321,
               volume_evidence=tick, adv20_volume_basis=history, quote_received_at_utc=stamp,
               volume=1500000, avg_volume_20d=average, average_daily_volume_window_days=days,
               expected_phase_volume=phase.expected_phase_volume, scanner_rvol=phase.rvol_phase)
    pillar = assess(row, {})["rvol"]
    assert pillar["reason"] == reason
    assert pillar["status"] == ("FAIL" if reason == "FAIL" else "INVALID")
    if reason == "FAIL":
        assert pillar["value"] == 3.75  # phase ratio 10.71 must not qualify
        assert phase.rvol_phase > 5
        row.update(volume=2000000, scanner_rvol=14.29)
        tick.update(raw_value=2000000, shares=2000000)
        assert assess(row, {})["rvol"]["status"] == "PASS"
        row["rvol_20d"] = 99
        assert assess(row, {})["rvol"]["reason"] == "DAILY_RVOL_MISMATCH"


@pytest.mark.parametrize("volume,average,expected,ratio", [
    (73048632, 60, 12.0, 6087386.0),
    (37138422, 133, 26.6, 1396181.28),
    (286762, 1412, 282.4, 1015.45),
])
def test_late_phase_tiny_baseline_remains_visible_under_unit_failure(volume, average, expected, ratio):
    # Reduced December 15 late-session examples. Raw counts have no unit authority.
    phase = compute_phase_aware_rvol(session_label="RTH_LATE", session_volume=volume,
                                     avg_volume_20d=average)
    assert (phase.expected_phase_volume, phase.rvol_phase) == (expected, ratio)
    row = dict(session="RTH_LATE", volume=volume, avg_volume_20d=average,
               expected_phase_volume=expected, scanner_rvol=ratio,
               data_quality_flags=["VOLUME_UNIT_UNVERIFIED"])
    pillar = assess(row, {})["rvol"]
    assert pillar["status"] == "INVALID"
    assert pillar["reason"] == "UNVERIFIED_UNITS"
    assert pillar["baseline_review"] is True
    assert assess(dict(row, data_quality_flags=[]), {})["rvol"]["reason"] == "BASELINE_REVIEW"


def test_tiny_baseline_preserves_contract_specific_volume_diagnostic():
    reason = "ROSS_VOLUME_CALIBRATION_CONTRACT_MISMATCH"
    row = dict(session="RTH_LATE", volume=73048632, avg_volume_20d=60,
               expected_phase_volume=12.0, scanner_rvol=6087386.0,
               data_quality_flags=["VOLUME_UNIT_UNVERIFIED"],
               volume_evidence={"unit_unverified_reason": reason})
    pillar = assess(row, {})["rvol"]
    assert pillar["status"] == "INVALID"
    assert pillar["reason"] == "UNVERIFIED_UNITS"
    assert pillar["unit_unverified_reason"] == reason
    assert pillar["baseline_review"] is True

    unknown = assess(dict(row, scanner_rvol=None), {})["rvol"]
    assert unknown["status"] == "UNKNOWN"
    assert "unit_unverified_reason" not in unknown
    assert unknown["baseline_review"] is True

    stale = assess(dict(row, data_quality_flags=[
        "VOLUME_UNIT_UNVERIFIED", "MD_STALE",
    ]), {})["rvol"]
    assert stale["status"] == "STALE"
    assert stale["reason"] == "MD_STALE"
    assert stale["volume_issue"] == "UNVERIFIED_UNITS"
    assert stale["unit_unverified_reason"] == reason


@pytest.mark.parametrize("volume,average,days", [(6715741, 47, 19), (78688, 306, 20)])
def test_december_16_unverified_native_values_never_pass(volume, average, days):
    phase = compute_phase_aware_rvol(session_label="RTH_LATE", session_volume=volume,
                                     avg_volume_20d=average)
    row = dict(session="RTH_LATE", volume=volume, avg_volume_20d=average,
               expected_phase_volume=phase.expected_phase_volume,
               average_daily_volume_window_days=days, scanner_rvol=phase.rvol_phase,
               data_quality_flags=["VOLUME_UNIT_UNVERIFIED"])
    result = assess(row, {})["rvol"]
    assert result["reason"] == "UNVERIFIED_UNITS" and result["baseline_review"]
    assert assess(dict(row, data_quality_flags=[]), {})["rvol"]["reason"] == "BASELINE_REVIEW"
