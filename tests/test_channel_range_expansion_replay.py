from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.strategy import ChannelRangeExpansionReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import _dispatch, measured_channel


@pytest.fixture
def measured_channel_expansion(measured_channel):
    replay, _, quote, now = measured_channel
    baseline = replay.history.bars[:-2]
    breakout = replace(replay.history.bars[-2], open=10.20, high=10.70, low=10.06, close=10.49)
    now -= timedelta(minutes=1)
    quote = replace(quote, last=10.49, bid=10.48, ask=10.50, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    history = replace(replay.history, bars=baseline + (breakout,), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    return ChannelRangeExpansionReplayCandidate(replay.candidate, history, 0.7, replay.maximum_hold), quote, now


def test_expanding_channel_uses_the_measured_support_and_existing_sim_exit(measured_channel_expansion):
    replay, quote, now = measured_channel_expansion
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_RANGE_EXPANSION"
    assert intent.trigger_id == "XL_RANGE_BREAK"
    assert intent.stop_loss_price == intent.invalidation_level == 10.04
    assert intent.take_profit_price == pytest.approx(10.84)
    assert intent.setup_metadata["channel_resistance"] == 10.44
    assert intent.setup_metadata["breakout_completed_at_utc"] == intent.setup_metadata["trigger_completed_at_utc"]
    assert not _dispatch(runner, replay, quote, now)

    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.47, 10.52, 10.35, 10.43, 1300, now + timedelta(minutes=1))
    completed = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(strategy_key="support_resistance_channel",
                                                 cycles=(entered, completed), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_CHANNEL_RESISTANCE_LOSS"


@pytest.mark.parametrize("fault", ["ordinary_range", "close_touches", "no_participation",
                                  "support_touches", "quote_in_channel", "old_trade",
                                  "foreign", "no_projection_room", "forming_bar"])
def test_expanding_channel_requires_directional_geometry_and_current_receipt(measured_channel_expansion, fault):
    replay, quote, now = measured_channel_expansion
    breakout = replay.history.bars[-1]
    if fault == "ordinary_range":
        breakout = replace(breakout, low=10.19, high=10.54)
    if fault == "close_touches":
        breakout = replace(breakout, close=10.44)
    if fault == "no_participation":
        breakout = replace(breakout, volume=900)
    if fault == "support_touches":
        breakout = replace(breakout, low=10.04)
    if fault == "quote_in_channel":
        quote = replace(quote, bid=10.44, ask=10.46, last=10.45)
    if fault == "old_trade":
        quote = replace(quote, market_timestamp_utc=breakout.timestamp + timedelta(seconds=59))
    if fault == "foreign":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    if fault == "no_projection_room":
        quote = replace(quote, bid=10.77, ask=10.79, last=10.78)
    if fault == "forming_bar":
        breakout = replace(breakout, timestamp=breakout.timestamp + timedelta(seconds=3))
    history = replace(replay.history, bars=(*replay.history.bars[:-1], breakout))
    assert _dispatch(StrategyRunner(), replace(replay, history=history), quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_expanding_channel_is_sim_only(measured_channel_expansion, mode):
    replay, quote, now = measured_channel_expansion
    assert _dispatch(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_box_break_uses_measured_rectangle_and_approved_range_trigger(measured_channel_expansion):
    from src.strategies.support_resistance_channel.strategy import ChannelBoxBreakReplayCandidate

    base, quote, now = measured_channel_expansion
    replay = ChannelBoxBreakReplayCandidate(base.candidate, base.history, base.target_r, base.maximum_hold)
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_BOX_RANGE", "XL_RANGE_BREAK")
    assert intent.setup_metadata["channel_branch"] == "LONG_BOX_BREAK"
    assert intent.stop_loss_price == intent.setup_metadata["channel_support"]
    assert not _dispatch(runner, replay, quote, now)
    unbroken = replace(replay.history.bars[-1], close=intent.setup_metadata["channel_resistance"])
    history = replace(replay.history, bars=(*replay.history.bars[:-1], unbroken))
    assert not _dispatch(StrategyRunner(), replace(replay, history=history), quote, now)
    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.47, 10.52, 10.35, 10.43, 1300, now + timedelta(minutes=1))
    exited = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                            exit_bars={intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="support_resistance_channel",
                                                 cycles=(entered, exited), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_CHANNEL_RESISTANCE_LOSS"
