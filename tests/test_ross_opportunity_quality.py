import pytest
from tools.ross import opportunity_quality as q


def test_context_prefix():
    bars={t:((100,103,99,102),100,t+10) for t in range(-70,1,10)}
    quotes=[(t,101,102,'a',2,1) for t in range(-10,11)]
    first=q.context(bars,0,quotes,20,98)
    assert first['pause_pressure']==pytest.approx(1/3)
    bars[10]=((100,150,99,149),1000,20)
    assert first==q.context(bars,0,quotes+[(11,149,150,'a',300,1)],20,98)
    bars[0]=(*bars[0][:2],11)
    with pytest.raises(ValueError,match='future'):
        q.context(bars,0,quotes,20,98)


def test_gap():
    rows=[dict(symbol='A',arms={'A':a}) for a in [dict(state='GAP'),dict(state='TIME',gross=2)]]
    assert q.summary(rows)['mean']==2
    assert q.summary(rows[:1])['gross'] is None


def test_unseen(monkeypatch):
    def check(train,test,mode):
        assert {x['symbol'] for x in train}.isdisjoint(x['symbol'] for x in test)
        return [x['id'] for x in test]
    monkeypatch.setattr(q,'predict',check)
    rows=[dict(symbol=s,id=i) for i,s in enumerate('BABA')]
    assert q.unseen(rows,rows,'price')==list(range(4))


def test_labels():
    r=dict(prefix=dict(spread=1,risk=2,distance=3,latency=4),quality_context={})
    assert q.matrix([r],'price')==q.matrix([dict(r,gross=9,cross=True)],'price')


def test_purge(monkeypatch):
    rows=[dict(cid=1,edge=i,decision=i,quality_context={},arms={'A':{}}) for i in [66,67,99,100,110]]
    def check(train,test,mode):
        assert train==rows[:1] and test==rows[3:4]
        return [dict(quality=False,positive=False)]
    monkeypatch.setattr(q,'predict',check)
    assert not q.walk(rows,[100,110])['execution_allowed']
    with pytest.raises(ValueError,match='duplicate'):
        q.walk(rows*2,[100,110])
