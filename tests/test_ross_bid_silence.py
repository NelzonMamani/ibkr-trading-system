from datetime import datetime, timedelta, timezone
import pytest
from tools.ross.trigger_diagnostics import pair_diagnosis, silence_context, stream_boundary


def at(t):
    return datetime(2026, 12, 22, 15, tzinfo=timezone.utc) + timedelta(seconds=t)


@pytest.mark.parametrize(
    "bid,ask,expected",
    [
        (1, 1, "SEPARATE_FRESHNESS_WINDOWS"),
        (1, 0, "ASK_NOT_RECENT"),
        (0, 1, "BID_NOT_RECENT"),
        (0, 0, "NEITHER_RECENT"),
    ],
)
def test_pair_diagnosis(bid, ask, expected):
    clocks = dict(samples=2, bid=dict(fresh=bid), ask=dict(fresh=ask))
    assert pair_diagnosis(clocks) == expected
    assert pair_diagnosis(dict(clocks, paired=1)) == "BOTH_RECENT"
    assert pair_diagnosis({}) == "NO_SAMPLE"


@pytest.mark.parametrize(
    "kind,reason",
    [
        ("ask", "ASK_RECEIVED"),
        ("last", "TRADE_OR_VOLUME_RECEIVED"),
        ("raw_volume", "TRADE_OR_VOLUME_RECEIVED"),
        ("FAULT", "FEED_WARNING"),
        ("bid", "NO_CORROBORATING_CALLBACK"),
    ],
)
def test_other_updates_never_refresh_bid(kind, reason):
    j = [(at(0), at(-1), "bid"), (at(2), at(-1), kind)]
    (row,) = silence_context([], j, [at(i) for i in range(5)], at(0), at(4))
    assert row["reason"] == reason and row["seconds"] == 4
    assert stream_boundary(j, at(0), at(4)) == (at(2) if kind == "FAULT" else None)


def test_uncertain_heartbeat_and_resubscription():
    j = [(at(-1), at(-5), "bid"), (at(3), at(-5), "ask")]
    (row,) = silence_context([(at(2), 100)], j, [], at(0), at(6))
    assert row["reason"] == "HEARTBEAT_GAP" and row["seconds"] == 4
    j.append((at(4), at(1), "ask"))
    (row,) = silence_context([(at(2), 100)], j, [], at(0), at(6))
    assert row["reason"] == "SUBSCRIPTION_CHANGE"
    assert stream_boundary(j, at(0), at(6)) == at(4)
    assert stream_boundary(j, at(0), at(3)) is None


def test_ambiguous_or_missing_stream():
    for j in [[], [(at(0), at(-1), "ask"), (at(0), at(-3), "bid")], [(at(0), at(-1), "FAULT")]]:
        assert stream_boundary(j, at(0), at(3)) == at(0)
    with pytest.raises(ValueError):
        silence_context([], [], [], at(3), at(1))


def test_boundary_callback_not_counted_inside_silence():
    j = [(at(t), at(-1), "ask") for t in (0, 4, 5)]
    (row,) = silence_context([], j, [at(2)], at(0), at(4))
    assert row["ask_callbacks"] == 0 and not row["heartbeat_gap"]


def test_aggregate_counts_windows_once_per_reason():
    from tools.ross.review_sessions import aggregate

    e = dict(pair_diagnosis="BOTH_RECENT", bid_coverage={}, bid_gaps=[dict(reason="ASK_RECEIVED")] * 3)
    row = dict(
        phase="RTH",
        build="7.3-focus",
        seconds=20,
        liquidity=dict(clock={}, metrics={}),
        natural=dict(events=[e, dict(pair_diagnosis="NEITHER_RECENT")]),
    )
    (r,) = aggregate([row])
    assert r["pair_NEITHER_RECENT"] == r["bid_windows_with_ASK_RECEIVED"] == r["bid_windows"] == 1
