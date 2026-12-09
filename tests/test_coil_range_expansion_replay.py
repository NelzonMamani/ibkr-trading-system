from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_contraction_breakout.strategy import VolatilityCoilExpansionReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_contraction_replay import _dispatch, measured_coil


@pytest.fixture
def measured_coil_expansion(measured_coil):
    replay, _, quote, now = measured_coil
    breakout = replace(replay.history.bars[-1], open=10.20, high=10.72, low=10.11)
    history = replace(replay.history, bars=(*replay.history.bars[:-1], breakout))
    return VolatilityCoilExpansionReplayCandidate(
        replay.candidate, history, replay.target_r, replay.maximum_hold, replay.reference_bars,
        replay.maximum_compression_ratio,
    ), quote, now


def test_coil_expansion_has_a_separate_completed_bar_gate(measured_coil, measured_coil_expansion):
    ordinary, _, _, _ = measured_coil
    replay, quote, now = measured_coil_expansion
    ordinary_intent, = _dispatch(StrategyRunner(), ordinary, quote, now)
    assert ordinary_intent.setup_family_id == "SF_VOLATILITY_CONTRACTION"
    assert not _dispatch(StrategyRunner(), replace(replay, history=ordinary.history), quote, now)

    intent, = _dispatch(StrategyRunner(), replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_RANGE_EXPANSION"
    assert intent.trigger_id == "XL_RANGE_BREAK"
    assert intent.setup_metadata["coil_mean_range"] == pytest.approx(0.35)
    assert intent.setup_metadata["breakout_range"] == pytest.approx(0.61)
    assert intent.stop_loss_price == intent.invalidation_level == 10.09

    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.51, 10.58, 10.32, 10.42, 1300, now + timedelta(minutes=1))
    completed = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(strategy_key="volatility_contraction_breakout",
                                                 cycles=(entered, completed), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_COIL_BREAK_FAILED"


@pytest.mark.parametrize("fault", ["no_compression", "weak_volume", "wick_touch", "bearish_breakout",
                                  "floor_breach", "wrong_quote", "trade_before_close", "gap"])
def test_expansion_cannot_replace_valid_coil_or_breakout_evidence(measured_coil_expansion, fault):
    replay, quote, now = measured_coil_expansion
    bars = list(replay.history.bars)
    if fault == "no_compression":
        bars[0:3] = [replace(bar, high=10.44, low=10.09) for bar in bars[:3]]
    if fault == "weak_volume":
        bars[-1] = replace(bars[-1], volume=900)
    if fault == "wick_touch":
        bars[-1] = replace(bars[-1], close=10.44)
    if fault == "bearish_breakout":
        bars[-1] = replace(bars[-1], open=10.62)
    if fault == "floor_breach":
        bars[-1] = replace(bars[-1], low=10.08)
    if fault == "wrong_quote":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    if fault == "trade_before_close":
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    if fault == "gap":
        del bars[1]
    assert _dispatch(StrategyRunner(), replace(replay, history=replace(replay.history, bars=tuple(bars))),
                     quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_coil_expansion_is_sim_only(measured_coil_expansion, mode):
    replay, quote, now = measured_coil_expansion
    assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)
