import pytest
from tools.ross.experiment_suite import stats,delayed,ledger,run
from tools.ross.hold_value import case
from tools.ross.entry_value import audit


def sample(*path):
    return dict(symbol='XYZ',cid=1,family='RANGE_BREAK_6',edge=0,decision=0,execution_allowed=False,
                stop=96,target=110,trigger=103,prefix={},quality_context={},
                path8=[(0,99,100,1,10,10)]+[(t,b,b+1,1,20,10) for t,b in path])


def test_cost_sensitivity_and_unknown():
    s=stats([('A',10),('A',2),('B',-3),('B',None)])
    assert (s['known'],s['missing'],s['gross'],s['net'],s['stress'])==(3,1,9,6,3)
    assert s['without_best_ticker']==-4
    assert 'gross' not in stats([('A',None)])


def test_pair_excludes_unobserved_and_refuses_orders():
    r=dict(symbol='A',execution_allowed=False,arms={'A':dict(state='GAP'),'ROSS':dict(state='STOP',gross=-2)})
    s=ledger([r])
    assert s['paired']['A_vs_ROSS']['matched']==0
    with pytest.raises(ValueError):
        ledger([dict(r,execution_allowed=True)])


def test_delay_no_chasing_no_backfill():
    assert delayed(sample((.1,95),(.25,99)),.25)==('invalidated',None)
    assert delayed(sample((.25,103),(.3,99)),.25)==('chase',None)
    assert delayed(sample((.25,100),(.5,94)),.25)==('resolved',-7)
    assert delayed(sample((.25,100),(3,110)),.25)==('missing_exit',None)


def test_hold_forecast_independent_of_exit():
    a=case(sample((.5,104),(.75,106),(1,111)),.25)
    b=case(sample((.5,104),(.75,96)),.25)
    assert a['x']==b['x'] and a['early']==6 and b['early']==-4
    assert a['fixed']==10 and b['fixed']==-4


def test_insufficient_history():
    assert not audit([sample((1,96))],[-1,2])['records']
    assert run([],[],[0,1])[0]['quality']['status']=='insufficient'
