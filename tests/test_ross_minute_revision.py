"""Historical revisions remain separate from as-of selection and native calibration."""

from datetime import datetime, timezone, timedelta
from io import BytesIO
import json
from zipfile import ZipFile
import pytest
from src.strategies.ross_momentum.volume_review import review, reconcile_minutes, evidence_at

BASE = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc)
START = int(BASE.timestamp())


def clock(offset):
    return (BASE + timedelta(seconds=offset)).isoformat()


def segment(raw, offset):
    meta = dict(
        phase="RTH",
        execution_allowed=False,
        ny_date="2026-12-22",
        connection_epoch=(START - 10) * 10**9,
        capture_start_utc=clock(offset - 30),
        capture_end_utc=clock(offset + 10),
    )
    minute = dict(
        kind="minute",
        symbol="ABC",
        con_id=42,
        state="COMPLETE",
        what="TRADES",
        bar_size="1 min",
        use_rth=0,
        format_date=2,
        requested_utc=clock(offset - 1),
        ended_utc=clock(offset + 1),
        items=[dict(date=str(START), received_utc=clock(offset), volume=raw)],
    )
    with ZipFile(BytesIO(), "w") as z:
        z.writestr("metadata.json", json.dumps(meta))
        z.writestr("history.json", json.dumps([minute]))
        return dict(day=meta["ny_date"], phase=meta["phase"], volume=review(z))


def stream():
    return dict(
        day="2026-12-22",
        phase="RTH",
        connection_epoch=1,
        activity=[dict(request_id=1, symbol="ABC", con_id=42, end=START + 60, previous=30, current=50)],
    )


def trace(*segments):
    result = reconcile_minutes([stream(), *segments])
    assert result["counts"] == {"conflict": 1} and not result["comparisons"]
    return result["conflicts"][0]["history_trace"]


def test_revision_receipts_across_segments_are_retrospective():
    first = segment("90", 63)
    second = segment("80", 88)
    before = json.dumps(first)
    result = trace(second, first, second)
    assert result["state"] == "ORDERED" and result["changes"] == 1
    assert [r["received_utc"] for r in result["events"]] == [clock(63), clock(88)]
    assert [r["reports"][0]["matches_stream"] for r in result["events"]] == [False, True]
    assert result["events"][1]["reports"][0]["available_utc"] == clock(89)
    assert json.dumps(first) == before
    assert (
        evidence_at(
            first["volume"]["points"], dict(symbol="ABC", con_id=42), BASE + timedelta(seconds=65)
        )["phase_volume"]
        == "90"
    )


def test_ties_not_revisions():
    result = trace(segment("80", 65), segment("70", 65))
    assert result["state"] == "AMBIGUOUS_ORDER" and result["changes"] is None
    assert len(result["events"]) == 1


def test_legacy_witnesses_remain_supported():
    old = segment("77", 65)
    del old["volume"]["minute_receipt_times"]
    result = trace(old, segment("80", 76))
    assert result["state"] == "MISSING_RECEIPTS" and result["changes"] is None


def test_invalid_time_arrays_fail_closed():
    bad = segment("90", 65)
    for wrong in ([], [(clock(58), clock(60))], [(clock(67), clock(66))]):
        bad["volume"]["minute_receipt_times"] = wrong
        with pytest.raises(ValueError):
            reconcile_minutes([bad])


def test_eventual_positive_does_not_remove_original_conflict():
    first = segment("90", 63)
    correction = segment("80", 88)
    result = reconcile_minutes([stream(), first, correction, correction])
    assert result["retrospective_positive"] == dict(uncontested=0, corrected=1, total=1)
    assert result["counts"] == {"conflict": 1} and not result["comparisons"]
    later = segment("79", 89)  # The fixture retains only the preceding 30 seconds.
    assert later["volume"]["minute_witnesses"]
    revised_again = reconcile_minutes([stream(), first, correction, later])
    assert revised_again["retrospective_positive"]["total"] == 0
    assert reconcile_minutes([stream(), correction])["retrospective_positive"]["uncontested"] == 1
