import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.volatility_contraction_breakout.offline_replay import replay_observation
from test_volatility_contraction_replay import measured_coil, measured_opening


def test_replay_observation_from_normalized_inputs(measured_coil):
    receipt, _, quote, now = measured_coil
    runner = StrategyRunner()
    settings = dict(variants=["progressive_vcp", "range_break"], reference_bars=3,
                    maximum_compression_ratio=0.50)
    intent, = replay_observation(runner, receipt, quote, now, **settings)
    assert intent.synthetic and intent.symbol == receipt.symbol
    assert replay_observation(runner, receipt, quote, now, **settings) == []


@pytest.mark.parametrize("variants, message", [(["NR7"], "daily history"),
                                              (["unexpected"], "Unknown P13"), ("range_break", "sequence")])
def test_bad_request_rejected_before_runner(measured_coil, variants, message):
    receipt, _, quote, now = measured_coil
    with pytest.raises(ValueError, match=message):
        replay_observation(StrategyRunner(), receipt, quote, now, variants=variants,
                           reference_bars=3, maximum_compression_ratio=0.50)
