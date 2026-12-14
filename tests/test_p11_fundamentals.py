from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from src.strategies.event_earnings_reaction.fundamentals import (
    METHODS, Comparison, EarningsFacts, fundamental_direction,
)


def earnings_facts(method, release, side="LONG"):
    """Consistent synthetic release suitable for each positive/negative setup."""
    sign = 1 if side=="LONG" else -1
    eps0,eps1=1.,1.+.25*sign
    if method=="LOSS_NARROWING": eps0,eps1=-1.,-1.+.25*sign
    if method=="PROFIT_TURNAROUND": eps0,eps1=-.1*sign,.1*sign
    if method=="GUIDANCE_DIVERGENCE": eps1=eps0-.25*sign
    prior=release.consensus_observed_at
    period=release.released_at.date()-timedelta(days=25)
    future=period+timedelta(days=91)
    def pair(metric,a,e,unit,basis="GAAP",date=period):
        return Comparison(metric,date,a,e,prior,basis,basis,release.source_id,"estimates",unit)
    rows=(pair("EPS",eps1,eps0,"USD_PER_SHARE"),pair("GAAP_EPS",eps1,eps0,"USD_PER_SHARE"),
          pair("ADJUSTED_EPS",eps1,eps0,"USD_PER_SHARE","ADJUSTED"),
          pair("REVENUE",100.+10*sign,100.,"USD"),pair("OPERATING_CASH_FLOW",20.+4*sign,20.,"USD"),
          pair("OPERATING_MARGIN",.2+.02*sign,.2,"FRACTION"),
          pair("FORWARD_EPS",1.3+.25*sign,1.3,"USD_PER_SHARE",date=future),
          pair("PRIOR_GUIDANCE_EPS",1.3+.25*sign,1.3,"USD_PER_SHARE",date=future))
    return EarningsFacts(release.symbol,release.con_id,release.event_id,release.released_at,release.observed_at,
                         period,rows,tuple((f"a{i}",eps0+x,prior) for i,x in enumerate((-.02,0,.02))))


STAMP = datetime(2026,1,29,19,tzinfo=timezone.utc)
RELEASE=SimpleNamespace(symbol='XT',con_id=42,event_id='e',source_id='issuer',released_at=STAMP,
                        observed_at=STAMP+timedelta(seconds=30),consensus_observed_at=STAMP-timedelta(hours=2))


def direction(method,f):
    return fundamental_direction(method,f,symbol='XT',con_id=42,event_id='e',as_of=STAMP+timedelta(minutes=1))


@pytest.mark.parametrize('method',sorted(METHODS))
@pytest.mark.parametrize('side',('LONG','SHORT'))
def test_directional_data(method,side):
    assert direction(method,earnings_facts(method,RELEASE,side)) == side


@pytest.mark.parametrize('fault',('latest_consensus','wrong_basis','late_release','foreign_event','conflict','units','period'))
def test_dated_comparators(fault):
    method="CONSENSUS_EPS_SURPRISE"
    f=earnings_facts(method,RELEASE)
    eps=f.metrics[0]
    if fault=="latest_consensus": eps=replace(eps,expected_at=STAMP)
    elif fault=="wrong_basis": eps=replace(eps,expected_basis='adjusted')
    elif fault=="units": eps=replace(eps,unit='USD')
    elif fault=="period": eps=replace(eps,period_end=f.period_end-timedelta(days=90))
    elif fault=="late_release": f=replace(f,observed_at=STAMP+timedelta(days=1))
    elif fault=="foreign_event": f=replace(f,event_id='other')
    elif fault=="conflict": f=replace(f,metrics=(*f.metrics,eps))
    assert direction(method,replace(f,metrics=(eps,*f.metrics[1:]))) is None


def test_false_confirmation_or_duplicate_analyst_cannot_pass():
    f=earnings_facts("EPS_REVENUE_CONFIRMATION",RELEASE)
    def changed(r):
        return replace(r,actual=r.expected-10) if r.metric=='REVENUE' else r
    assert direction("EPS_REVENUE_CONFIRMATION",replace(f,metrics=tuple(map(changed,f.metrics)))) is None
    assert direction("ANALYST_DISPERSION_SURPRISE",replace(f,eps_panel=(f.eps_panel[0],)*3)) is None


def test_same_release_cannot_supply_two_inconsistent_actuals_for_the_same_metric_basis():
    f=earnings_facts("GAAP_ADJUSTED_CONFIRMATION",RELEASE)
    conflicting=tuple(replace(r,actual=9) if r.metric=="GAAP_EPS" else r for r in f.metrics)
    assert direction("GAAP_ADJUSTED_CONFIRMATION",replace(f,metrics=conflicting)) is None
    conflicting=tuple(replace(r,actual=9) if r.metric=="PRIOR_GUIDANCE_EPS" else r for r in f.metrics)
    assert direction("BEAT_AND_RAISE",replace(f,metrics=conflicting)) is None
