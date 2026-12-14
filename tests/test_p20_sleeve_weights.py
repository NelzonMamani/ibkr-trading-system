from datetime import datetime, date, time, timedelta, timezone
from dataclasses import replace
from math import sin, cos
import pytest
from src.strategies.regime_adaptive_meta_allocator.sleeve_weights import METHODS, SleeveReturn, sleeve_weights, _covariance, _dot

NOW = datetime(2026,12,10,15,tzinfo=timezone.utc)
IDS = ("P01","P02","P03")


def returns(eligible,now):
    day = now.date()
    days = []
    while len(days)<63:
        day -= timedelta(days=1)
        if day.weekday()<5:
            days.append(day)
    return tuple(SleeveReturn(name,d,datetime.combine(d,time(22),tzinfo=timezone.utc),
                              .001+.003*(j+1)*sin(i*.79+j*.7)+.002*cos(i*.35),
                              f"net-ledger/{name}")
                 for j,name in enumerate(sorted(eligible)) for i,d in enumerate(reversed(days)))


def weight(method, rows=None, **kw):
    return sleeve_weights(method,returns(IDS,NOW) if rows is None else rows,
                          eligible=IDS,as_of=NOW,**kw)


@pytest.mark.parametrize('method', sorted(METHODS-{'CASH_RESERVE'}))
def test_limited_funded_allocation(method):
    result = weight(method, sleeve_cap=.6,risk_budget=.8,budgets=dict(zip(IDS,(.2,.3,.5))))
    assert result and all(0 < w <= .6 for w in result.values())
    assert sum(result.values()) <= .8+1e-10
    assert weight('CASH_RESERVE')=={}


def test_covariance_risk_budgets_and_min_variance():
    rows = returns(IDS,NOW)
    cov = _covariance([[r.net_return for r in rows if r.sleeve==s] for s in IDS])
    budgets = dict(zip(IDS,(.1,.3,.6)))
    for method,expected in [('CUSTOM_RISK_BUDGET',list(budgets.values())),
                            ('EQUAL_RISK_CONTRIBUTION',[1/3]*3)]:
        result = weight(method,budgets=budgets)
        w = [result[s] for s in IDS]
        contrib = [a*_dot(row,w) for a,row in zip(w,cov)]
        assert [x/sum(contrib) for x in contrib] == pytest.approx(expected,abs=1e-6)
    w = [weight('MINIMUM_VARIANCE').get(s,0) for s in IDS]
    var = _dot(w,[_dot(row,w) for row in cov])
    assert var <= min(cov[i][i] for i in range(3))


def test_downward_only_scaling_and_positive_momentum():
    assert sum(weight('VOLATILITY_TARGET',annual_vol_target=.01).values())<1
    assert sum(weight('TAIL_LOSS_BUDGET',tail_loss_target=.0001).values())<1
    rows = [replace(r,net_return=r.net_return-.02) for r in returns(IDS,NOW)]
    assert not weight('NET_MOMENTUM_ROTATION', rows)
    assert not weight('RISK_ADJUSTED_ROTATION', rows)
    assert not weight('CUSTOM_RISK_BUDGET',budgets={'P01':1})


@pytest.mark.parametrize('fault',['missing','conflict','future','wrong_source','stale','flat'])
def test_fails_closed_on_unsupported_series(fault):
    rows = list(returns(IDS,NOW))
    if fault=='missing': rows.pop()
    elif fault=='conflict': rows.append(rows[0])
    elif fault=='future': rows[-1]=replace(rows[-1],known_at=NOW+timedelta(days=1))
    elif fault=='wrong_source': rows[-1]=replace(rows[-1],source='other')
    elif fault=='stale': rows=[r for r in rows if (NOW.date()-r.session).days>7]
    else: rows=[replace(r,net_return=0) for r in rows]
    assert not weight('EQUAL_RISK_CONTRIBUTION', rows)


def test_lookthrough_issuer_cap_and_incomplete_holdings():
    from src.strategies.regime_adaptive_meta_allocator.sleeve_weights import SleeveExposure
    names = ('P01','P05','P09')
    holdings = (SleeveExposure('P01',NOW,'P01 plan',((111,1.),)),
                SleeveExposure('P05',NOW,'P05 plan',((111,.5),(222,.5))),
                SleeveExposure('P09',NOW,'P09 plan',((333,1.),)))
    def allocate(items):
        return sleeve_weights('EQUAL_WEIGHT',returns(names,NOW),eligible=names,as_of=NOW,
                              exposures=items,issuer_cap=.2)
    result = allocate(holdings)
    assert result['P01'] + .5*result['P05'] == pytest.approx(.2)
    assert result['P09'] == pytest.approx(.2)
    assert allocate(holdings[:-1]) == {}
    assert allocate((replace(holdings[0],known_at=NOW+timedelta(days=1)),*holdings[1:])) == {}


def test_drawdown_pause_survives_partial_recovery_and_releases_on_full_recovery():
    rows = list(returns(IDS,NOW))
    last_two = [i for i,r in enumerate(rows) if r.sleeve=='P01'][-2:]
    rows[last_two[0]] = replace(rows[last_two[0]],net_return=-.25)
    rows[last_two[1]] = replace(rows[last_two[1]],net_return=.10)
    paused = weight('EQUAL_WEIGHT',rows,pause_drawdown=.20,resume_drawdown=.05)
    assert 'P01' not in paused and 'P05' not in paused and len(paused)==2
    rows[last_two[1]] = replace(rows[last_two[1]],net_return=.36)
    assert weight('EQUAL_WEIGHT',rows,pause_drawdown=.20,resume_drawdown=.05)['P01'] == pytest.approx(1/3)


def test_strict_missing_or_conflicting_facts_never_generate_liquidation():
    with pytest.raises(ValueError,match='return history'):
        weight('NET_MOMENTUM_ROTATION',[],strict=True)
    with pytest.raises(ValueError,match='issuer look-through'):
        weight('EQUAL_WEIGHT',exposures=(),issuer_cap=.2,strict=True)
    rows = [replace(r,net_return=r.net_return-.02) for r in returns(IDS,NOW)]
    assert weight('NET_MOMENTUM_ROTATION',rows,strict=True) == {}
    assert weight('CASH_RESERVE',[],strict=True) == {}
