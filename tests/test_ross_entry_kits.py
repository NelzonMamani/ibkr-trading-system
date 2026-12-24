from tools.ross.entry_kits import outcome, opportunity, future_bid


def book(t,b,a):
    return t,b,a,(1,1),900,100


def test_no_break_is_still_a_sniper_loss():
    chart={0:((100,110,99,109),500,10.1),10:((110,111,104,108),250,20.1)}
    r=opportunity(chart,10,[book(20,107,108),book(20.3,108,109),book(21,102,103)],[])
    assert r["arms"]["A"]["gross"]==-7
    assert "ROSS" not in r["arms"] and r["forecast"]=="UP"


def test_gap_and_stream_change_do_not_imply_fills():
    for q in (book(4,125,126), (1,125,126,2,20,10)):
        path=[book(0,108,109),q]
        assert future_bid(path,0) is None
        assert outcome(path,0,103,120,112,"E")=={"state":"GAP"}


def test_simultaneous_target_and_limit_no_overshoot():
    assert outcome([book(0,108,109),book(.4,124,125)],0,103,120,112,"fixed")["gross"]==11


def test_failure_requires_distinct_receipts_and_stop_priority():
    series=[book(0,111,112),book(.1,110,111),book(.1,110,111),book(.5,102,103)]
    assert outcome(series,0,103,120,112,"D")["state"]=="STOP"


def test_cross_does_not_backdate_the_ask():
    chart={0:((100,110,99,109),500,10.1),10:((110,111,104,108),250,20.1)}
    q=[book(20.1,108,109),book(21,112,113),book(22,132,133)]
    x=opportunity(chart,10,q,[(20.9,112,20.8,1)])
    assert x["arms"]["ROSS"]["ask"]==113
    assert x["arms"]["C"]["gross"]==x["arms"]["ROSS"]["gross"]
