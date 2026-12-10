import pytest
from src.strategies.event_earnings_reaction.fundamentals import METHODS
from src.strategy.strategy_runner import StrategyRunner
from test_p11_price_runtime import p11_case
from test_earnings_reaction_replay import earnings_opening, measured_opening, _process


@pytest.mark.parametrize('method', sorted(METHODS))
@pytest.mark.parametrize('side', ('LONG','SHORT'))
def test_normal_runner_each_report_setup(earnings_opening,method,side):
    price_method=f'GAP_DRIVE_{side}'
    row,quote,now=p11_case(earnings_opening,price_method,method)
    runner=StrategyRunner()
    idea,=_process(runner,row,quote,now)
    assert idea.direction==side and idea.setup_metadata['fundamental_method']==method
    assert _process(runner,row,quote,now)==[]
