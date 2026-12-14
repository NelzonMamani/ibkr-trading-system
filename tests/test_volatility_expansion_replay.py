from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.strategy import (
    VolatilityExpansionAccelerationReplayCandidate, VolatilityExpansionReplayCandidate,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening


@pytest.fixture
def expansion_evidence(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(monkeypatch, "volatility_expansion")
    start = opening.history.bars[0].timestamp
    bars = (
        Candle(10.25, 10.32, 10.20, 10.25, 1000, start),
        Candle(10.25, 10.35, 10.23, 10.27, 1000, start + timedelta(minutes=1)),
        Candle(10.29, 10.34, 10.22, 10.30, 1000, start + timedelta(minutes=2)),
        Candle(10.28, 10.55, 10.27, 10.52, 2000, start + timedelta(minutes=3)),
    )
    now = start + timedelta(minutes=4, seconds=2)
    history = replace(opening.history, bars=bars,
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.52, bid=10.51, ask=10.53, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return replace(opening, history=history), quote, now


def _dispatch(runner, entry, quote, now, *, mode=RunMode.SIM, session="RTH"):
    return runner.process(strategy_key="volatility_expansion", watchlist=[entry], snapshots={entry.symbol: quote},
                          session_label=session, timestamp_utc=now.isoformat(),
                          mode=mode, session_phase="RTH_OPEN")


def test_foreign_replay_evidence_cannot_fall_back_to_volatility_expansion_proxy(expansion_evidence):
    opening, quote, now = expansion_evidence
    assert _dispatch(StrategyRunner(), opening, quote, now) == []


@pytest.fixture
def measured_expansion(expansion_evidence):
    opening, quote, now = expansion_evidence
    replay = VolatilityExpansionReplayCandidate(
        opening.candidate, opening.history, opening.target_r, opening.maximum_hold, baseline_bars=3,
    )
    return replay, quote, now


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_measured_expansion_has_no_non_sim_runner_path(measured_expansion, mode):
    replay, quote, now = measured_expansion
    assert _dispatch(StrategyRunner(), replay, quote, now, mode=mode) == []


@pytest.fixture
def acceleration_expansion(measured_expansion):
    entry, quote, now = measured_expansion
    first, second, third, current = entry.history.bars
    third = replace(third, high=10.36, low=10.20)
    history = replace(entry.history, bars=(first, second, third, current))
    return VolatilityExpansionAccelerationReplayCandidate(
        entry.candidate, history, entry.target_r, entry.maximum_hold, entry.baseline_bars,
    ), quote, now


def test_positive_volatility_acceleration_keeps_the_frozen_session_high(acceleration_expansion):
    entry, quote, now = acceleration_expansion
    runner = StrategyRunner()
    intent, = _dispatch(runner, entry, quote, now)
    assert intent.synthetic and intent.pattern_name == "Multi-bar Acceleration"
    assert intent.setup_family_id == "SF_VOLATILITY_EXPANSION" and intent.trigger_id == "XL_HOD_BREAK"
    assert intent.setup_metadata["acceleration_ranges"] == pytest.approx([0.12, 0.16, 0.28])
    assert intent.setup_metadata["prior_hod"] == 10.36 and intent.stop_loss_price == 10.20
    assert _dispatch(runner, entry, quote, now) == []


@pytest.mark.parametrize("fault", ["equal_ranges", "contraction", "nonrising_closes"])
def test_single_bar_expansion_is_insufficient_for_the_acceleration_family(acceleration_expansion, fault):
    entry, quote, now = acceleration_expansion
    first, second, third, current = entry.history.bars
    if fault == "equal_ranges":
        third = replace(third, high=second.high, low=second.low)
    elif fault == "contraction":
        third = replace(third, high=10.34, low=10.25)
    else:
        third = replace(third, close=second.close)
    history = replace(entry.history, bars=(first, second, third, current))
    ordinary = VolatilityExpansionReplayCandidate(
        entry.candidate, history, entry.target_r, entry.maximum_hold, entry.baseline_bars,
    )
    assert len(_dispatch(StrategyRunner(), ordinary, quote, now)) == 1
    runner = StrategyRunner()
    assert _dispatch(runner, replace(entry, history=history), quote, now) == []
    assert len(_dispatch(runner, entry, quote, now)) == 1


@pytest.mark.parametrize("fault", ["flat_range", "wick_only", "contained", "volume", "forming", "history_gap",
                                  "stale_trigger", "old_trade", "wrong_contract", "bid_within_range", "pre"])
def test_measured_expansion_requires_fresh_completed_range_break(measured_expansion, fault):
    replay, quote, now = measured_expansion
    first, second, third, current = replay.history.bars
    if fault == "flat_range":
        current = replace(current, high=10.39, close=10.38)
    if fault == "wick_only":
        current = replace(current, close=10.35)
    if fault == "contained":
        first = replace(first, high=10.53)
    if fault == "volume":
        current = replace(current, volume=1000)
    if fault == "forming":
        current = replace(current, timestamp=current.timestamp + timedelta(seconds=30))
    if fault == "history_gap":
        second = replace(second, timestamp=second.timestamp + timedelta(seconds=10))
    if fault == "stale_trigger":
        now += timedelta(minutes=1)
        quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    if fault == "old_trade":
        quote = replace(quote, market_timestamp_utc=current.timestamp + timedelta(seconds=59))
    if fault == "wrong_contract":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    if fault == "bid_within_range":
        quote = replace(quote, bid=10.35, ask=10.37)
    replay = replace(replay, history=replace(replay.history, bars=(first, second, third, current)))
    assert _dispatch(StrategyRunner(), replay, quote, now, session="PRE" if fault == "pre" else "RTH") == []


@pytest.mark.parametrize("requested_quantity", [1, 4])
def test_measured_expansion_replays_stop_and_range_failure(measured_expansion, requested_quantity):
    replay, quote, now = measured_expansion
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_VOLATILITY_EXPANSION"
    assert intent.trigger_id == "XL_HOD_BREAK"
    assert intent.stop_loss_price == intent.invalidation_level == 10.20
    assert intent.take_profit_price == pytest.approx(11.19)
    assert intent.setup_metadata["prior_hod"] == 10.35
    assert intent.setup_metadata["baseline_average_range"] == pytest.approx(0.12)
    assert intent.setup_metadata["trigger_bar_range"] == pytest.approx(0.28)
    assert _dispatch(runner, replay, quote, now) == []

    risk = RiskEngine()
    ordinary = risk.evaluate_trade_intent(intent)
    assessment = risk.assess_simulated_trade_intent(intent, assessed_at=now)
    assert not ordinary.allowed and ordinary.execution_blocked
    assert assessment.qualified and assessment.max_simulated_quantity >= requested_quantity

    positions = PositionLifecycleEngine()
    position = PositionLifecycle(symbol=intent.symbol, trader_type=intent.trader_type)
    assert positions.apply_intent(
        position, LifecycleIntent.OPEN, run_mode=RunMode.SIM, requested_quantity=requested_quantity,
        strategy_owner=intent.strategy_name, stop_loss_price=intent.stop_loss_price,
        reason="Measured P08 replay", risk_approved=assessment.qualified,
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
    assert stop["quantity"] == filled and stop["trigger_price"] == 10.20
    assert stop["broker_order_id"] is None

    bar = Candle(10.46, 10.50, 10.25, 10.33, 1300, now + timedelta(minutes=1))
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=bar, assessed_at=bar.timestamp, filled_at=now) is None
    exit_at = bar.timestamp + timedelta(minutes=1)
    # A fill after trigger completion but before assessment cannot support an exit.
    assert strategy.replay_exit_reason(
        intent, bar=bar, assessed_at=exit_at, filled_at=now - timedelta(microseconds=1),
    ) is None
    reason = strategy.replay_exit_reason(intent, bar=bar, assessed_at=exit_at, filled_at=now)
    assert reason == "REPLAY_EXPANSION_FAILURE"
    assert post_fill.record_exit_fill(trade_id=intent.decision_id, fill_price=bar.close,
                                      fill_time=exit_at.isoformat(), actual_qty=filled, reason=reason)["success"]
    assert post_fill.get_trade(intent.decision_id).filled_qty == 0
    assert positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                  requested_quantity=filled, reason=reason).accepted
    assert position.state == PositionState.CLOSED and position.current_size == 0


@pytest.mark.parametrize("outcome", ["protective_stop", "target", "hold_expiry"])
def test_measured_expansion_exit_uses_protection_target_and_clock(measured_expansion, outcome):
    replay, quote, now = measured_expansion
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    strategy = runner.strategies[0]
    if outcome == "protective_stop":
        bar = Candle(10.50, 11.25, 10.20, 10.45, 1000, now + timedelta(minutes=1))
        expected = "REPLAY_BASELINE_LOW_STOP"
    elif outcome == "target":
        bar = Candle(10.70, 11.21, 10.50, 10.95, 1000, now + timedelta(minutes=1))
        expected = "REPLAY_TARGET"
    else:
        bar = Candle(10.50, 10.65, 10.45, 10.51, 1000, now + timedelta(minutes=4))
        expected = "REPLAY_TIME_STOP"
    assert strategy.replay_exit_reason(
        intent, bar=bar, assessed_at=bar.timestamp + timedelta(minutes=1), filled_at=now,
    ) == expected
