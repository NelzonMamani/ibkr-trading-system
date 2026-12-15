"""Preserve scanner quote-time rejection across shadow comparison."""
import pytest

from src.strategies.ross_momentum.policy.contextual_selection import compare


@pytest.mark.parametrize("flag,drop,status", [
    ("MD_TIMESTAMP_FUTURE", "DROP_FUTURE_MARKET_DATA", "INVALID"),
    ("MD_TIMESTAMP_UNKNOWN", "DROP_UNKNOWN_MARKET_TIMESTAMP", "UNKNOWN"),
    ("MD_STALE", "DROP_STALE_MARKET_DATA", "STALE"),
])
@pytest.mark.parametrize("field", ["data_quality_flags", "drop_reason", "focus_drop_reason"])
def test_scanner_time_rejections_cannot_promote_shadow_candidate(flag, drop, status, field):
    row = dict(symbol="FIX", last_price=2, pct_change=15, scanner_rvol=6,
               expected_phase_volume=100000, volume=600000, float_shares=1500000,
               catalyst_status="CONFIRMED")
    news = dict(acquisition_health="healthy")
    assert compare(row, news)["decision"] == "STRICT_WATCH"
    row[field] = [flag] if field == "data_quality_flags" else drop
    result = compare(row, news)
    assert result["decision"] == "RECOVER_DATA"
    assert result["missing"] == ["price", "gain", "rvol"]
    for pillar in result["missing"]:
        assert result["pillars"][pillar]["status"] == status
    assert not result["shadow_focus"]


def test_shadow_ledger_preserves_authoritative_stage_and_original_rows(capsys):
    import json
    from copy import deepcopy
    from src.strategies.ross_momentum.policy.contextual_selection import emit_snapshot

    rows = [dict(symbol="EARLY", last_price=2, pct_change=15),
            dict(symbol="PRICE"), dict(symbol="PROMOTED", focus_drop_reason="DROP_NO_CATALYST")]
    ledger = dict(EARLY="DROP_FUTURE_MARKET_DATA", PRICE="DROP_PRICE_MIN", PROMOTED="DROP_PRICE_MIN")
    before = deepcopy((rows, ledger))
    emit_snapshot(rows, rows[2:], [], {}, mode="READ_ONLY", policy="ROSS_MOMENTUM",
                  strategy="ross_momentum", mock=False, cycle=2, drop_ledger=ledger)
    results = [json.loads(s.split(" ", 1)[1]) for s in capsys.readouterr().out.splitlines()
               if s.startswith("[ROSS][SHADOW_V1] ")]
    assert [r["actual_drop"] for r in results] == [
        "DROP_FUTURE_MARKET_DATA", "DROP_PRICE_MIN", "DROP_NO_CATALYST"]
    assert results[0]["pillars"]["price"]["status"] == "INVALID"
    assert (rows, ledger) == before
