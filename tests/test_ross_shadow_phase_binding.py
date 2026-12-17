"""Diagnostic phase RVOL must belong to this session and volume snapshot."""
import pytest

from src.strategies.ross_momentum.policy.contextual_selection import compare


ROW = dict(symbol="FIX", session="PRE", avg_volume_20d=200000, volume=60000,
           expected_phase_volume=10000, scanner_rvol=6, rvol_phase=6,
           last_price=2, pct_change=15, float_shares=1500000, catalyst_status="CONFIRMED")
NEWS = dict(acquisition_health="healthy")


@pytest.mark.parametrize("patch,status,reason,diagnostic,decision", [
    (dict(scanner_rvol=50), "PASS", "PASS", "PHASE_RVOL_MISMATCH", "STRICT_WATCH"),
    (dict(volume=6000), "PASS", "PASS", "PHASE_RVOL_MISMATCH", "STRICT_WATCH"),
    (dict(rvol_phase=60), "PASS", "PASS", "PHASE_RVOL_MISMATCH", "STRICT_WATCH"),
    (dict(expected_phase_volume=20000, scanner_rvol=3, rvol_phase=3),
     "FAIL", "FAIL", "PHASE_BASELINE_MISMATCH", "REJECT"),
    (dict(session="RTH_OPEN"), "PASS", "PASS", "PHASE_BASELINE_MISMATCH", "STRICT_WATCH"),
    (dict(avg_volume_20d=True), "PASS", "PASS", "PHASE_INPUT_MISSING", "STRICT_WATCH"),
    (dict(avg_volume_20d=0), "PASS", "PASS", "PHASE_INPUT_MISSING", "STRICT_WATCH"),
    (dict(avg_volume_20d=None), "PASS", "PASS", "PHASE_INPUT_MISSING", "STRICT_WATCH"),
    (dict(session=None), "PASS", "PASS", "PHASE_INPUT_MISSING", "STRICT_WATCH"),
])
def test_phase_measurement_is_diagnostic_not_daily_rvol_authority(
        patch, status, reason, diagnostic, decision):
    result = compare(dict(ROW, **patch), NEWS)
    assert result["pillars"]["rvol"]["status"] == status
    assert result["pillars"]["rvol"]["reason"] == reason
    assert result["pillars"]["rvol"]["phase_diagnostic"] == diagnostic
    assert result["decision"] == decision


def test_elapsed_session_telemetry_does_not_override_phase():
    assert compare(dict(ROW, time_normalized_rvol=.7), NEWS)["decision"] == "STRICT_WATCH"


def test_phase_rounds_denominator_for_display_only():
    # 20000.09 * .05 is 1000.0045. Using display value 1000 changes the ratio.
    row = dict(ROW, avg_volume_20d=20000.09, expected_phase_volume=1000,
               volume=10000000, scanner_rvol=9999.96, rvol_phase=9999.96)
    assert compare(row, NEWS)["decision"] == "STRICT_WATCH"
