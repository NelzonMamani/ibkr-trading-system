import pytest
from tools.ross.continuation_lab import replay_path,forecast,score,audit
from tools.ross.research_setups import candidates
from datetime import datetime


def trial(*path):
    return replay_path(dict(decision=0,stop=95,trigger=103,target=120,execution_allowed=False,
                            path8=[(0,99,100,1,10,10)]+[(t,b,b+1,1,10,10) for t,b in path]))


def test_late_original_target():
    r=trial((1,120),(2,95))
    assert r['marks']==[True]*3
    assert r['exits']['fixed']==20
    r=trial((1,110),(2,94))
    assert r['marks']==[True,True,False] and r['exits']['arm2']==-6


def test_extended_does_not_end_original():
    r=dict(decision=0,stop=95,trigger=110,target=140,execution_allowed=False,
           path8=[(0,99,100,1,10,10),(1,120,121,1,10,10),(2,94,95,1,10,10)])
    assert replay_path(r)['exits']['fixed']==-6
    r['execution_allowed']=True
    with pytest.raises(ValueError):replay_path(r)


def test_gap():
    r=trial((1,105),(3.1,120))
    assert r['marks']==[True,None,None]
    assert r['exits']['fixed'] is None


def test_one_jump():
    assert not trial((1,101),(2,104))['wave']['sustained']
    assert not trial((1,101),(1.1,102),(1.11,103),(2,103))['wave']['sustained']


def test_two_waves():
    z=trial((1,101),(1.3,102),(1.7,101),(2,104),(2.3,105),(3,120))
    assert z['wave']['sustained'] and z['wave']['repeat']
    assert z['wave']['delayed']['gross']==14


def test_bar_receipts():
    t=int(datetime.fromisoformat('2026-12-24T14:31:00+00:00').timestamp())
    chart={s:((100,101,100,100),100,s+10) for s in range(t-60,t,10)}
    chart[t]=((100,104,100,103),100,t+10)
    assert set(x[0] for x in candidates(chart,t))=={'ORB_FIRST_MINUTE','RANGE_BREAK_6'}
    chart[t-20]=((100,101,100,100),100,t+11)
    assert not list(candidates(chart,t))


def test_reclaim_and_pullback():
    chart={s:((101,102,99,100),100,s+10) for s in range(-120,0,10)}
    chart[-40]=((99,103,99,102),100,-30)
    chart[0]=((100,104,99,103),100,10)
    assert set(x[0] for x in candidates(chart,0))=={'THREE_BAR_RECOVERY','EMA9_RECLAIM'}


def test_snapshot_parity_and_label_isolation():
    rows=[dict(prefix=dict(spread=k%4),quality_context={},lab=dict(marks=[k%2==0,k%3==0,k%4==0])) for k in range(60)]
    saved=forecast(rows,[],'price',refresh=True)
    expected=forecast(rows,rows,'price')
    for k,r in enumerate(rows):
        p=score(saved,r,'price')
        assert p==pytest.approx([s['predictions'][k] for s in expected])
        assert p==sorted(p,reverse=True)
        assert p==score(saved,dict(r,lab=None),'price')


def test_small_sample_and_duplicates():
    assert all(x['status']=='insufficient' for x in forecast([],[],'price'))
    with pytest.raises(ValueError):audit([dict(family='A',cid=1,edge=1)]*2,[0,1])
