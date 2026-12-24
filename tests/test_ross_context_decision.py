import pytest
from tools.ross.context_decision import evaluate, compare


def trial(path, **changes):
    return dict(dict(execution_allowed=False, ask=100, bid=99, trigger=99, stop=90,
                     event_id="a",symbol="A", family="ABCD",
                     opening=dict(validated_path=path),
                     level_context=dict(state="READY", levels=dict(ema9=105), approaches=[])), **changes)


def test_confirm_failure_no_same_timestamp_or_gap():
    assert evaluate(trial([(1,98),(1,97)]))["state"]=="INCOMPLETE"
    assert evaluate(trial([(1,98),(1.2,97)]))["reason"]=="FAILED_BREAK"
    assert evaluate(trial([(1,98),(3.1,90)]))["state"]=="GAPPED"
    assert evaluate(trial([(1,98),(1.1,90)]))["reason"]=="INITIAL_STOP"
    assert evaluate(trial([(1,98),(1.2,97)],bid=98))["state"]=="INCOMPLETE"


def test_rejection_locks_only_on_next_bid():
    r=evaluate(trial([(1,105),(2,104),(3,99),(4,120)]))
    assert r["reason"]=="RAISED_STOP" and r["gross_cents"]==-1
    assert r["actions"][-2]["action"]=="PROTECT_REJECTION"
    assert not r["execution_allowed"] and not r["fill_inferred"]


def test_wait_for_confirmation_trail_and_stop():
    r=evaluate(trial([(1,100),(2,115),(3,105)],bid=98))
    assert [a["action"] for a in r["actions"]][:2]==["WAIT_FOR_BID_CONFIRMATION","CONFIRMED"]
    assert r["gross_cents"]==5
    assert evaluate(trial([(1,120)]))["reason"]=="TARGET"
    assert evaluate(trial([],level_context={"state":"IDLE_BAR"}))["state"]=="NO_CONTEXT"
    with pytest.raises(ValueError):
        evaluate(trial([(1,100),(.5,101)]))


def test_comparison_excludes_missing_or_gapped_control():
    row=trial([(1,98),(2,97)],callback_horizons={"30":dict(FIXED_2R=dict(state="GAPPED",gross_cents=-10))})
    assert compare([row])["30"]["delta_cents"] is None
    row["callback_horizons"]["30"]["FIXED_2R"]["state"]="OBSERVED"
    assert compare([row])["30"]["delta_cents"]==7


def test_delays_diagnosed_without_reusing_ambiguous_quotes():
    from tools.ross.context_decision import coverage
    def case(fields, clocks):
        return dict(opening=dict(first_bid_s=3, fields_first_2s=fields, paired_seconds_first_2s=clocks))
    report=coverage([case({"paired_book":3},{"prior":1,"ambiguous":2}),case({},{}),
                     case({"bid_size":1},{}),case({"bid":1},{}),{}])
    assert report["first_bid"]=={"AFTER_TWO":4,"NO_PROBE":1}
    assert report["delayed"]=={"MARKET_SECOND_NOT_AFTER_ENTRY":1,"NO_CALLBACK":1,
                               "NO_BID_PRICE_CALLBACK":1,"REVIEW_REJECTED_RECEIPT":1}


def test_caution_before_full_r_needs_context():
    path=[(1,105),(2,100)]
    plain=trial(path)
    assert evaluate(plain)["state"]=="INCOMPLETE"
    weak=trial(path)
    weak["level_context"]["approaches"]=[dict(slowing=True,volume_rising=False)]
    assert evaluate(weak)["gross_cents"]==0
    warning=trial(path,reversal={"state":"REVERSAL_WARNING"})
    assert evaluate(warning)["gross_cents"]==0


def test_bid_freshness_not_reset_at_entry():
    from tools.ross.context_decision import entry_clock
    from datetime import datetime,timezone,timedelta
    at=datetime(2026,12,23,15,tzinfo=timezone.utc)
    q=dict(bid_received_utc=(at-timedelta(seconds=.2)).isoformat(),
           book_source="TICK_BID_ASK",book_market_utc=(at-timedelta(seconds=1.6)).isoformat())
    assert entry_clock(at,q,.401)["stale_before_next_bid"]
    assert not entry_clock(at,q,.4)["stale_before_next_bid"]
    assert entry_clock(at,q,None)["stale_before_next_bid"] is None
    q["bid_received_utc"]=(at+timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError):
        entry_clock(at,q,1)


def test_rejected_control_does_not_enter_comparison():
    from tools.ross.context_decision import matched_controls
    group={k:dict(state="OBSERVED",gross_cents=1) for k in ("FIXED_2R","ADAPTIVE_TRAIL","FAILED_BREAK")}
    r=trial([(1,120)],callback_horizons={"120":group})
    assert matched_controls([r])[0]["contextual"]==20
    group["FAILED_BREAK"]["state"]="GAPPED"
    assert matched_controls([r])==[]


def test_future_handoff_only_stratifies_the_report():
    from tools.ross.context_decision import sensitivity
    group={k:dict(state="OBSERVED",gross_cents=1) for k in ("FIXED_2R","ADAPTIVE_TRAIL","FAILED_BREAK")}
    r=trial([(1,120)],callback_horizons={"120":group})
    ok=dict(r,entry_clock=dict(stale_before_next_bid=False),event_id="b")
    expired=dict(r,entry_clock=dict(stale_before_next_bid=True),event_id="c")
    assert evaluate(ok)==evaluate(expired)
    summary=sensitivity([ok,expired,r])
    assert [summary[k] for k in ("on_time","expired","unknown")]==[1,1,1]
    assert [x["event_id"] for x in summary["matched_on_time"]["120"]]==["b"]
