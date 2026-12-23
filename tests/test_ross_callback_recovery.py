"""Receipt safety for recorded P01 incidents. No broker calls."""
from dataclasses import replace
import pytest
from test_ross_protective_bid import arm, tick, at
from src.strategies.ross_momentum.three_engine_replay import ActiveTrading, Snapshot, ExitReceipt, ExitRecovery
from src.strategies.ross_momentum.observation_replay import usable

@pytest.mark.parametrize("symbol,cid,entry,stop,mark,delay", [
    ("UAMY",30217686,295,293,292,7.67693),
    ("VBIO",949785966,223,221,218,88.306406),
])
def test_pending_restart(symbol,cid,entry,stop,mark,delay):
    w=arm(None,symbol,cid,entry,stop)
    r=tick(delay,symbol=symbol,con_id=cid,value=str(mark/100))
    signal=w.on_callback(r,now=at(delay))
    assert signal["recovery_state"]=="AWAITING_VERIFIED_RECEIPT"
    assert float(signal["shortfall_cents"])==stop-mark
    assert not w.on_callback(r,now=at(delay))
    a=w.account
    saved=a.disconnect()
    def restore(update):
        return ActiveTrading.resume_owned(a.selection,None,saved,{w.key:update})
    snap=Snapshot(w.stock,1,0,1,stop,w.trade.fills.copy())
    receipt=ExitReceipt(w.key,0,1,snap,0,1,False,"CLEAR",True)
    with pytest.raises(ValueError):
        restore(ExitRecovery(receipt,at(delay-.01)))
    with pytest.raises(ValueError):
        restore(ExitRecovery(replace(receipt,verified=False),at(delay+1)))
    pending=restore(ExitRecovery(receipt,at(delay+1)))
    assert pending.trades[w.key].owned==1 and pending.trades[w.key].exiting
    assert not pending.request_exit(w.key,"DUPLICATE")
    flat=Snapshot(w.stock,0,0,0,stop,dict(snap.executions,protective=(-1,mark,0)))
    done=replace(receipt,snapshot=flat,working_stop=0,status="FILLED")
    with pytest.raises(ValueError):
        restore(ExitRecovery(done,at(delay+2)))
    recovered=restore(ExitRecovery(done,at(delay+2),{"protective":("STOP",at(delay+1))}))
    assert recovered.trades[w.key].closed and not recovered.trades[w.key].owned

@pytest.mark.parametrize("side",["bid","ask","trade","paired"])
def test_queued_book_expires(side):
    q=dict(symbol="VBIO",con_id=949785966,market_data_type=1,request_id=5,
        bid="2.21",ask="2.22",frozen_utc=at(2).isoformat(),last_trade_epoch=int(at(1).timestamp()),
        last_trade_epoch_received_utc=at(1).isoformat(),bid_received_utc=at(1).isoformat(),
        ask_received_utc=at(1).isoformat())
    if side=="paired":
        q.update(book_source="TICK_BID_ASK",book_market_utc=at(0).isoformat())
    elif side=="trade":
        q["last_trade_epoch"]=int(at(0).timestamp())
    else:q[side+"_received_utc"]=at(0).isoformat()
    row=dict(q,direct_quote=q)
    assert usable(row,True,decision_at=at(2))
    assert not usable(row,True,decision_at=at(2.001))

def test_invalid_pair_cannot_reuse_cached_ask_or_block_stop():
    w=arm()
    w.on_callback(tick(1,field="ask",value="8.72"),now=at(1))
    w.on_callback(tick(1.1,sequence=2,field="paired_book",value="{}"),now=at(1.1))
    assert w.on_callback(tick(1.2,sequence=3),now=at(1.2))
    assert w.last_bid[-1] is None
