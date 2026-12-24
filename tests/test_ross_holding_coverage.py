from datetime import datetime, timedelta, timezone
import json

from tools.ross.paper_bid_review import receipt_coverage, ReceiptStudy
from tools.ross.paper_experiments import review
from test_ross_receipt_review import simulate

T = datetime(2026,12,23,15,tzinfo=timezone.utc)
STREAM = dict(con_id=41, request=2, epoch=7)


def tick(seconds, price, **kwargs):
    now = T+timedelta(seconds=seconds)
    data = dict(STREAM, symbol="AAA", continuous=True, feed=1, confirmed=True,
                received_at=now.isoformat(), requested_at=T.isoformat(), feed_at=T.isoformat(),
                field="bid", tick_type=1, value=price)
    return 1, now, dict(data, **kwargs)


def run(tape, end):
    study = ReceiptStudy(T, "10", ".05")
    through = T+timedelta(seconds=end)
    initial = receipt_coverage(STREAM, tape, T, through, study=study)
    return initial, study.report(through)


def test_first_bid_then_outage_and_unobservable_target():
    first, data = run([tick(.2,10.05),tick(1.7,10.10),tick(4,10.15)],5)
    assert first["state"] == "TIMELY" and data["state"] == "GAPPED"
    assert data["max_gap_s"] == 2.3
    for n, expected in (("1",["TARGET","GAPPED","GAPPED"]),("2",["TARGET","TARGET","GAPPED"])):
        assert [x["state"] for x in data["thresholds"][n]["horizons"]["10"].values()] == expected


def test_interrupt_and_terminal_silence():
    _, data = run([tick(.2,10), tick(.3,10,interrupted=True), tick(.4,10.15)],1)
    assert data["state"] == "INTERRUPTED" and data["sources"]["bid"] == 1
    _, data = run([tick(.1,10),tick(.8,10,epoch=8),tick(3,10.15)],3)
    assert data["state"] == "GAPPED" and data["end_silence_s"] == 2.9
    assert data["thresholds"]["2"]["horizons"]["10"]["3"]["state"] == "CENSORED"


def test_linked_measurements_and_missing_fee_do_not_erase_hold(tmp_path):
    simulate(tmp_path,"no_fee")
    path, = tmp_path.glob("*.jsonl")
    rows = list(map(json.loads,path.read_text().splitlines()))
    rows[1]["data"].update(automatic=["AAA"], streams={"AAA":STREAM}, measurements={"AAA":{"rvol":6}})
    rows[2]["data"]["timeframe"] = "1m"
    pos = next(i for i,r in enumerate(rows) if r["event"]=="EXECUTION_OBSERVED" and r["data"]["side"]=="BOT")
    for index, (kind,d) in enumerate([("QUOTE_FIELD",tick((pos+1)/10,10.05)[2]),
                                       ("FOCUS_INVALIDATED",dict(STREAM,symbol="AAA")),
                                       ("QUOTE_FIELD",tick((pos+3)/10,10.15)[2])],1):
        rows.insert(pos+index,dict(rows[pos],event=kind,data=d))
    for i,row in enumerate(rows):
        row["received"] = (T+timedelta(seconds=i/10)).isoformat()
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    result = review(path)["receipt_review"]
    assert result["state"] == "MISSING_FEES" and not result["paper_ready"]
    assert result["entry_context"]["measurements"]["rvol"] == 6
    assert result["entry_context"]["timeframe"] == "1m"
    assert result["holding_coverage"]["state"] == "INTERRUPTED"
    assert result["holding_coverage"]["sources"]["bid"] == 1


def test_automatic_and_manual_same_setup_are_separate(tmp_path):
    from test_ross_paper_experiments import journal
    def bind(rows):
        rows[1]["data"].update(automatic=["AAA"], manual=["BBB"],
            contracts={"AAA":41,"BBB":42},
            streams={"AAA":dict(STREAM,epoch=1,request=1),
                     "BBB":dict(STREAM,epoch=1,con_id=42)})
        for row in rows:
            if row["event"]=="SIGNAL":
                row["data"]["timeframe"]="1m"
            elif row["event"]=="QUOTE_FIELD":
                row["data"].update(continuous=True, requested_at=row["data"]["feed_at"])
    data = review(journal(tmp_path, ("AAA","BBB"), mutate=bind))
    assert data["touch_entries"] == 2
    assert {(x["focus_source"], x["family"], x["timeframe"], x["entries"])
            for x in data["setup_studies"]} == {("MANUAL","ABCD","1m",1), ("AUTOMATIC","ABCD","1m",1)}


def test_supplemental_bid_requires_post_buy_exchange_time():
    def pair(s,second):
        value = dict(id=22, symbol="AAA", con_id=41, epoch=7, stream=2,
                     sent=T.isoformat(), received=(T+timedelta(seconds=s)).isoformat(),
                     second=int(T.timestamp())+second, bid="10.10", ask="10.11",
                     bid_size=10, ask_size=10)
        return tick(s,value,field="paired_book",tick_type="BidAsk",pair_request=22)
    first,data=run([pair(.1,0),pair(1.2,1)],2)
    assert first["first_bid_s"] == 1.2
    assert data["sources"]["paired_book"] == 1
    assert data["thresholds"]["2"]["horizons"]["10"]["2"]["state"] == "TARGET"


def test_delayed_delivery_cannot_hide_exposure():
    seq, _, data = tick(.6, 10)
    first, report = run([(seq, T+timedelta(seconds=2.3), data)], 2.4)
    assert first["first_bid_s"] == .6
    assert report["first_available_bid_s"] == 2.3
    assert not report["available_within_1s"]
    assert report["receipt_gap_s"] == 1.8
    assert report["state"] == "GAPPED" and report["max_gap_s"] == 2.3


def test_delay_before_later_bid_and_sale_boundary():
    seq, _, data = tick(1, 10)
    _, report = run([tick(.2, 10), (seq, T+timedelta(seconds=2.4), data)], 2.5)
    assert report["available_within_1s"] and report["max_gap_s"] == 2.2
    _, report = run([(seq, T+timedelta(seconds=2.4), data)], 2.4)
    assert report["first_available_bid_s"] is None


def test_global_focus_failure_cuts_off_late_receipts(tmp_path):
    simulate(tmp_path)
    path, = tmp_path.glob("*.jsonl")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[1]["data"].update(automatic=["AAA"], streams={"AAA":STREAM})
    pos = next(i for i,r in enumerate(rows) if r["event"]=="EXECUTION_OBSERVED")
    rows.insert(pos+1,dict(rows[pos],event="FOCUS_INTERRUPTED",data={"error":"TimeoutError"}))
    rows.insert(pos+2,dict(rows[pos],event="QUOTE_FIELD",data=tick((pos+2)/10,10.05)[2]))
    for i,row in enumerate(rows):
        row["received"]=(T+timedelta(seconds=i/10)).isoformat()
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    receipt=review(path)["receipt_review"]
    assert receipt["state"]=="CLOSED_RECEIPTS"
    assert receipt["holding_coverage"]["state"]=="INTERRUPTED"
    assert receipt["holding_coverage"]["sources"]["bid"]==0
    assert not receipt["paper_ready"]
