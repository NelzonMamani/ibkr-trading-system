from datetime import datetime,timedelta,timezone
from dataclasses import replace
import pytest
from src.strategies.regime_adaptive_meta_allocator.conditional_sleeves import (
    ConditionalStudy, SleeveWindow, eligible_sleeves)


def date(y,m):
    return datetime(y,m,1,tzinfo=timezone.utc)


def study():
    names = ('P01','P03')
    def window(y,m,state,a,b):
        start = date(y,m)
        end = start+timedelta(days=5)
        return SleeveWindow(start,end,state,start,end,(('P01',a,.001),('P03',b,.001)),.002)
    pairs = tuple((window(y,2,'RISK_ON',.04,.01),window(y,4,'OTHER',.01,.035)) for y in range(2012,2021))
    return ConditionalStudy('model-v1','SPY',names,date(2014,10),date(2015,1),2,pairs)


def eligible(s):
    return eligible_sleeves(s,state='RISK_ON',as_of=date(2021,1),universe=('P01','P03'))


def test_selects_sleeve_only_when_it_beats_market_and_other_state_after_cost():
    s=study()
    assert eligible(s)=={'P01'}
    assert not eligible(replace(s,trials=100))
    assert not eligible(replace(s,universe=('P01',)))


@pytest.mark.parametrize('bad',['late_state','overlap','wrong_regime','missing','repeated_year','late_train'])
def test_rejects_bad_pairing(bad):
    s=study()
    a,b=s.pairs[0]
    if bad=='late_state': a=replace(a,state_known_at=a.end)
    if bad=='overlap': b=replace(b,start=a.start,end=a.end)
    if bad=='wrong_regime': b=replace(b,state=a.state)
    if bad=='missing': b=replace(b,outcomes=b.outcomes[:1])
    if bad=='late_train': a=replace(a,returns_known_at=date(2016,1))
    pairs=((a,b),)+s.pairs[1:]
    if bad=='repeated_year': pairs=(pairs[0],)+pairs
    assert not eligible(replace(s,pairs=pairs))


def test_strict_separates_valid_no_qualifiers_from_unavailable_evidence():
    s=study()
    args=dict(state='RISK_ON',as_of=date(2021,1),universe=s.universe,strict=True)
    assert eligible_sleeves(replace(s,trials=100),**args)==frozenset()
    with pytest.raises(ValueError):
        eligible_sleeves(replace(s,pairs=s.pairs[:1]),**args)
