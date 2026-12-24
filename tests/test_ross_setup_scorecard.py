from copy import deepcopy

import pytest

from tools.ross.setup_scorecard import scorecard


def event(key, day, pnl, state="OBSERVED", family="ABCD"):
    def model(cents):
        return dict(state=state, gross_cents=cents, seconds=10, max_gap_s=4 if state=="GAPPED" else 1)
    outcomes={"FIXED_2R":model(1), "TRAIL":model(pnl)}
    return dict(lane="STREAM", symbol="AAA", event_id=key, execution_allowed=False,
                family=family,timeframe="1m",ask=100,stop=90,
                entry=f"2026-12-{day:02}T15:00:00+00:00",
                callback_horizons={str(h):outcomes for h in (30,60,120)})


def report(*rows):
    return dict(rows=list(rows),execution_allowed=False)


def test_duplicates_conflicts_and_hindsight():
    r=report(event("a",1,5),dict(event("b",2,9),lane="HINDSIGHT"))
    duplicate=deepcopy(r)
    assert scorecard([r,duplicate])["unique_signals"]==1
    duplicate["rows"][0]["ask"]=105
    with pytest.raises(ValueError):
        scorecard([r,duplicate])


def test_later_loss_does_not_change_prior_leader():
    data=report(event("c",3,-5),event("a",1,8),event("b",2,-50,"GAPPED"))
    card=scorecard([data])["cards"][0]
    assert card["indicative"]["leaders"]==["FIXED_2R"]
    assert card["covered"]["entries"]==2
    assert card["covered"]["models"]["TRAIL"]["delta_without_best"]==-6
    assert card["forward_checks"]==[dict(session="2026-12-03",model="TRAIL",
                                         training_entries=1,test_entries=1,delta_vs_2r=-6)]


def test_overlaps_removed_across_families_and_ties_preserved():
    data=report(event("a",1,1),event("b",1,4,family="BREAK"))
    cards=scorecard([data])["cards"]
    assert cards[0]["covered"]["leaders"]==["FIXED_2R","TRAIL"]
    assert cards[2]["started"]==1 and cards[3]["started"]==0
    assert not cards[3]["covered"]["leaders"]


def test_no_pair_after_tie_or_negative_result():
    a=event("a",1,1)
    b=event("b",2,-1)
    assert not scorecard([report(a,b)])["cards"][0]["forward_checks"]
    a["callback_horizons"]["30"]["FIXED_2R"]["gross_cents"]=-2
    a["callback_horizons"]["30"]["TRAIL"]["gross_cents"]=-1
    assert not scorecard([report(a,b)])["cards"][0]["forward_checks"]
