import json
from types import SimpleNamespace as NS
from src.core.ross_paper_focus import focus_evidence, identities
from tools.ross.paper_experiments import review
from test_ross_paper_experiments import journal, stamp


def test_freeze_facts():
    row = NS(symbol="AAA", con_id=41, rvol=3, halted=False, volume=0, float_shares=float("nan"),
             account="excluded", top_news_title="excluded")
    bound = identities([row])
    frozen = focus_evidence([row], bound)
    row.rvol = 99
    assert frozen["AAA"]["rvol"] == 3 and frozen["AAA"]["volume"] == 0
    assert frozen["AAA"]["float_shares"] is None and frozen["AAA"]["halted"] is False
    assert "excluded" not in json.dumps(frozen)
    assert focus_evidence([row, NS(symbol="AAA", con_id=41)], bound)["AAA"] == {"conflict": True}


def bind(rows):
    rows[1]["data"].update(contracts={"AAA":41}, streams={"AAA":dict(con_id=41,epoch=1,request=1)})
    for row in rows[3:-1]:
        row["data"]["continuous"] = True


def test_silent_stream_cannot_fall_back(tmp_path):
    def change(rows):
        bind(rows)
        rows[1]["data"]["streams"]["AAA"]["request"] = 42
    assert review(journal(tmp_path, mutate=change))["states"] == {"NO_FRESH_BOOK":1}


def test_entry_second_bid_breach(tmp_path):
    def change(rows):
        bind(rows)
        tick = json.loads(json.dumps(rows[5]))
        tick["received"] = tick["data"]["received_at"] = stamp(1.15)
        tick["data"]["value"] = 9.94
        rows.insert(6, tick)
    result = review(journal(tmp_path, mutate=change))
    row, = result["decisions"]
    assert row["state"] == "MATCHED"
    assert all(p["exit_utc"] == stamp(1.15) and p["gross_cents"] == -6 for p in row["policies"].values())
    assert result["paired"]["TRAIL_1R"]["stop_shortfalls"] == 1


def test_repeated_cross_and_distinct_reset(tmp_path):
    def change(rows):
        bind(rows)
        rows[2]["data"].update(bar_close_utc=stamp(-10), timeframe="10s")
        for cycle, close in (("cycle2",-10),("cycle3",0),("cycle4",-20),("cycle5",10)):
            for source in (rows[1],rows[2]):
                row = json.loads(json.dumps(source))
                row["received"] = stamp(.3)
                row["data"]["cycle"] = cycle
                if row["event"] == "SIGNAL":
                    row["data"]["bar_close_utc"] = stamp(close)
                rows.insert(-16,row)
    result = review(journal(tmp_path, mutate=change))
    assert result["states"] == {"MATCHED":2, "DUPLICATE_SIGNAL":1, "INVALID_SIGNAL_CLOCK":2}
    assert result["shared_entries"] == 1
    assert result["by_family"]["ABCD"]["FIXED_3R"]["wins"] == 1


def test_no_same_second_relaxation_for_snapshot_or_crossed_feed(tmp_path):
    def change(rows):
        tick = json.loads(json.dumps(rows[5]))
        tick["received"] = tick["data"]["received_at"] = stamp(1.15)
        tick["data"]["value"] = 9.94
        rows.insert(6, tick)
    def same_second_only(rows):
        change(rows)
        del rows[7:-1]
    row, = review(journal(tmp_path, mutate=same_second_only))["decisions"]
    assert row["state"] == "INCOMPLETE"
    assert row["policies"]["FIXED_2R"]["state"] == "OPEN_NO_OBSERVED_EXIT"

    def other_epoch(rows):
        change(rows)
        bind(rows)
        rows[6]["data"]["epoch"] = 2
    row, = review(journal(tmp_path, mutate=other_epoch))["decisions"]
    assert row["policies"]["FIXED_2R"]["exit_reason"] == "TARGET_2R"


def test_contract_change_does_not_repin_old_stream():
    from src.core.ross_paper_focus import PaperFocus
    pool = PaperFocus(None)
    pool.active[("AAA",41)] = NS(reqId=22, volumeConnectionEpoch=2)
    pool.pin("AAA",42)
    assert not pool.until
    assert pool.bindings({"AAA":42}) == {}
    assert pool.bindings({"AAA":41}) == {"AAA":{"con_id":41, "epoch":2, "request":22}}


def test_fresh_bid_with_stale_book_censors_comparison(tmp_path):
    def change(rows):
        bind(rows)
        for row in rows[3:-1]:
            row["data"]["requested_at"] = stamp(-1)
        # A transient crossed quote makes the two-sided book unavailable.
        import copy
        extra = []
        for t, source, value in ((1.10,4,9.93),(1.12,5,9.96),(1.14,5,9.94)):
            tick = copy.deepcopy(rows[source])
            tick["received"] = tick["data"]["received_at"] = stamp(t)
            tick["data"]["value"] = value
            extra.append(tick)
        rows[6:6] = extra
    result = review(journal(tmp_path, mutate=change))
    row, = result["decisions"]
    assert row["bid_review"]["state"] == "STOP_OBSERVED"
    assert row["bid_review"]["fill_inferred"] is False
    assert row["state"] == "PROTECTION_DIVERGED"
    assert not result["paired"]
