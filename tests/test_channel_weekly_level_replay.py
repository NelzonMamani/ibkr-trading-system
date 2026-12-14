from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.strategy import ChannelWeeklyLevelReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_support_resistance_replay import _dispatch, measured_channel


@pytest.fixture
def weekly_channel(measured_channel):
    channel, _, quote, now = measured_channel
    opened = channel.history[0].timestamp
    week_start = opened.replace(hour=5, minute=0) - timedelta(days=11)
    history = replace(channel.history, request_id=203,
                      bars=(Candle(10.0, 10.44, 9.8, 10.22, 400000, week_start),),
                      request_spec=replace(channel.history.request_spec, bar_size_setting="1 week",
                                           format_date=1, timestamp_semantics="SIM_WEEK_START"),
                      request_dispatched_at_utc=(opened - timedelta(seconds=2)).isoformat(),
                      completed_at_utc=(opened - timedelta(seconds=1)).isoformat())
    return ChannelWeeklyLevelReplayCandidate(channel.candidate, channel.history, channel.target_r,
                                             channel.maximum_hold, history), quote, now


def test_weekly_retest_replay_owns_partial_fill_and_protects_it(weekly_channel):
    entry, quote, now = weekly_channel
    runner = StrategyRunner()
    intent, = _dispatch(runner, entry, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_WEEKLY_LEVEL_INTERACTION", "XL_RANGE_BREAK")
    assert intent.setup_metadata["weekly_resistance"] == 10.44
    assert intent.stop_loss_price == 10.43 and intent.take_profit_price == pytest.approx(10.84)
    assert not _dispatch(runner, entry, quote, now)
    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.53, 10.86, 10.50, 10.84, 1250, now + timedelta(minutes=1))
    exited = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                            exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="support_resistance_channel",
                                                 cycles=(entered, exited), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_TARGET"


@pytest.mark.parametrize("fault", ["wrong_week", "partial", "wrong_contract", "late", "premature",
                                    "adjusted", "unrelated_level", "unretested_level", "duplicate_request"])
def test_weekly_retest_refuses_unqualified_weekly_data(weekly_channel, fault):
    entry, quote, now = weekly_channel
    week = entry.weekly_history
    bar = week[0]
    if fault == "wrong_week":
        week = replace(week, bars=(replace(bar, timestamp=bar.timestamp + timedelta(days=7)),))
    elif fault == "partial":
        week = replace(week, partial_count=1)
    elif fault == "wrong_contract":
        week = replace(week, dispatched_contract_identity=replace(week.contract_identity, con_id=55))
    elif fault == "late":
        week = replace(week, completed_at_utc=now.isoformat())
    elif fault == "premature":
        week = replace(week, request_dispatched_at_utc=(bar.timestamp + timedelta(days=2)).isoformat())
    elif fault == "adjusted":
        week = replace(week, request_spec=replace(week.request_spec, what_to_show="ADJUSTED_LAST"))
    elif fault == "duplicate_request":
        week = replace(week, request_id=entry.history.request_id)
    else:
        week = replace(week, bars=(replace(bar, high=11.0 if fault == "unrelated_level" else 10.425),))
    assert not _dispatch(StrategyRunner(), replace(entry, weekly_history=week), quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_weekly_level_replay_keeps_broker_modes_closed(weekly_channel, mode):
    entry, quote, now = weekly_channel
    assert not _dispatch(StrategyRunner(), entry, quote, now, mode=mode)
