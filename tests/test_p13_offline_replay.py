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


def test_exit_refuses_fill_before_entry_assessment(measured_coil):
    from datetime import timedelta
    from src.strategies.common.candles.candle_types import Candle
    from src.strategies.volatility_contraction_breakout.strategy import VolatilityContractionBreakoutStrategy

    replay, _, quote, now = measured_coil
    intent, = replay_observation(StrategyRunner(), replay, quote, now, variants=["progressive_vcp", "range_break"], reference_bars=3, maximum_compression_ratio=0.50)
    strategy = VolatilityContractionBreakoutStrategy()
    stop = intent.stop_loss_price
    bar = Candle(stop, stop + .01, stop - .01, stop, 100, now + timedelta(minutes=1))
    facts = dict(bar=bar, assessed_at=now + timedelta(minutes=2))
    assert strategy.replay_exit_reason(intent, filled_at=now, **facts)
    assert strategy.replay_exit_reason(intent, filled_at=now - timedelta(microseconds=1), **facts) is None
