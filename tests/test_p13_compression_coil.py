from dataclasses import fields, replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.strategies.volatility_contraction_breakout.strategy import VolatilityCompressionCoilReplayCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_volatility_contraction_replay import _dispatch, measured_coil, measured_opening


@pytest.mark.parametrize("shrinks,mode,expected", [
    (True, RunMode.SIM, True), (False, RunMode.SIM, False), (True, RunMode.PAPER, False),
])
def test_compression_coil_requires_progressive_range_and_owned_break(measured_coil, shrinks, mode, expected):
    base, _, quote, now = measured_coil
    bars = list(base.history.bars)
    if shrinks:
        for index in range(3, 9):
            bars[index] = replace(bars[index], low=bars[index].low + 0.001 * (index - 3))
    replay = VolatilityCompressionCoilReplayCandidate(**{f.name: getattr(base, f.name) for f in fields(base)})
    replay = replace(replay, history=replace(base.history, bars=tuple(bars)))
    runner = StrategyRunner()
    intents = _dispatch(runner, replay, quote, now, mode=mode)
    assert bool(intents) is expected
    if expected:
        intent, = intents
        assert (intent.setup_family_id, intent.trigger_id) == ("SF_COMPRESSION_COIL", "XL_RANGE_BREAK")
        assert intent.stop_loss_price < quote.bid < intent.take_profit_price
        # The frozen level controls the exit even as the one-minute window moves.
        lost = replace(bars[-1], low=10.30, close=10.40, timestamp=now)
        reason = runner.strategies[0].replay_exit_reason(
            intent, bar=lost, assessed_at=now + timedelta(minutes=1), filled_at=now,
        )
        assert reason == "REPLAY_COIL_BREAK_FAILED"
