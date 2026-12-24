from datetime import datetime, timezone, timedelta
import json
import pytest

from src.core.paper_release import PaperRelease
from tools.ross.protection_study import experiments, frame_warning, downside_check
from tools.ross.paper_experiments import review
from test_ross_paper_release import _valid_prepared_entry
from test_ross_receipt_review import simulate
from test_ross_paper_experiments import journal, stamp, START
from test_ross_internal_study import bind


def test_cap_blocks_before_account_io(tmp_path):
    from src.core.ross_paper_journal import supervised_recording
    req,contract,order = _valid_prepared_entry()
    req.stop_loss_price = 9.99
    release = PaperRelease("DU100")
    with supervised_recording(tmp_path) as log:
        release.journal = log
        with pytest.raises(RuntimeError,match="INITIAL_RISK_EXCEEDED"):
            release.authorize(req,None,contract,order,START,None)
    assert "ENTRY_RISK_BLOCKED" in log.path.read_text()
    assert not release.attempted


def path(*points):
    return [(START+timedelta(seconds=t),p) for t,p in points]


def test_failure_needs_two_distinct_bids_below_break():
    early = experiments(START,100,90,99,path((.2,98),(.2,97),(.5,99),(.7,98),(1,97)))
    assert early["FAILED_BREAK"]["warning_s"] == 1
    assert early["FAILED_BREAK"]["gross_cents"] == -3
    for seq in (path((1,98),(4,97)),path((1,98),(1.1,89)),path((10,98),(11,98))):
        assert experiments(START,100,90,99,seq)["FAILED_BREAK"]["warning_s"] is None


def test_partial_and_breakeven_do_not_assume_stop_price():
    data = experiments(START,100,90,99,path((1,110),(2,98),(3,90)))
    assert data["HALF_OFF_AT_ONE"]["shares"] == 2
    assert data["HALF_OFF_AT_ONE"]["gross_cents"] == 4
    assert data["BE_ONE"]["gross_cents"] == -2
    assert data["BE_ONE_HALF"]["gross_cents"] == -10
    assert not any(r["execution_allowed"] for r in data.values())


def test_forecast_cannot_use_late_bars():
    end = int(START.timestamp())
    bars = {t:dict(start=t,ohlc=[10,10,9,9],volume=10,
                   received_utc=datetime.fromtimestamp(t+5,timezone.utc).isoformat())
            for t in range(end-300,end,5)}
    assert frame_warning(bars,START)["state"]=="REVERSAL_WARNING"
    bars[end-300]["received_utc"]=stamp(1)
    assert frame_warning(bars,START)["state"]=="UNAVAILABLE"
    assert downside_check(START,100,90,path((1,99),(4,90)))=="GAPPED"


def test_pair_rescues_missing_primary_but_never_stale_trade(tmp_path):
    def mutate(rows):
        bind(rows)
        for r in rows[3:-1]:
            r["data"]["requested_at"]=stamp(-1)
        del rows[4]
        r=rows[4]
        r["data"].update(field="paired_book",tick_type="BidAsk",pair_request=22,
            value=dict(id=22,symbol="AAA",con_id=41,stream=1,epoch=1,sent=stamp(0),
                       received=r["received"],second=int(START.timestamp())+1,
                       bid="9.99",ask="10",bid_size=5,ask_size=6))
    result=review(journal(tmp_path,mutate=mutate))["decisions"][0]
    assert result["entry_book_source"]=="TICK_BID_ASK"
    assert result["first_touch"]["protection"]["FAILED_BREAK"]["state"]=="NO_TRIGGER"
    def stale(rows):
        mutate(rows)
        rows[3]["data"]["value"]=stamp(-5)
        del rows[5:-1]
    assert review(journal(tmp_path,mutate=stale))["states"]=={"NO_FRESH_BOOK":1}


def test_ack_after_sale_is_not_protection(tmp_path):
    simulate(tmp_path)
    f,=tmp_path.glob("*.jsonl")
    rows=list(map(json.loads,f.read_text().splitlines()))
    a=next(r for r in rows if r["event"]=="ORDER_OBSERVED")
    b=next(r for r in rows if r["event"]=="EXECUTION_OBSERVED" and r["data"]["side"]=="SLD")
    a["data"],b["data"]=b["data"],a["data"]
    a["event"],b["event"]=b["event"],a["event"]
    f.write_text("".join(json.dumps(r)+"\n" for r in rows))
    assert review(f)["receipt_review"]["state"]=="MISSING_STOP_ACK"


def test_boundary_reaches_ordinary_account_checks(tmp_path,monkeypatch):
    from src.core.ross_paper_journal import supervised_recording
    req,contract,order = _valid_prepared_entry()
    release = PaperRelease("DU100")
    def deny(*args,**kwargs):
        raise RuntimeError("account checks reached")
    monkeypatch.setattr(release,"check_start",deny)
    with supervised_recording(tmp_path) as log:
        with pytest.raises(RuntimeError,match="RECORDING_SCOPE_REQUIRED"):
            release.authorize(req,None,contract,order,START,None)
        release.journal = log
        with pytest.raises(RuntimeError,match="account checks reached"):
            release.authorize(req,None,contract,order,START,None)
    assert not release.attempted
