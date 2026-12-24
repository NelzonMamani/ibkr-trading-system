from datetime import datetime,timezone,timedelta
import pytest
from tools.ross.paired_audit import prebreak,conservative
from tools.ross.setup_exits import bid_grid
from tools.ross.protection_study import experiments

def at(t):
    return datetime.fromtimestamp(t,timezone.utc)

def grid(path,h=30):
    bids=[(at(t),p) for t,p in path]
    return {**bid_grid(at(0),100,90,bids,h),**experiments(at(0),100,90,99,bids,h)}

names=tuple(grid([]))
assert len(names)==18

@pytest.mark.parametrize('name',names)
@pytest.mark.parametrize('h',[30,60,120])
def test_policy(name,h):
    stop=grid([(1,87)],h)[name]
    assert conservative(name,stop,10)==-13
    assert grid([(1,87),(2,150)],h)[name]==stop
    assert grid([],h)[name]['state']=='INCOMPLETE'
    gap=grid([(2.001,89)],h)[name]
    assert gap['state']=='GAPPED' and conservative(name,gap,10) is None
    assert grid([(2,90)],h)[name]['state']=='OBSERVED'

@pytest.mark.parametrize('name',names)
def test_timeout(name):
    r=grid([(i,100) for i in range(1,31)])[name]
    assert r['reason']=='TIMEOUT' and conservative(name,r,10)==0

def test_jump():
    g=grid([(1,160)])
    assert conservative('FIXED_3R',g['FIXED_3R'],10)==30
    assert conservative('FIXED_2R',g['FIXED_2R'],10)==20
    n='HALF_OFF_AT_ONE'
    assert conservative(n,g[n],10)==15
    assert conservative(n,grid([(1,115),(2,98)])[n],10)==4
    assert conservative(n,grid([(1,112),(2,131)])[n],10)==15

def test_frame():
    bars={t:dict(ohlc=[p,p+.1,p-.2,p],volume=t+1,received_utc=at(t+5).isoformat()) for t,p in [(0,1),(5,1),(10,1.1),(15,1.2)]}
    assert prebreak(bars,20,at(21),10,100)['increasing_volume']
    assert prebreak(bars,20,at(21),10,120)=='NO_CROSS'
    bars[15]['received_utc']=at(22).isoformat()
    assert prebreak(bars,20,at(21),10,100)=='UNVERIFIED'
    bars[15]['received_utc']=at(21).isoformat()
    bars[10]['received_utc']=at(21).isoformat()
    bars[15]['received_utc']=at(20).isoformat()
    assert prebreak(bars,20,at(21),10,100)=='UNVERIFIED'

def test_protected_trail():
    from tools.ross.paired_audit import protected_trail
    def reason(path):
        return protected_trail(at(0),100,99,90,99,path)[0]
    assert reason([(1,98),(1.01,98)])=='INCOMPLETE'
    assert reason([(1,98),(1.25,98)])=='FAILED_BREAK'
    assert reason([(1,98),(1.25,90)])=='INITIAL_STOP'
    assert reason([(1,98),(3.1,90)])=='GAP'
    assert reason([(1,98),(1.2,99),(1.5,98)])=='INCOMPLETE'
    assert reason([(1,122),(2,98),(2.5,98)])=='INCOMPLETE'
    assert reason([(1,101),(2,106),(3,110),(4,96)])=='RAISED_STOP'

@pytest.mark.parametrize('activation,width',[(a,w) for a in (1,2,3,4) for w in (1,2,3) if w<=a])
def test_trailing_prices(activation,width):
    name=f'TRAIL_{activation/2:g}R_BY_{width/2:g}R'
    arm=100+5*activation
    active=arm-5*width
    assert grid([(1,arm-1)])[name]['raises']==0
    r=grid([(1,arm),(2,active-1)])[name]
    assert r['active_stop']==active and r['reason']=='RAISED_STOP'
    assert r['gross_cents']==active-1-100

@pytest.mark.parametrize('name,level',[('BE_HALF',105),('BE_ONE',110),('BE_ONE_HALF',115),('BREAKEVEN_2R',110)])
def test_breakeven(name,level):
    assert grid([(1,level-1),(2,99)])[name]['state']=='INCOMPLETE'
    r=grid([(1,level),(2,99)])[name]
    assert r['gross_cents']==-1 and r['state']=='OBSERVED'

def test_failure_reset():
    assert grid([(1,98),(2,99),(3,97)])['FAILED_BREAK']['state']=='INCOMPLETE'
    assert grid([(1,98),(2,97)])['FAILED_BREAK']['gross_cents']==-3


def test_later_book_does_not_reprice_original_trade():
    from tools.ross.paired_audit import signal_audit
    row = dict(execution_allowed=False, decision=at(1).isoformat(), bar_close_utc=at(0).isoformat(),
               trigger=99, stop=90, timeframe='10s')
    receipt = at(2).isoformat()
    quote = dict(stream_id=1, requested_utc=at(0).isoformat(),
                 bid_received_utc=receipt, ask_received_utc=receipt)
    books = [(at(2), 104, 105, quote)]
    trial = signal_audit(row, {}, books)
    assert trial["quote_trials"]["guarded"]["state"] == "READY"
    assert trial["original_path"] == {}
    row.update(ask=100, bid=99, entry=at(1).isoformat(),
               opening={"validated_path": [[1,98],[1.5,97],[2,89]]})
    item = signal_audit(row, {}, books)["original_path"]["30"]
    assert item["protected_trail"]["0.25"] == ("FAILED_BREAK",-3.0,1.5)
    assert item["protected_trail"]["1"] == ("INITIAL_STOP",-11.0,2)
    assert not item["matched"]
