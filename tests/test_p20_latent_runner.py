import pytest
from test_p20_latent import sample
from test_p20_meta_runner import configured_runner, request, run


@pytest.mark.parametrize('method,move,state', [
    ("HMM_CALM_POSTERIOR", 0, "RISK_ON"),
    ("HMM_STRESS_POSTERIOR", -.08, "RISK_OFF"),
    ("CUSUM_UPSHIFT", .06, "RISK_ON"),
    ("CUSUM_DOWNSHIFT", -.06, "RISK_OFF"),
])
def test_latent_state_reaches_sleeve_allocation(monkeypatch,method,move,state):
    evidence, now = sample(monkeypatch,move)
    runner = configured_runner(monkeypatch,now)
    # Pin a long enough covered schedule for the 20+ daily observations.
    evidence, now = sample(monkeypatch,move)
    choice = run(runner,request(now,method,evidence),now)
    assert choice.method == method and choice.state == state
    assert sum(weight for _,weight in choice.weights) + choice.cash_weight == pytest.approx(1)
