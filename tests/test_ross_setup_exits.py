from datetime import datetime, timedelta, timezone

import pytest

from tools.ross.setup_exits import bid_grid, study, summary

T = datetime(2026,12,23,15,tzinfo=timezone.utc)


def grid(*points, horizon=120):
    return bid_grid(T,100,90,[(T+timedelta(seconds=t),b) for t,b in points],horizon)


def test_trail_locks_gain_on_reversal_before_two_r():
    p=grid((1,110),(2,119),(3,109),(4,100),(5,90))
    assert len(p)==13
    assert p["TRAIL_1R_BY_1R"]["gross_cents"]==9
    assert p["FIXED_2R"]["gross_cents"]==-10
    assert p["BREAKEVEN_2R"]["gross_cents"]==0


def test_trend_then_gap_uses_next_observed_bid():
    p=grid((1,120),(2,130),(5,95))
    assert p["FIXED_2R"]["gross_cents"]==20
    assert p["FIXED_3R"]["gross_cents"]==30
    assert p["TRAIL_1R_BY_1R"]["state"]=="GAPPED"
    assert p["TRAIL_1R_BY_1R"]["gross_cents"]==-5
    assert p["TRAIL_1R_BY_1R"]["active_stop"]==120


def test_timeout_censor_and_noncausal_bids():
    assert grid((29,109),(30,111),horizon=30)["TRAIL_1R_BY_1R"]["reason"]=="TIMEOUT"
    assert grid((1,111),(61,100),horizon=30)["FIXED_2R"]["gross_cents"] is None
    with pytest.raises(ValueError):
        grid((1,109),(.5,100))


def test_missing_book_cannot_be_repaired_from_hindsight():
    t=dict(symbol="XYZ",con_id=41,event_id="a",family="ABCD",timeframe="1m",
           bar_close_utc=T.isoformat(),decision=(T+timedelta(seconds=15)).isoformat(),
           stop_cents=90,trigger_cents=100)
    assert study(t,[], "STREAM",[])["state"]=="NO_BOOK"
    assert study(t,[], "HISTORICAL_DECISION",[])["state"]=="LATE_OR_MISSING"


def test_gaps_and_historical_rows_are_separate():
    def row(lane,bids):
        return dict(lane=lane,ask=100,stop=90,callback_horizons={str(h):bids for h in (30,60,120)})
    out=summary([row("STREAM",grid((1,90))),row("STREAM",grid((4,130),(5,115),(6,90))),
                 row("HINDSIGHT",grid((1,110),(2,90))),row("STREAM",grid((1,110)))])
    s=out["STREAM"]["120"]
    assert (s["started"],s["complete"],s["covered"])==(3,2,1)
    assert s["models"]["FIXED_2R"]["observed_only_cents"]==-10
    assert s["models"]["FIXED_2R"]["indicative_cents"]==20


def test_same_symbol_repeated_setup_waits_for_slowest_exit():
    from tools.ross.setup_exits import sequential
    def event(name,offset):
        path=grid((1,120),(5,90))
        return dict(lane="STREAM",event_id=name,entry=(T+timedelta(seconds=offset)).isoformat(),
                    ask=100,stop=90,callback_horizons={str(h):path for h in (30,60,120)})
    run=sequential([event("later",6),event("first",0),event("overlap",3)])
    assert run["120"]["excluded_overlaps"]==["overlap"]
    assert run["120"]["event_ids"]==["first","later"]
