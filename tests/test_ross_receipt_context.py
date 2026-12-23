import json
from zipfile import ZipFile
import pytest
from tools.ross.review_sessions import ordered_archives, receipt_context


def archive(path, minute, **override):
    meta = dict(run="r", connection_epoch=1, ny_date="2026-12-23", phase="RTH",
                collector_build="7.6-pulse", source_sha256="a"*64, execution_allowed=False,
                capture_start_utc=f"2026-12-23T15:{minute:02d}:00+00:00",
                capture_end_utc=f"2026-12-23T15:{minute+15:02d}:00+00:00",
                end_reason="ROTATE", quote_events_dropped=0, quote_events=0,
                pulse=dict(complete_tape=True, counts={}, invalid_prints_since_connect=0))
    meta.update(override)
    with ZipFile(path, 'w') as z:
        z.writestr("metadata.json", json.dumps(meta))
        z.writestr("quote_events.csv", "field\n")
    return path


def test_context_is_only_the_preceding_rotation(tmp_path):
    a = archive(tmp_path/"a.zip", 0)
    b = archive(tmp_path/"b.zip", 15)
    targets = ordered_archives([b])
    assert receipt_context(None, targets) == {}
    assert receipt_context(a, targets)["context_sha256"] == ordered_archives([a])[0][1]
    with pytest.raises(ValueError):
        receipt_context(b, targets)


@pytest.mark.parametrize("change", [dict(run="other"), dict(end_reason="LOW_SPACE"),
    dict(phase="PRE"), dict(source_sha256="other"), dict(connection_epoch=2),
    dict(quote_events_dropped=1), dict(quote_events=1), dict(execution_allowed=True),
    dict(capture_end_utc="2026-12-23T15:14:59+00:00")])
def test_never_borrow_unrelated_receipts(tmp_path, change):
    a = archive(tmp_path/"a.zip", 0, **change)
    b = archive(tmp_path/"b.zip", 15)
    with pytest.raises(ValueError):
        receipt_context(a, ordered_archives([b]))


def test_pre_rotation_references_are_diagnostic_only(tmp_path):
    from tools.ross.review_sessions import _require_paired_receipts
    path = archive(tmp_path/"boundary.zip", 15)
    with ZipFile(path, "a") as z:
        z.writestr("seconds.csv", "book_source,bid_received_utc\n"
                   "TICK_BID_ASK,2026-12-23T15:14:59+00:00\n"
                   "TICK_BID_ASK,2026-12-23T15:15:01+00:00\n")
    with ZipFile(path) as z:
        result = dict(liquidity=dict(metrics=dict(unverified_pairs=2), validation="INCOMPLETE_JOURNAL"))
        with pytest.raises(ValueError, match="unverified=2 references_before_start=1"):
            _require_paired_receipts(result, z, dict(capture_start_utc="2026-12-23T15:15:00+00:00"))
