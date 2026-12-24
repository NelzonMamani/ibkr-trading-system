from datetime import datetime, timezone, timedelta
from tools.ross.replay_guards import first_book, failure_path, capped_mark

def test_guarded_entry():
    t=datetime.now(timezone.utc)
    def book(age,bid=100,stream=1):
        stamp=(t-timedelta(seconds=age)).isoformat()
        return t,bid,101,dict(bid_received_utc=stamp,ask_received_utc=stamp,stream_id=stream,requested_utc=t.isoformat())
    def check(*books):
        return first_book(books,t,t+timedelta(seconds=10),100,98,1,.5,20)[0]
    assert check(book(1))=='READY'
    assert check(book(1.001))=='STALE'
    assert check(book(.5,99))=='SPREAD'
    assert check(book(-.2))=='BAD_CLOCK'
    assert check(book(1.1),book(.1,stream=2))=='STREAM_BREAK'
    assert check(book(1.1,98),book(.1))=='INVALIDATED'

def test_confirmation_and_stop_priority():
    def exit_reason(path):
        return failure_path(101,100,95,100,path,.25)[0]
    assert exit_reason([(.1,99),(.11,99)])=='INCOMPLETE'
    assert exit_reason([(.1,99),(.2,100),(.6,99)])=='INCOMPLETE'
    assert exit_reason([(.1,99),(.5,99)])=='FAIL'
    assert exit_reason([(.1,99),(.5,92)])=='STOP'
    assert exit_reason([(.1,99),(2.2,92)])=='GAP'
    assert exit_reason([(.1,99),(.5,115)])=='TARGET'

def test_conservative_target():
    assert capped_mark(('TARGET',88,.65),162,160)==4
    assert capped_mark(('STOP',-10,.2),162,160)==-10
    assert capped_mark(('GAP',None,None),162,160) is None
