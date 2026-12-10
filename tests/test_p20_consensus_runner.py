import pytest
from test_p20_meta_runner import configured_runner, request, run
from test_p20_consensus import consensus_fixture


@pytest.mark.parametrize('method,breadth,credit,shock,state', [
    ('CONSENSUS_RISK_ON','RISK_ON','RISK_ON',0,'RISK_ON'),
    ('CONSENSUS_RISK_OFF','RISK_OFF','RISK_OFF',-.08,'RISK_OFF'),
    ('CONSENSUS_DISAGREEMENT','RISK_ON','RISK_OFF',0,'NEUTRAL'),
])
def test_consensus_routes_to_target_or_cash(monkeypatch,method,breadth,credit,shock,state):
    evidence, now = consensus_fixture(monkeypatch,breadth,credit,shock)
    runner = configured_runner(monkeypatch,now)
    evidence, now = consensus_fixture(monkeypatch,breadth,credit,shock)
    choice = run(runner,request(now,method,evidence),now)
    assert choice.method == method and choice.state == state
    if method == 'CONSENSUS_DISAGREEMENT':
        assert choice.cash_weight == 1
        assert sum(weight for _,weight in choice.weights) == 0
