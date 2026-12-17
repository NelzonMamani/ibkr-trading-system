"""Scanner evidence quality in the observational policy only."""
from datetime import datetime, timezone

import pytest

from src.strategies.ross_momentum.policy.contextual_selection import compare
from ross_rvol_test_support import strict_rvol_receipts

_OBSERVED = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
_VOLUME_EVIDENCE, _ADV20_BASIS = strict_rvol_receipts(
    symbol="FIX", con_id=2, shares=600000, average=100000,
    request_id=5, observed_at=_OBSERVED,
)
ROW = dict(symbol="FIX", con_id=2, quote_request_id=5,
           last_price=2, pct_change=15, scanner_rvol=6,
           expected_phase_volume=100000, volume=600000, float_shares=1500000,
           catalyst_status="CONFIRMED", quote_received_at_utc="2026-12-15T12:00:00Z",
           float_source="DISCOVERY", float_asof="2026-12-08T12:00:00Z",
           rvol_status="RESOLVED", float_status="EXCELLENT_LOW_FLOAT",
           avg_volume_20d=100000, average_daily_volume_window_days=20,
           volume_evidence=_VOLUME_EVIDENCE, adv20_volume_basis=_ADV20_BASIS)


@pytest.mark.parametrize("pillar,patch,status,reason,strict", [
    ("float", dict(float_source="UNKNOWN"), "UNKNOWN", "FLOAT_SOURCE_MISSING", True),
    ("float", dict(float_asof="bad"), "UNKNOWN", "FLOAT_TIME_MISSING", True),
    ("float", dict(float_asof="2026-12-08T11:59:59Z"), "STALE", "FLOAT_CACHE_STALE", True),
    ("float", dict(float_asof="2026-12-15T12:00:01Z"), "INVALID", "FLOAT_AFTER_QUOTE", True),
    ("float", dict(float_status="UNKNOWN_FLOAT"), "UNKNOWN", "UNKNOWN", True),
    ("rvol", dict(rvol_status="UNKNOWN"), "UNKNOWN", "UNKNOWN", False),
    ("rvol", dict(adv20_resolved=False), "INVALID", "BASELINE_UNRESOLVED", False),
    ("rvol", dict(rvol_qualification_usable=False), "INVALID", "BASELINE_UNRESOLVED", False),
    ("rvol", dict(volume_evidence=None), "INVALID", "UNVERIFIED_UNITS", True),
    ("rvol", dict(data_quality_flags=["MD_STALE"]), "STALE", "MD_STALE", True),
    ("rvol", dict(quote_request_id=6), "INVALID", "VOLUME_REQUEST_MISMATCH", True),
])
def test_unusable_evidence_is_never_an_exception(pillar, patch, status, reason, strict):
    row = dict(ROW)
    if not strict:
        row.pop("volume_evidence")
        row.pop("adv20_volume_basis")
    result = compare(dict(row, **patch), dict(acquisition_health="healthy"))
    assert result["decision"] == "RECOVER_DATA"
    assert result["pillars"][pillar]["status"] == status
    assert result["pillars"][pillar]["reason"] == reason


def test_seven_day_boundary_is_inclusive():
    assert compare(ROW, dict(acquisition_health="healthy"))["decision"] == "STRICT_WATCH"
