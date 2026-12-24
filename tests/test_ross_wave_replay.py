from tools.ross.wave_replay import observe,report


def trial(*pairs):
    books=[(0,99,100,1,10,20)]+[(t,b,b+1,1,10,20) for t,b in pairs]
    return observe(dict(stop=96,target=115,trigger=105),books)


def test_future_independence():
    x=trial((1,101),(2,102),(2.4,103),(3,115))
    y=trial((1,101),(2,102),(2.4,103),(3,95))
    assert x['wave']['second']
    assert x['wave']['entry']['gross']==11
    for k in x['wave'].keys()-{'entry'}:
        assert x['wave'][k]==y['wave'][k]


def test_no_hindsight():
    assert trial((1,101),(1.5,104),(2,102))['wave']['state']=='already_1R'


def test_gap_excluded():
    x=trial((1,101),(3.1,102))
    assert report([x])['paired']==0 and x['hit'] is None


def test_sustained():
    x=trial((1,108),(2,104),(3,99),(4,115))['exits']
    assert x['confirmed']==-1 and x['fixed']==15


def test_brief_dip():
    x=trial((1,108),(2,104),(2.5,109),(3,115))['exits']
    assert x['confirmed']==15 and x['half']==11.5


def test_delayed():
    assert trial((1,101),(2.6,102))['wave']['state']=='late'
