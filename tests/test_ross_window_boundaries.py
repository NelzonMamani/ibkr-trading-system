from datetime import datetime, timezone
import pytest
from src.core.paper_release import _fresh
from src.strategies.ross_momentum.volume_review import evidence_at


@pytest.mark.parametrize("bad", [None, "unknown", datetime(2026, 1, 1)])
def test_invalid_paper_snapshot_is_stale(bad):
    assert not _fresh(bad)


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1", "3.5", "invalid", None])
def test_unusable_phase_totals_cannot_supply_volume(bad):
    at = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    p = dict(symbol="ABC", con_id=1, through_utc=at.isoformat(), available_utc=at.isoformat(),
             phase_volume="100", closed_minutes=1)
    assert evidence_at([p], p, at)["phase_volume"] == "100"
    assert evidence_at([dict(p, phase_volume=bad)], p, at) is None


@pytest.mark.parametrize("display,shares,state", [
    ("20.00M", 20000000, "PRECISION_UNCERTAIN"),
    ("20,000,001", 20000001, "CONFLICT"),
    ("20,000,000", 20000000, "AGREE_REVIEW_ONLY"),
])
def test_float_limit_preserves_precision(display, shares, state):
    from src.strategies.ross_momentum.observation_float import provider_pair_state
    a = dict(symbol="ABC", con_id=1, provider="FINVIZ", page_sha256="a"*64,
             url="https://finviz.com/stock?t=ABC", shares=20000000, display="20,000,000")
    b = dict(a, provider="YAHOO", page_sha256="b"*64, shares=shares, display=display,
             url="https://finance.yahoo.com/quote/ABC/key-statistics/")
    assert provider_pair_state(a, b, "ABC", 1) == state
    assert provider_pair_state(a, dict(b, con_id=2), "ABC", 1) == "UNAVAILABLE"
