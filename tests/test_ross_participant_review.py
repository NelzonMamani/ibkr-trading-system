from test_ross_level1_pressure import book
from tools.ross.participant_review import concentration, inspect_stream


def test_concentration_is_descriptive():
    r = concentration([1]*98 + [51]*2)
    assert r["median"] == 1 and r["top_count"] == 2 and r["top_share"] == .51
    assert concentration([]) is None


def test_reloads_require_hits_and_do_not_create_orders():
    for price, expected in [(1, 1), (1.01, 0)]:
        trial = book([("last", price), ("bid_size", 5), ("bid_size", 50)]*2).trial
        r = inspect_stream(trial)
        assert len(r["possible_absorption"]) == expected
        assert "order" not in r and "signal" not in r


def test_grouping_preserves_side_price_and_interval():
    from tools.ross.participant_review import grouped_episodes
    from test_ross_level1_pressure import T, timedelta
    def flag(sec, side="bid", price="3.10"):
        return dict(observed_utc=(T+timedelta(seconds=sec)).isoformat(), side=side, price=price)
    groups = grouped_episodes(dict(possible_absorption=[
        flag(0), flag(.001, price="3.1"), flag(1, "ask"), flag(2, price="3.11"), flag(11)]))
    assert [e["detections"] for e in groups] == [2, 1, 1, 1]


def test_followup_rejects_missing_bids_and_feed_conflicts():
    from tools.ross.participant_review import response
    from test_ross_level1_pressure import T, timedelta
    event = dict(observed_utc=T.isoformat())
    ticks = [dict(received_utc=(T+timedelta(seconds=s)).isoformat(), field="bid",
                  value=str(100+s), market_data_type="1", broker_error="", feed_conflict="")
             for s in (0, 1, 3, 5)]
    assert response(event, ticks) == 500
    assert response(event, ticks[::3]) is None
    ticks[1]["feed_conflict"] = "True"
    assert response(event, ticks) is None
