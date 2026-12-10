from dataclasses import replace
from datetime import timedelta

import pytest

from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.opening_drive.strategy import OpeningDriveReplayCandidate, OpeningDriveRetestReplayCandidate
from test_opening_drive_strategy_modes import _run_replay, measured_opening


@pytest.fixture
def measured_retest(measured_opening):
    opening, quote, now = measured_opening
    retest = Candle(10.38, 10.45, 10.30, 10.41, 1600, opening.history.bars[-1].timestamp + timedelta(minutes=1))
    now += timedelta(minutes=1)
    history = replace(opening.history, bars=opening.history.bars + (retest,),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.41, bid=10.40, ask=10.42, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return OpeningDriveRetestReplayCandidate(opening.candidate, history, opening.target_r,
                                             opening.maximum_hold), quote, now


def test_opening_drive_retest_is_a_separate_gate(measured_opening, measured_retest):
    entry, quote, now = measured_retest
    first_break, first_quote, first_time = measured_opening
    requested_early = replace(entry, history=first_break.history)
    assert _run_replay(StrategyRunner(), requested_early, first_quote, first_time) == []
    requested_break = OpeningDriveReplayCandidate(entry.candidate, entry.history, entry.target_r, entry.maximum_hold)
    assert _run_replay(StrategyRunner(), requested_break, quote, now) == []

    runner = StrategyRunner()
    intent, = _run_replay(runner, entry, quote, now)
    assert intent.synthetic and intent.trigger_id == "XL_ORB_RETEST"
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert intent.setup_metadata["breakout_completed_at_utc"] == "2026-11-13T14:36:00+00:00"
    assert intent.setup_metadata["trigger_completed_at_utc"] == "2026-11-13T14:37:00+00:00"
    assert _run_replay(runner, entry, quote, now) == []


@pytest.mark.parametrize("fault", ["breakout_touch", "no_retest", "gap", "floor_touched",
                                  "weak_break", "weak_retest", "trade_before_retest"])
def test_opening_drive_retest_refuses_unproved_break_and_reclaim(measured_retest, fault):
    entry, quote, now = measured_retest
    opening = entry.history.bars[:-2]
    first, retest = entry.history.bars[-2:]
    if fault == "breakout_touch":
        first = replace(first, close=10.30)
    if fault == "no_retest":
        retest = replace(retest, low=10.301)
    if fault == "gap":
        first = replace(first, timestamp=first.timestamp + timedelta(seconds=5))
    if fault == "floor_touched":
        retest = replace(retest, low=10.10)
    if fault == "weak_break":
        first = replace(first, volume=1000)
    if fault == "weak_retest":
        retest = replace(retest, volume=1000)
    if fault == "trade_before_retest":
        quote = replace(quote, market_timestamp_utc=retest.timestamp + timedelta(seconds=59))
    assert _run_replay(StrategyRunner(), replace(entry, history=replace(entry.history, bars=opening + (first, retest))),
                       quote, now) == []


def test_retest_protects_only_owned_fill_and_exits_on_range_loss(measured_retest):
    entry, quote, now = measured_retest
    contract = entry.candidate.con_id
    completed = entry.history.bars[-1].timestamp + timedelta(minutes=1)
    decision_id = f"P05:{contract}:{completed.isoformat()}"
    opened = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {quote.symbol: quote}, {decision_id: 2})
    bar = Candle(10.40, 10.46, 10.20, 10.29, 1000, now + timedelta(minutes=1))
    closed = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                            exit_bars={decision_id: SimReplayExitBar(contract, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="opening_drive", cycles=(opened, closed),
                                                 requested_quantity=4)
    assert trade.trigger_id == "XL_ORB_RETEST"
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_RANGE_FAILURE"
