from dataclasses import replace
from datetime import timedelta

import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_contraction_breakout.strategy import VolatilityShapeReplayCandidate
from test_volatility_contraction_replay import measured_coil, measured_opening, _dispatch


@pytest.mark.parametrize("kind", ["progressive_vcp", "ascending_triangle", "pennant"])
@pytest.mark.parametrize("fault", [None, "low_volume", "broken_floor", "wrong_geometry"])
def test_shape_through_strategy_runner(measured_coil, kind, fault):
    base, _, quote, now = measured_coil
    bars = list(base.history.bars)
    bars[:3] = [replace(b, open=9.9, low=9.8, close=10.4) for b in bars[:3]]
    highs = [10.44, 10.44, 10.43, 10.43, 10.42, 10.42]
    if kind == "pennant":
        highs = [10.47, 10.47, 10.43, 10.43, 10.39, 10.39]
    for i, b in enumerate(bars[3:9]):
        floor = [10.10, 10.20, 10.30][i // 2]
        low, high = floor + 0.01, highs[i] - 0.01
        bars[3+i] = Candle(high if i%2 == 0 else low, highs[i], floor,
                            low if i%2 == 0 else high, 600 - 40*i, b.timestamp)
    if fault == "low_volume":
        bars[-1] = replace(bars[-1], volume=200)
    if fault == "broken_floor":
        bars[-1] = replace(bars[-1], low=10.29)
    if fault == "wrong_geometry":
        bars[-2] = replace(bars[-2], low=9.99)
        bars[-3] = replace(bars[-3], low=9.99)
    candidate = VolatilityShapeReplayCandidate(
        base.candidate, replace(base.history, bars=tuple(bars)), 1.5, timedelta(minutes=5), 3, 0.5, kind)
    runner = StrategyRunner()
    results = _dispatch(runner, candidate, quote, now)
    if fault:
        assert results == []
    else:
        intent, = results
        assert intent.setup_metadata["replay_pattern_id"] == kind
        assert intent.stop_loss_price == pytest.approx(10.30)
        assert _dispatch(runner, candidate, quote, now) == []
