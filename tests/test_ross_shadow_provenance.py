"""Scanner evidence quality in the observational policy only."""
import pytest

from src.strategies.ross_momentum.policy.contextual_selection import compare

ROW = dict(symbol="FIX", last_price=2, pct_change=15, scanner_rvol=6,
           expected_phase_volume=100000, volume=600000, float_shares=1500000,
           catalyst_status="CONFIRMED", quote_received_at_utc="2026-12-15T12:00:00Z",
           float_source="DISCOVERY", float_asof="2026-12-08T12:00:00Z",
           rvol_status="RESOLVED", float_status="EXCELLENT_LOW_FLOAT")


@pytest.mark.parametrize("pillar,patch,status", [
    ("float", dict(float_source="UNKNOWN"), "UNKNOWN"),
    ("float", dict(float_asof="bad"), "UNKNOWN"),
    ("float", dict(float_asof="2026-12-08T11:59:59Z"), "STALE"),
    ("float", dict(float_asof="2026-12-15T12:00:01Z"), "INVALID"),
    ("float", dict(float_status="UNKNOWN_FLOAT"), "UNKNOWN"),
    ("rvol", dict(rvol_status="UNKNOWN"), "UNKNOWN"),
    ("rvol", dict(adv20_resolved=False), "INVALID"),
    ("rvol", dict(rvol_qualification_usable=False), "INVALID"),
    ("rvol", dict(volume_evidence=None), "INVALID"),
    ("rvol", dict(data_quality_flags=["MD_STALE"]), "STALE"),
    ("rvol", dict(volume_evidence=dict(unit="SHARES", unit_source="TWS_WATCHLIST_SHARE_COMPARISON",
                                       shares=600000, raw_value=600000, request_id=5),
                  quote_request_id=6, con_id=2), "INVALID"),
])
def test_unusable_evidence_is_never_an_exception(pillar, patch, status):
    result = compare(dict(ROW, **patch), dict(acquisition_health="healthy"))
    assert result["decision"] == "RECOVER_DATA"
    assert result["pillars"][pillar]["status"] == status


def test_seven_day_boundary_is_inclusive():
    assert compare(ROW, dict(acquisition_health="healthy"))["decision"] == "STRICT_WATCH"
