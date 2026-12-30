import pytest
from tools.ross.recovery_policy import checkpoint,manage,select,conversion,summarize


def sample(*points):
    return dict(stop=96,target=108,trigger=102,
                path8=[(0,99,100,1,20,20)]+[(t,b,b+1,1,20,10) for t,b in points])


def test_checkpoint_prefix():
    prefix=[(.2,101),(.5,100),(.8,104)]
    x=checkpoint(sample(*prefix,(1,110)))
    assert x==checkpoint(sample(*prefix,(1,96)))
    assert x['sustained'] and x['renewed']


def test_direct_and_missing():
    assert not checkpoint(sample((1,104)))['sustained']
    assert checkpoint(sample((1,108))) is None
    assert checkpoint(sample((1,96),(2,105))) is None
    assert checkpoint(sample((2.1,104))) is None


def test_protection_at_next_bid():
    r=sample((1,104),(2,108),(3,98))
    assert manage(r,True)==8
    assert manage(r,True,extend=True)==-2
    assert manage(sample((1,104),(2,108),(3,114)),True,extend=True)==12
    assert manage(sample((1,104),(2,108),(5,114)),True,extend=True) is None


def test_select_only_mature():
    g=[dict(family='MICRO',decision=0,hit=True,original=.2,blend=.3,conditional=.5)]*40
    assert select(g,33,'MICRO')=='original'
    assert select(g,34,'MICRO')=='conditional'
    assert select(g,34,'OTHER')=='original'


def test_censored():
    assert conversion([dict(lab=dict(marks=[True,True,None]))])==conversion([])
