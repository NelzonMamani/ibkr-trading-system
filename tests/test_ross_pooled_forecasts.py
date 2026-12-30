import json
import pytest
from tools.ross.pooled_forecasts import fit,predict,weights,audit,MODES,FAMILIES
from tools.ross.research_setups import scan


def row(i):
    return dict(cid=1,edge=i,decision=i,family=FAMILIES[i%3],execution_allowed=False,
                prefix={'spread':i%4},quality_context={},lab={'marks':[i%2==0,i%4==0,i%8==0]})


def test_flat():
    chart={s:((100,100,100,100),100,s+10) for s in range(-120,0,10)}
    chart[0]=((100,102,100,101),100,10)
    rows=list(scan(chart,0,[(10,101,102,1,5,5)]))
    assert {r['family'] for r in rows}=={'RANGE_BREAK_6','EMA9_RECLAIM'}
    for r in rows:
        assert 'depth' not in r['prefix'] and 'finish' not in r['quality_context']


@pytest.mark.parametrize('mode',MODES)
def test_transfer_and_temporal_isolation(mode):
    train=list(map(row,range(96)))
    b=fit(train,130,mode)
    assert b==fit(train+[row(97),row(131)],130,mode)
    x=dict(row(140),family=FAMILIES[-1])
    y=predict(b,x)
    assert y==predict(json.loads(json.dumps(b)),dict(x,lab=None))
    assert {v['source'] for v in y}=={'shared'}
    assert 1>=y[0]['p']>=y[1]['p']>=y[2]['p']>=0
    with pytest.raises(ValueError):predict(b,row(129))
    with pytest.raises(ValueError):predict(b,dict(x,execution_allowed=True))


def test_dedup_and_missing():
    assert weights([row(1),dict(row(1),family='MICRO'),row(2)])==[.5,.5,1]
    with pytest.raises(ValueError):audit([row(1),row(1)],[0,100])
    b=fit([dict(row(i),lab={'marks':[None]*3}) for i in range(100)],150,MODES[0])
    assert all(v['source']=='abstain' for v in predict(b,row(155)))


def test_local_first():
    b=fit([dict(row(i),family='MICRO') for i in range(96)],130,MODES[0])
    assert all(v['source']=='dedicated' for v in predict(b,dict(row(150),family='MICRO')))
