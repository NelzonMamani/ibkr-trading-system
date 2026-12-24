from tools.ross.research_checks import close_check,common_path,guarded_trial,spread_check
from datetime import datetime,timezone

def test_close():
    at=lambda t:datetime.fromtimestamp(t,timezone.utc)
    bars={t:dict(ohlc=[p]*4,volume=1,received_utc=at(t+5).isoformat()) for t,p in [(0,1),(5,1),(10,2),(15,2)]}
    assert close_check(bars,at(20),20,10,100)=='CROSSED'
    assert close_check(bars,at(20),20,10,200)=='AT_OR_BELOW'
    assert close_check(bars,at(20),20,10,99)=='ALREADY_ABOVE'
    bars[15]['received_utc']=at(21).isoformat()
    assert close_check(bars,at(20),20,10,100)=='UNVERIFIED'

def test_admission():
    assert spread_check(100,99,98)=='PASS'
    assert spread_check(100,98,97)=='WIDE'
    assert spread_check(100,98,98)=='INVALID'
    for state in ('HANDOFF','EXPIRED','MISSING'):
        row=dict(ask=200,bid=199,state=state,risk_cents=21)
        assert guarded_trial({'ONE_SECOND':row})=='RISK_CAP'
        assert guarded_trial({'ONE_SECOND':dict(row,risk_cents=20)})==state

def test_common():
    grids={h:dict(matched=True,outcomes={i:dict(state='OBSERVED',gross_cents=-1,max_gap_s=2)
           for i in range(18)}) for h in ('30','60','120')}
    assert common_path(grids)
    grids['60']['outcomes'][4]['max_gap_s']=2.1
    assert not common_path(grids)
