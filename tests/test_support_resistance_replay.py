from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.strategy import SupportResistanceReplayCandidate
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening


@pytest.fixture
def measured_channel(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(monkeypatch, "support_resistance_channel")
    start = opening.history.bars[0].timestamp
    rows = [
        (10.25, 10.44, 10.04, 10.35, 1200),
        (10.35, 10.43, 10.05, 10.25, 1100),
        (10.25, 10.44, 10.04, 10.36, 1000),
        (10.36, 10.43, 10.05, 10.26, 900),
        (10.26, 10.44, 10.04, 10.35, 1000),
        (10.35, 10.43, 10.05, 10.40, 1100),
        (10.40, 10.50, 10.39, 10.48, 1600),
        (10.48, 10.52, 10.43, 10.51, 1250),
    ]
    bars = tuple(Candle(*row, timestamp=start + timedelta(minutes=index)) for index, row in enumerate(rows))
    now = start + timedelta(minutes=8, seconds=2)
    history = replace(opening.history, bars=bars,
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.51, bid=10.50, ask=10.52, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    replay = SupportResistanceReplayCandidate(opening.candidate, history, 1.0, timedelta(minutes=4))
    return replay, opening, quote, now


def _dispatch(runner, replay, quote, now, *, mode=RunMode.SIM):
    return runner.process(strategy_key="support_resistance_channel", watchlist=[replay], snapshots={replay.symbol: quote},
                          session_label="RTH", timestamp_utc=now.isoformat(), mode=mode, session_phase="RTH_OPEN")


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_measured_channel_is_sim_only(measured_channel, mode):
    replay, _, quote, now = measured_channel
    assert _dispatch(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_foreign_replay_cannot_fall_back_to_channel_proxy(measured_channel):
    _, opening, quote, now = measured_channel
    assert _dispatch(StrategyRunner(), opening, quote, now) == []


@pytest.mark.parametrize("fault", ["nonflat", "wick_only", "weak_break", "no_retest", "deep_retest",
                                  "close_inside", "forming", "quote_precedes_retest", "wrong_contract",
                                  "no_projection_room"])
def test_channel_refuses_unqualified_break_or_retest(measured_channel, fault):
    replay, _, quote, now = measured_channel
    bars = list(replay.history.bars)
    breakout, retest = bars[-2:]
    if fault == "nonflat":
        bars[2] = replace(bars[2], high=10.35, close=10.29)
    if fault == "wick_only":
        breakout = replace(breakout, close=10.44)
    if fault == "weak_break":
        breakout = replace(breakout, volume=1000)
    if fault == "no_retest":
        retest = replace(retest, low=10.45)
    if fault == "deep_retest":
        retest = replace(retest, low=10.39)
    if fault == "close_inside":
        retest = replace(retest, close=10.44)
    if fault == "forming":
        now -= timedelta(seconds=3)
        quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
        replay = replace(replay, history=replace(replay.history, completed_at_utc=now.isoformat(),
                                               request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat()))
    if fault == "quote_precedes_retest":
        quote = replace(quote, market_timestamp_utc=retest.timestamp + timedelta(seconds=59))
    if fault == "wrong_contract":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    if fault == "no_projection_room":
        quote = replace(quote, last=10.77, bid=10.76, ask=10.78)
    bars[-2:] = [breakout, retest]
    replay = replace(replay, history=replace(replay.history, bars=tuple(bars)))
    assert _dispatch(StrategyRunner(), replay, quote, now) == []


@pytest.mark.parametrize("requested_quantity", [1, 4])
def test_channel_replays_retest_protection_and_failed_resistance_exit(measured_channel, requested_quantity):
    replay, _, quote, now = measured_channel
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_KEY_LEVEL_BREAK"
    assert intent.trigger_id == "XL_RANGE_BREAK"
    assert intent.stop_loss_price == intent.invalidation_level == 10.43
    assert intent.take_profit_price == pytest.approx(10.84)
    assert intent.setup_metadata["channel_branch"] == "LONG_ABOVE_RESISTANCE_RETEST"
    assert intent.setup_metadata["channel_resistance"] == 10.44
    assert intent.setup_metadata["channel_support"] == 10.04
    assert _dispatch(runner, replay, quote, now) == []

    risk = RiskEngine()
    assessment = risk.assess_simulated_trade_intent(intent, assessed_at=now)
    ordinary = risk.evaluate_trade_intent(intent)
    assert not ordinary.allowed and ordinary.execution_blocked
    assert assessment.qualified and assessment.max_simulated_quantity >= requested_quantity
    positions = PositionLifecycleEngine()
    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    assert positions.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=requested_quantity,
        strategy_owner=intent.strategy_name, reason="Measured P10 replay",
        stop_loss_price=intent.stop_loss_price, risk_approved=assessment.qualified,
    ).accepted
    filled = position.current_size
    assert filled == (1 if requested_quantity == 1 else 2)
    post_fill = PostFillLifecycleEngine(run_mode="SIM")
    protected = post_fill.activate_trade_management_after_fill(
        trade_id=intent.decision_id, symbol=intent.symbol, side=intent.direction, strategy_id=intent.strategy_name,
        intended_qty=requested_quantity, filled_qty=filled, avg_fill_price=quote.ask, preserve_selected_protection=True,
        stop_loss_price=intent.stop_loss_price, take_profit_price=intent.take_profit_price,
    )
    assert protected["success"]
    stop = protected["installed_stop_metadata"]
    assert stop["quantity"] == filled and stop["trigger_price"] == 10.43 and stop["broker_order_id"] is None

    bar = Candle(10.50, 10.55, 10.432, 10.435, 1200, now + timedelta(minutes=1))
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=bar, assessed_at=bar.timestamp, filled_at=now) is None
    exit_at = bar.timestamp + timedelta(minutes=1)
    reason = strategy.replay_exit_reason(intent, bar=bar, assessed_at=exit_at, filled_at=now)
    assert reason == "REPLAY_CHANNEL_RETEST_FAILED"
    assert post_fill.record_exit_fill(trade_id=intent.decision_id, fill_price=bar.close,
                                      fill_time=exit_at.isoformat(), actual_qty=filled, reason=reason)["success"]
    assert post_fill.get_trade(intent.decision_id).filled_qty == 0
    assert positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                  requested_quantity=filled, reason=reason).accepted
    assert position.state == PositionState.CLOSED and position.current_size == 0
