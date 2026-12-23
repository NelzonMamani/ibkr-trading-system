import csv
from datetime import timedelta
import io
import json
from zipfile import ZipFile

import pytest
from test_ross_level1_pressure import T, book
from src.strategies.ross_momentum.observation_pulse import decode_print, validated_print
from tools.ross.print_review import volume_links


def tick(ms, price, total):
    t = T + timedelta(milliseconds=ms)
    return decode_print(
        f"{price};5;{int(T.timestamp()) * 1000 + ms};{total};1;true", t
    )[0]


def print_at(received_ms, total, *, market_ms=None, size=5):
    t = T + timedelta(milliseconds=received_ms)
    if market_ms is None:
        market_ms = received_ms
    return decode_print(
        f"1;{size};{int(T.timestamp()) * 1000 + market_ms};{total};1;true", t
    )[0]


def review(events):
    tape = book([(field, value) for _, field, value in events]).trial["tape"]
    for row, (received_ms, _, _) in zip(tape[4:], events):
        row["received_utc"] = (T + timedelta(milliseconds=received_ms)).isoformat()
    f = io.StringIO()
    w = csv.DictWriter(f, fieldnames=list(tape[0]))
    w.writeheader()
    w.writerows(tape)
    meta = dict(
        execution_allowed=False,
        quote_events_dropped=0,
        connection_epoch=1,
        quote_events=len(tape),
    )
    with ZipFile(io.BytesIO(), "w") as z:
        z.writestr("quote_events.csv", f.getvalue())
        return volume_links(z, meta)


def test_print_pressure():
    def measure(total, ms):
        p = book(
            [
                ("rt_volume", tick(400, "1.02", 100)),
                ("rt_volume", tick(500, "1", total)),
            ]
        )
        return p.at(T + timedelta(milliseconds=ms), 100)["falling_prints"]

    assert measure(105, 600)
    assert not measure(105, 500)
    assert not measure(104, 600)
    assert not measure(100, 600)


def test_false_clock():
    data = json.loads(tick(400, "1", 100))
    with pytest.raises(ValueError):
        validated_print(json.dumps(data), T)


@pytest.mark.parametrize(
    "delay,stream,expected", [(500, 4, 1), (2001, 4, 0), (500, 3, 0)]
)
def test_link(delay, stream, expected):
    tape = book(
        [("rt_volume", tick(400, "1", 100)), ("raw_volume", 100), ("raw_volume", 100)]
    ).trial["tape"]
    for r in tape[-2:]:
        r.update(
            received_utc=(T + timedelta(milliseconds=400 + delay)).isoformat(),
            stream_id=stream,
        )
    f = io.StringIO()
    w = csv.DictWriter(f, fieldnames=list(tape[0]))
    w.writeheader()
    w.writerows(tape)
    meta = dict(
        execution_allowed=False,
        quote_events_dropped=0,
        connection_epoch=1,
        quote_events=len(tape),
    )
    with ZipFile(io.BytesIO(), "w") as z:
        z.writestr("quote_events.csv", f.getvalue())
        out = volume_links(z, meta)
        assert out["counts"].get("matched_states", 0) == expected
        assert not out["unit_verified"]


def test_retrospective_delay_never_relabels_near_match():
    from tools.ross.print_review import state_delay

    rows = [
        (T, "rt_volume", 50),
        (T, "rt_volume", 100),
        (T, "raw_volume", 51),
        (T, "raw_volume", 99),
        (T + timedelta(seconds=12), "raw_volume", 100),
    ]
    result = state_delay(rows, [2, 5])
    assert result["exact_30s"] == 1 and not result["exact_2s"]
    assert result["native_plus_one"] == 1 and not result["native_minus_one"]
    assert result["state_change_gaps_over_2s"] == 1
    assert result["native_minus_print_median_seconds"] == 12


def test_ambiguous_and_expired_offsets():
    from tools.ross.print_review import state_delay

    rows = [
        (T, "rt_volume", 50),
        (T, "rt_volume", 100),
        (T, "raw_volume", 49),
        (T, "raw_volume", 51),
        (T + timedelta(seconds=31), "raw_volume", 100),
    ]
    result = state_delay(rows, [])
    assert not any(
        result[k] for k in ("exact_30s", "native_plus_one", "native_minus_one")
    )


def test_exact_delay_boundaries_are_inclusive_without_extending_freshness():
    from tools.ross.print_review import state_delay

    records = [
        (T, "rt_volume", 100),
        (T + timedelta(seconds=2), "raw_volume", 100),
        (T, "rt_volume", 200),
        (T + timedelta(seconds=30), "raw_volume", 200),
        (T, "rt_volume", 300),
        (T + timedelta(seconds=30, microseconds=1), "raw_volume", 300),
    ]
    result = state_delay(records, [])
    assert result["exact_30s"] == 2
    assert result["exact_2s"] == 1
    assert result["native_states"] == 3


def test_stale_duplicate_cannot_bridge_state_generations():
    result = review(
        [
            (400, "rt_volume", print_at(400, 100)),
            (500, "raw_volume", 105),
            (600, "rt_volume", print_at(600, 100, market_ms=-3000)),
            (700, "rt_volume", print_at(700, 105)),
        ]
    )
    assert result["counts"]["stale_rt_volume"] == 1
    assert result["counts"].get("matched_states", 0) == 0
    assert [row["generation"] for row in result["streams"]] == [0, 1]


def test_reset_cannot_match_a_pending_state_from_the_prior_generation():
    result = review(
        [
            (400, "rt_volume", print_at(400, 100)),
            (500, "rt_volume", print_at(500, 7)),
            (600, "raw_volume", 100),
        ]
    )
    assert result["counts"]["reset"] == 1
    assert result["counts"].get("matched_states", 0) == 0
    assert [row["generation"] for row in result["streams"]] == [0, 1]


def test_reset_and_stale_frames_do_not_contaminate_size_deltas():
    reset = review(
        [
            (400, "rt_volume", print_at(400, 100)),
            (500, "rt_volume", print_at(500, 105)),
            (600, "rt_volume", print_at(600, 7)),
            (700, "rt_volume", print_at(700, 12)),
        ]
    )
    assert reset["counts"]["reset"] == 1
    assert reset["counts"]["size_matches_delta"] == 2
    assert "size_differs" not in reset["counts"]
    assert [row["generation"] for row in reset["streams"]] == [0, 1]

    stale = review(
        [
            (400, "rt_volume", print_at(400, 100)),
            (500, "rt_volume", print_at(500, 105, market_ms=-3000)),
            (600, "rt_volume", print_at(600, 105)),
            (700, "rt_volume", print_at(700, 110)),
        ]
    )
    assert stale["counts"]["stale_rt_volume"] == 1
    assert stale["counts"]["size_matches_delta"] == 1
    assert "size_differs" not in stale["counts"]
    assert [row["generation"] for row in stale["streams"]] == [0, 1]


def test_callback_cadence_is_separate_from_changing_state_gap():
    result = review(
        [
            (400, "rt_volume", print_at(400, 100)),
            (1400, "rt_volume", print_at(1400, 100, size=0)),
            (2400, "rt_volume", print_at(2400, 100, size=0)),
            (3400, "rt_volume", print_at(3400, 105)),
        ]
    )
    assert result["counts"]["duplicate_rt_states"] == 2
    (stream,) = result["streams"]
    assert stream["state_change_gaps_over_2s"] == 1
    assert stream["longest_state_change_gap_s"] == 3
    assert stream["valid_callback_gaps_over_2s"] == 0
    assert stream["longest_valid_callback_gap_s"] == 1


def test_promotion_distinguishes_first_receipt_from_first_fresh_print():
    from tools.ross.print_review import promotion_review
    def at(s):
        return (T + timedelta(seconds=s)).isoformat()
    common = dict(symbol="XYZ", con_id=7, rank=4)
    events = [dict(common, stream_id=9, action="PROMOTE_RT", utc=at(0)),
              dict(common, stream_id=10, action="REQUEST", rt_requested=True, utc=at(.1), requested_utc=at(.1)),
              dict(common, stream_id=10, action="LEFT_GROUP", utc=at(60))]
    meta = dict(execution_allowed=False, connection_epoch=42, quote_events_dropped=0,
                stream_audit=dict(epoch=42, dropped=0, events=events))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow("symbol con_id stream_id requested_utc received_utc field value connection_epoch market_data_type broker_error feed_conflict".split())
    for stream, sec, age in [(9, 1, 0), (10, 2, -.25), (10, 3, 3), (10, 58, .2), (10, 61, 0)]:
        value = json.dumps(dict(market_ms=int((T.timestamp()+sec-age)*1000)))
        w.writerow(["XYZ", 7, stream, at(.1), at(sec), "rt_volume", value, 42, 1, "", ""])
    raw = io.BytesIO()
    with ZipFile(raw, "w") as z:
        z.writestr("quote_events.csv", buf.getvalue())
    with ZipFile(raw) as z:
        result, = promotion_review(z, meta)
        assert result["first_print_s"] == 2 and result["first_fresh_print_s"] == 58
        assert result["fresh"] == 1 and result["decoded"] == 3
        assert result["future_before_first_fresh"] == result["stale_before_first_fresh"] == 1
        meta["stream_audit"]["dropped"] = 1
        assert promotion_review(z, meta)[0]["state"] == "INCOMPLETE"
