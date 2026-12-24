from tools.ross.bounce_study import study,delayed


def check(*points):
    books=[(0,99,100,1,10,10)]+[(t,b,b+1,1,10,10) for t,b in points]
    r=dict(stop=97,target=110,trigger=102)
    z=r['bounce']=study(r,books,0)
    if 'at' in z:
        z['delayed']=delayed(r,books,0)
    return z


def test_prefix():
    a=check((1,101),(2,97))
    b=check((1,101),(2,110))
    assert a['features']==b['features']
    assert a['hit']==[False]*3 and b['hit']==[True]*3


def test_gap():
    z=check((1,101),(3.1,110))
    assert z['hit']==[None]*3 and z['fixed'] is None


def test_floor():
    z=check((1,103),(2,99),(3,110))
    assert z['instant'] and z['trail']==-1 and z['fixed']==10


def test_stop_before_entry():
    assert check((1,101),(1.1,96),(1.5,102))['delayed']['state']=='skip'


def test_pay_ask():
    assert check((1,101),(1.3,102),(2,110))['delayed']['gross']==7


def test_late():
    assert 'features' not in check((2,99),(4,100),(5.1,103))
