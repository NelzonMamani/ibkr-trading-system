import json
import pytest
import numpy as np
from tools.ross.forest_review import probability,train,estimate,errors,MODES


def sample(i):
    return dict(decision=i,edge=i,cid=5,family='MICRO',execution_allowed=False,
                prefix={'spread':i%8},quality_context={},lab={'marks':[i%2==0,i%4==0,i%8==0]})


def test_tree_keeps_double_precision_cut():
    h={'median':[0.0],'trees':[[[0,1-1e-9,1,2],[-1,.1],[-1,.9]]]}
    assert probability(h,np.array([1.0]))==.9


@pytest.mark.parametrize('mode',MODES)
def test_roundtrip_and_cut(mode):
    rows=list(map(sample,range(96)))
    b=train(rows,130,mode)
    assert b==train(rows+[sample(97),sample(135)],130,mode)
    r=sample(131)
    p=estimate(b,r)
    assert p==estimate(json.loads(json.dumps(b)),dict(r,lab=None))
    assert 1>=p[0]['blend']>=p[1]['blend']>=p[2]['blend']>=0
    with pytest.raises(ValueError):estimate(b,sample(129))


def test_weight_and_unknown():
    def record(i,y):
        return dict(cid=1,edge=i,marks=[y],forecasts=[dict(p=1,blend=.5,tree=0)])
    s=errors([record(1,1),record(1,1),record(2,0),record(3,None)],0)
    assert s==dict(events=2,rows=3,p=.5,blend=.25,tree=.5)


def test_insufficient():
    assert all(x['blend'] is None for x in estimate(train([],100,MODES[0]),sample(101)))
