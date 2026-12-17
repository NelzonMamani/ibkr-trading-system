"""Authenticated historical evidence must back the exact selected denominator."""
from datetime import date, datetime, timedelta, timezone

import pytest

from src.ibkr.sdk_profile import OFFICIAL_SDK_VERSION
from src.market_data.session_pct_change import compute_phase_aware_rvol
from src.strategies.ross_momentum.policy.contextual_selection import assess
from ross_rvol_test_support import strict_rvol_receipts


@pytest.mark.parametrize("average, days, reason, status", [
    (400000, 20, "FAIL", "FAIL"),
    (300000, 20, "PASS", "PASS"),
    (4000, 20, "ROSS_RVOL_ADV20_VALUE_MISMATCH", "INVALID"),
    (400000, 10, "ROSS_RVOL_ADV20_WINDOW_MISMATCH", "INVALID"),
    (400000, True, "ROSS_RVOL_ADV20_WINDOW_MISMATCH", "INVALID"),
    (266, 20, "ROSS_RVOL_ADV20_VALUE_MISMATCH", "INVALID"),
])
def test_shadow_rvol_uses_selected_daily_receipt(average, days, reason, status):
    stamp = "2026-12-15T16:00:00+00:00"
    scope = dict(con_id=4321, client_id=71, connection_epoch=3, server_version=226,
                 calibration_id="fixture", unit="SHARES")
    identity = dict(symbol="FIX", con_id=4321, sec_type="STK", exchange="SMART",
                    primary_exchange="NASDAQ", trading_class="NMS", currency="USD",
                    local_symbol="FIX")
    history_average = 400000 if reason == "ROSS_RVOL_ADV20_VALUE_MISMATCH" else average
    history = dict(scope, basis="IBKR_RTH_TRADES_DAILY", request_id=5, average=history_average,
                   total_shares=history_average * 20,
                   sample_count=20, end_received=True, contract_identity=identity,
                   sdk_distribution=OFFICIAL_SDK_VERSION, request_duration="35 D",
                   request_end="", request_bar_size="1 day", request_what_to_show="TRADES",
                   request_use_rth=1, request_format_date=1, request_keep_up_to_date=False,
                   request_chart_options_empty=True, completed_at_utc=stamp,
                   selected_dates=tuple(
                       (date(2026, 11, 20) + timedelta(days=index)).isoformat()
                       for index in range(20)))
    tick = dict(scope, symbol="FIX", source="IBKR_NATIVE_TICK_SIZE", request_id=8,
                sdk_distribution=OFFICIAL_SDK_VERSION, session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE",
                security_type="STK", exchange="SMART", currency="USD", primary_exchange="NASDAQ",
                trading_class="NMS", local_symbol="FIX", tick_type=8,
                market_data_status="LIVE", raw_value=1500000, shares=1500000,
                unit_source="TWS_WATCHLIST_SHARE_COMPARISON", scanner_session="RTH_MID",
                market_timestamp_utc=stamp, received_at_utc=stamp)
    phase = compute_phase_aware_rvol(session_label="RTH_MID", session_volume=1500000, avg_volume_20d=average)
    row = dict(symbol="FIX", session="RTH_MID", quote_request_id=8, con_id=4321,
               volume_evidence=tick, adv20_volume_basis=history, quote_received_at_utc=stamp,
               volume=1500000, avg_volume_20d=average, average_daily_volume_window_days=days,
               expected_phase_volume=phase.expected_phase_volume, scanner_rvol=10.71,
               rvol_phase=10.71)
    pillar = assess(row, {})["rvol"]
    assert pillar["reason"] == reason
    assert pillar["status"] == status


def test_shadow_rvol_uses_exact_total_when_compatibility_average_has_remainder():
    observed_at = datetime(2026, 12, 15, 16, tzinfo=timezone.utc)
    evidence, basis = strict_rvol_receipts(
        symbol="FIX",
        con_id=4321,
        shares=2_500_000,
        average=400_000,
        total_shares=8_000_001,
        request_id=8,
        observed_at=observed_at,
        trading_class="NMS",
    )
    exact_rvol = (2_500_000 * 20) / 8_000_001
    row = dict(
        symbol="FIX",
        con_id=4321,
        session="RTH_MID",
        quote_request_id=8,
        quote_received_at_utc=observed_at.isoformat(),
        volume=2_500_000,
        avg_volume_20d=400_000,
        average_daily_volume_window_days=20,
        volume_evidence=evidence,
        adv20_volume_basis=basis,
        rvol_20d=exact_rvol,
    )

    pillar = assess(row, {})["rvol"]

    assert pillar["value"] == exact_rvol
    assert pillar["status"] == "PASS"
    assert pillar["reason"] == "PASS"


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
    assert unknown["status"] == "INVALID"
    assert unknown["reason"] == "UNVERIFIED_UNITS"
    assert unknown["unit_unverified_reason"] == reason
    assert unknown["baseline_review"] is True

    stale = assess(dict(row, data_quality_flags=[
        "VOLUME_UNIT_UNVERIFIED", "MD_STALE",
    ]), {})["rvol"]
    assert stale["status"] == "STALE"
    assert stale["reason"] == "MD_STALE"
    assert stale["volume_issue"] == "UNVERIFIED_UNITS"
    assert stale["unit_unverified_reason"] == reason
