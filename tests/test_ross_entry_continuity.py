from datetime import datetime, timedelta, timezone
import pytest
from tools.ross.entry_continuity import first_candidate, summarize
from tools.ross.paper_experiments import review
from test_ross_paper_experiments import journal, stamp

T = datetime(2026,12,23,15,tzinfo=timezone.utc)


def book(at, side, request=1, market=None):
    q=dict(bid_received_utc=stamp(side), ask_received_utc=stamp(at), stream_id=request,
           requested_utc=stamp(-10))
    if market is not None:
        q.update(book_source="TICK_BID_ASK", book_market_utc=stamp(market))
    return T+timedelta(seconds=at), 99, 100, q


def test_entry_rules_never_choose_a_later_price_after_qualification():
    books=[book(1.4,.1), book(2,1.5,market=0), book(3,2),book(4,4)]
    for policy, index in (("BASE",0),("ONE_SECOND",2),("POST_SIGNAL",0)):
        assert first_candidate(books,T,T+timedelta(seconds=10),policy)==books[index]
    assert first_candidate(books[1:],T,T+timedelta(seconds=3),"POST_SIGNAL") is None
    assert first_candidate([books[0],book(2,2,2)],T,T+timedelta(seconds=5),"ONE_SECOND") is None


@pytest.mark.parametrize("kind,blocked", [("FOCUS_INVALIDATED",True),("FOCUS_RETIRED",True),
                                         ("FOCUS_INTERRUPTED",True),("FOCUS_STARTUP_TIMEOUT",False)])
def test_late_callbacks_cannot_supply_shadow_entry(tmp_path,kind,blocked):
    def mutate(rows):
        fields=dict(symbol="AAA",con_id=41,request=1,epoch=1)
        rows[1]["data"].update(contracts={"AAA":41},streams={"AAA":fields})
        for row in rows:
            if row["event"]=="QUOTE_FIELD":
                row["data"].update(continuous=True,requested_at=stamp(0))
        rows.insert(2,dict(rows[1],event="FOCUS_OPENED",data=fields))
        rows.insert(4,dict(rows[1],event=kind,data=fields,received=stamp(.3)))
    r=review(journal(tmp_path,mutate=mutate))
    assert r["execution_allowed"] is False
    assert r["coverage"][0]["bid_count"]==(0 if blocked else 5)
    assert (r["decisions"][0]["state"]=="NO_FRESH_BOOK")==blocked


def test_paired_bid_age_does_not_restart_at_delivery():
    from tools.ross.paper_bid_review import ReceiptStudy, receipt_coverage
    from test_ross_holding_coverage import STREAM, tick
    study=ReceiptStudy(T,"10",".05")
    v=dict(id=22,symbol="AAA",con_id=41,stream=2,epoch=7,second=int(T.timestamp())+1,
           received=stamp(1.9),sent=stamp(0),bid="10",ask="10.01",bid_size=10,ask_size=10)
    tape=[tick(1.9,v,field="paired_book",tick_type="BidAsk",pair_request=22)]
    end=T+timedelta(seconds=3.2)
    assert receipt_coverage(STREAM,tape,T,end,study=study)["state"]=="TIMELY"
    report=study.report(end)
    assert report["receipt_gap_s"]==1.9
    assert report["end_evidence_age_s"]==2.2
    assert report["state"]=="GAPPED" and report["max_gap_s"]==2.2


def test_clock_trial_counts_missed_handoffs_and_added_risk():
    def row(base, one):
        return {"clock_trials":{"policies":{"BASE":base, "ONE_SECOND":one, "POST_SIGNAL":base}}}
    ok=dict(state="HANDOFF",risk_cents=5)
    expired=dict(state="EXPIRED",risk_cents=4)
    report=summarize([row(ok,dict(state="NO_BOOK")),row(expired,ok)])["ONE_SECOND"]
    assert report==dict(states={"NO_BOOK":1,"HANDOFF":1}, matched=1, restored=1, lost=1, higher_risk=1)
