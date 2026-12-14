import pytest
from test_p20_meta_runner import configured_runner, request, run
from test_p20_market_regimes import market_fixture
from src.strategies.regime_adaptive_meta_allocator.market_regimes import METHODS


@pytest.mark.parametrize('method', sorted(METHODS))
def test_market_observation_scales_sleeve_budget_in_runner(monkeypatch,method):
    invested = {}
    for expected in ('RISK_ON','RISK_OFF'):
        panel, now = market_fixture(method,expected)
        decision = run(configured_runner(monkeypatch,now),request(now,method,panel),now)
        assert decision.method == method and decision.state == expected
        invested[expected] = sum(v for _,v in decision.weights)
        assert invested[expected] + decision.cash_weight == pytest.approx(1)
    assert invested['RISK_OFF'] < invested['RISK_ON']
