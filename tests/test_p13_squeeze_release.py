from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.strategies.volatility_contraction_breakout.bands import measure_squeeze
from src.strategies.volatility_contraction_breakout.strategy import (
    VolatilityBandWidthReplayCandidate, VolatilityKeltnerReplayCandidate,
)
from src.strategy.strategy_runner import StrategyRunner
from test_volatility_contraction_replay import _dispatch, measured_coil, measured_opening


@pytest.mark.parametrize("candidate,variant", [
    (VolatilityBandWidthReplayCandidate, "BANDWIDTH"), (VolatilityKeltnerReplayCandidate, "KELTNER"),
])
def test_squeeze_release_requires_fresh_completed_directional_break(measured_coil, candidate, variant):
    replay, _, quote, now = measured_coil
    bars = list(replay.history.bars)
    bars[2] = replace(bars[2], close=10.60)
    bars[-1] = replace(bars[-1], high=11.50, close=11.48)
    quote = replace(quote, last=11.48, bid=11.47, ask=11.49)
    extra = {"bandwidth_lookback": 3} if variant == "BANDWIDTH" else {}
    row = candidate(**{**vars(replay), "history": replace(replay.history, bars=tuple(bars))},
                    band_period=4, **extra)
    runner = StrategyRunner()
    intent, = _dispatch(runner, row, quote, now)
    assert intent.setup_family_id == "SF_VOLATILITY_SQUEEZE"
    assert intent.setup_metadata["squeeze_variant"] == variant
    assert intent.stop_loss_price == 10.09
    assert intent.setup_metadata["pre_break_upper_band"] < bars[-1].close
    assert _dispatch(runner, row, quote, now) == []
    assert _dispatch(StrategyRunner(), row, quote, now, mode=RunMode.PAPER) == []
    assert _dispatch(StrategyRunner(), row, quote, now - timedelta(seconds=5)) == []
    failure = replace(bars[-1], timestamp=now, open=10.42, close=10.38, low=10.30, high=10.43)
    assert runner.strategies[0].replay_exit_reason(
        intent, bar=failure, assessed_at=now+timedelta(minutes=1), filled_at=now,
    ) == "REPLAY_COIL_BREAK_FAILED"
    assert measure_squeeze(bars[:-1], variant, 4, 3) is None
    assert measure_squeeze(bars[-3:], variant, 4, 3) is None
    assert measure_squeeze(bars[:-1] + [replace(bars[-1], close=10.36)], variant, 4, 3) is None
