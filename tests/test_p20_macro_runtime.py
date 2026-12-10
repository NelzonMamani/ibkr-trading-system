import pytest
from test_p20_meta_runner import configured_runner, request, run
from test_p20_macro_regimes import macro_example, NOW
from src.strategies.regime_adaptive_meta_allocator.macro_regimes import METHODS, macro_state


@pytest.mark.parametrize('method', sorted(METHODS))
def test_published_macro_selects_allocation_through_runner(monkeypatch, method):
    evidence = macro_example(method)
    expected = macro_state(method, evidence, as_of=NOW)
    runner = configured_runner(monkeypatch, NOW)
    result = run(runner, request(NOW, method, evidence), NOW)
    assert result.method == method and result.state == expected
    assert sum(weight for _,weight in result.weights) + result.cash_weight == pytest.approx(1)
