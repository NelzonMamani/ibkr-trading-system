import pytest
from test_p20_meta_runner import configured_runner, request, run
from test_p20_market_regimes import market_fixture
from src.strategies.regime_adaptive_meta_allocator.sleeve_weights import METHODS


@pytest.mark.parametrize('method', sorted(METHODS))
def test_all_budget_methods_reach_normal_meta_runner(monkeypatch,method):
    evidence,now = market_fixture('SMA_TREND','RISK_ON')
    runner = configured_runner(monkeypatch,now)
    result = run(runner,request(now,'SMA_TREND',evidence,weights=method),now)
    assert result.state == 'RISK_ON'
    amounts = dict(result.weights)
    assert sum(amounts.values()) + result.cash_weight == pytest.approx(1)
    if method == 'CASH_RESERVE':
        assert result.cash_weight == 1
    else:
        assert sum(amounts.values()) > 0


def test_shared_issuer_and_drawdown_caps_apply_before_execution(monkeypatch):
    from dataclasses import replace
    from src.strategies.regime_adaptive_meta_allocator.sleeve_weights import SleeveExposure
    panel,now = market_fixture('SMA_TREND')
    row = request(now,'SMA_TREND',panel)
    exposures = tuple(SleeveExposure(s,now,'proposed issuer holdings',((88,1.),)) for s in ('P01','P02'))
    capped = run(configured_runner(monkeypatch,now),
                 replace(row,exposures=exposures,issuer_cap=.2),now)
    assert sum(dict(capped.weights).values()) == pytest.approx(.2)
    samples = list(row.returns)
    i = max(i for i,r in enumerate(samples) if r.sleeve=='P01')
    samples[i] = replace(samples[i],net_return=-.27)
    reduced = run(configured_runner(monkeypatch,now),
                  replace(row,returns=tuple(samples),pause_drawdown=.2,resume_drawdown=.05),now)
    assert set(dict(reduced.weights)) == {'P02'}
