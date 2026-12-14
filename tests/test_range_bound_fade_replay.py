from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.engines.trigger_engine import TriggerEngine
from src.core.position_lifecycle_engine import LifecycleIntent, PositionLifecycle, PositionLifecycleEngine, PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.execution.post_fill_lifecycle_engine import PostFillLifecycleEngine
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.strategy import (
    RangeBoundFadeEdgeProbeReplayCandidate, RangeBoundFadeReplayCandidate,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_support_resistance_replay import measured_channel


@pytest.fixture
def measured_fade(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(monkeypatch, "range_bound_fade")
    start = opening.history.bars[0].timestamp
    bars = (
        Candle(10.30, 10.68, 10.00, 10.35, 1000, start),
        Candle(10.35, 10.80, 10.10, 10.30, 1000, start + timedelta(minutes=1)),
        Candle(10.30, 10.70, 10.03, 10.35, 1000, start + timedelta(minutes=2)),
        Candle(10.35, 10.39, 9.90, 9.97, 1400, start + timedelta(minutes=3)),
        Candle(9.98, 10.15, 9.98, 10.08, 1100, start + timedelta(minutes=4)),
    )
    now = start + timedelta(minutes=5, seconds=2)
    history = replace(opening.history, bars=bars,
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.11, bid=10.10, ask=10.13, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    replay = RangeBoundFadeReplayCandidate(opening.candidate, history, 1.0, timedelta(minutes=4), baseline_bars=3)
    return replay, opening, quote, now


def _dispatch(runner, replay, quote, now, *, mode=RunMode.SIM):
    return runner.process(strategy_key="range_bound_fade", watchlist=[replay], snapshots={replay.symbol: quote},
                          session_label="RTH", timestamp_utc=now.isoformat(), mode=mode, session_phase="RTH_OPEN")


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_measured_fade_is_sim_only(measured_fade, mode):
    replay, _, quote, now = measured_fade
    assert _dispatch(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_foreign_replay_cannot_fall_back_to_range_fade_proxy(measured_fade):
    _, opening, quote, now = measured_fade
    assert _dispatch(StrategyRunner(), opening, quote, now) == []


@pytest.mark.parametrize("fault", ["nonoverlapping_box", "no_probe", "probe_touch", "reclaim_touch", "sweep_lost",
                                  "trend_expansion", "old_trade", "gap", "foreign_quote", "target_spent",
                                  "small_reward"])
def test_fade_refuses_unqualified_range_or_reclaim(measured_fade, fault):
    replay, _, quote, now = measured_fade
    first, second, third, probe, reclaim = replay.history.bars
    if fault == "nonoverlapping_box":
        first = replace(first, open=9.30, high=9.78, low=9.10, close=9.35)
    if fault == "no_probe":
        probe = replace(probe, low=10.01, close=10.01)
    if fault == "probe_touch":
        probe = replace(probe, close=10.00)
    if fault == "reclaim_touch":
        reclaim = replace(reclaim, close=10.00)
    if fault == "sweep_lost":
        reclaim = replace(reclaim, low=9.90)
    if fault == "trend_expansion":
        probe = replace(probe, low=9.25)
    if fault == "old_trade":
        quote = replace(quote, market_timestamp_utc=reclaim.timestamp + timedelta(seconds=59))
    if fault == "gap":
        third = replace(third, timestamp=third.timestamp + timedelta(seconds=10))
    if fault == "foreign_quote":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    if fault == "target_spent":
        quote = replace(quote, last=10.40, bid=10.39, ask=10.40)
    if fault == "small_reward":
        quote = replace(quote, last=10.30, bid=10.29, ask=10.31)
    replay = replace(replay, history=replace(replay.history, bars=(first, second, third, probe, reclaim)))
    assert _dispatch(StrategyRunner(), replay, quote, now) == []


@pytest.mark.parametrize("symbol", [None, " ", 321, ["SYN"]])
def test_measured_fade_refuses_invalid_symbol_and_keeps_the_next_row(measured_fade, symbol):
    replay, _, quote, now = measured_fade
    identity = replace(replay.history.contract_identity, symbol=symbol)
    bad_history = replace(replay.history, contract_identity=identity, dispatched_contract_identity=identity)
    bad = replace(replay, candidate=replace(replay.candidate, symbol=symbol), history=bad_history)
    snapshots = {replay.symbol: quote}
    if not isinstance(symbol, list):
        snapshots[symbol] = replace(quote, symbol=symbol)

    intents = StrategyRunner().process(
        strategy_key="range_bound_fade", watchlist=[bad, replay], snapshots=snapshots,
        session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    assert [intent.symbol for intent in intents] == [replay.symbol]


@pytest.mark.parametrize("requested_quantity", [1, 4])
def test_fade_replays_sweep_protection_and_midpoint_exit(measured_fade, requested_quantity):
    replay, _, quote, now = measured_fade
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_KEY_LEVEL_RECLAIM"
    assert intent.trigger_id == "XL_LIQUIDITY_SWEEP_RECLAIM"
    assert intent.stop_loss_price == intent.invalidation_level == 9.90
    assert intent.take_profit_price == pytest.approx(10.40)
    assert intent.setup_metadata["range_lower"] == 10.0
    assert intent.setup_metadata["range_upper"] == 10.80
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
        strategy_owner=intent.strategy_name, stop_loss_price=intent.stop_loss_price,
        reason="Measured P09 replay", risk_approved=assessment.qualified,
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
    assert stop["quantity"] == filled and stop["trigger_price"] == 9.90
    assert stop["broker_order_id"] is None

    bar = Candle(10.13, 10.45, 10.03, 10.41, 1200, now + timedelta(minutes=1))
    strategy = runner.strategies[0]
    assert strategy.replay_exit_reason(intent, bar=bar, assessed_at=bar.timestamp, filled_at=now) is None
    exit_at = bar.timestamp + timedelta(minutes=1)
    # A fill after trigger completion but before assessment cannot support an exit.
    assert strategy.replay_exit_reason(
        intent, bar=bar, assessed_at=exit_at, filled_at=now - timedelta(microseconds=1),
    ) is None
    reason = strategy.replay_exit_reason(intent, bar=bar, assessed_at=exit_at, filled_at=now)
    assert reason == "REPLAY_TARGET"
    assert post_fill.record_exit_fill(trade_id=intent.decision_id, fill_price=intent.take_profit_price,
                                      fill_time=exit_at.isoformat(), actual_qty=filled, reason=reason)["success"]
    assert post_fill.get_trade(intent.decision_id).filled_qty == 0
    assert positions.apply_intent(position, LifecycleIntent.FULL_EXIT, run_mode=RunMode.SIM,
                                  requested_quantity=filled, reason=reason).accepted
    assert position.state == PositionState.CLOSED and position.current_size == 0


@pytest.mark.parametrize(("fault", "reason"), [
    ("wrong_stop", "sweep_low_anchor_mismatch"),
    ("missing_stream", "sweep_measured_minute_stream_required"),
    ("forming", "sweep_latest_completed_minute_required"),
    ("stale", "sweep_latest_completed_minute_required"),
])
def test_sweep_trigger_refuses_invalid_anchor_or_completed_stream(measured_fade, fault, reason):
    replay, _, _, now = measured_fade
    if fault == "forming":
        now -= timedelta(seconds=3)
    if fault == "stale":
        now += timedelta(minutes=1)
    stop = 9.80 if fault == "wrong_stop" else 9.90
    setup = {
        "setup_family_id": "SF_KEY_LEVEL_RECLAIM", "trigger_level": 10.00,
        "stop_level": stop, "invalidation_level": stop,
    }
    if fault != "missing_stream":
        setup["execution_stream"] = {
            "observed_at_utc": now.isoformat(), "execution_trigger_timeframe": "1m", "stream_provenance": "PRESENT",
        }
    trigger, = TriggerEngine().evaluate_triggers(
        symbol=replay.symbol, candles=list(replay.history.bars[-2:]), levels={}, structure={}, setups=[setup],
    )
    assert not trigger["trigger_ready_now"]
    assert trigger["trigger_reason"] == reason


@pytest.fixture
def measured_edge_probe(measured_channel, monkeypatch):
    channel, _, quote, now = measured_channel
    configure_measured_replay(monkeypatch, "range_bound_fade")
    baseline = channel.history.bars[:-2]
    timestamp = channel.history.bars[-2].timestamp
    probe = Candle(10.07, 10.11, 10.03, 10.09, 1400, timestamp)
    now -= timedelta(minutes=1)
    history = replace(channel.history, bars=(*baseline, probe),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.12, bid=10.12, ask=10.13, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return RangeBoundFadeEdgeProbeReplayCandidate(channel.candidate, history, 1.0, channel.maximum_hold, 6), quote, now


def test_range_edge_probe_rotates_to_the_frozen_box_midpoint(measured_edge_probe):
    entry, quote, now = measured_edge_probe
    runner = StrategyRunner()
    intent, = _dispatch(runner, entry, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_BOX_RANGE", "RANGE_EDGE_REJECTION")
    assert intent.stop_loss_price == intent.invalidation_level == 10.03
    assert intent.take_profit_price == pytest.approx(10.24)
    assert intent.setup_metadata["range_lower"] == 10.04 and intent.setup_metadata["edge_probe_high"] == 10.11
    assert _dispatch(runner, entry, quote, now) == []

    cycle = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    exit_bar = Candle(10.15, 10.25, 10.12, 10.23, 1200, now + timedelta(minutes=1))
    completed = SimMarketCycle(
        exit_bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(entry.candidate.con_id, exit_bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="range_bound_fade", cycles=(cycle, completed), requested_quantity=4,
    )
    assert trade.state == PositionState.CLOSED and trade.remaining == 0
    assert trade.initial_protection == trade.entry_filled == 2 and trade.exit_reason == "REPLAY_TARGET"


@pytest.mark.parametrize("fault", ["sloped_box", "missed_edge", "outside_tolerance", "close_at_edge",
                                   "bid_at_high", "quote_precedes_probe", "insufficient_room"])
def test_range_edge_probe_rejects_near_misses_before_consuming(measured_edge_probe, fault):
    entry, quote, now = measured_edge_probe
    bars = list(entry.history.bars)
    probe = bars[-1]
    invalid_quote = quote
    if fault == "sloped_box":
        bars[0] = replace(bars[0], low=10.12)
    elif fault == "missed_edge":
        probe = replace(probe, low=10.05)
    elif fault == "outside_tolerance":
        probe = replace(probe, low=9.99)
    elif fault == "close_at_edge":
        probe = replace(probe, close=10.04)
    elif fault == "bid_at_high":
        invalid_quote = replace(quote, bid=probe.high)
    elif fault == "quote_precedes_probe":
        invalid_quote = replace(quote, market_timestamp_utc=probe.timestamp + timedelta(seconds=59))
    else:
        invalid_quote = replace(quote, last=10.15, bid=10.14, ask=10.16)
    bars[-1] = probe
    rejected = replace(entry, history=replace(entry.history, bars=tuple(bars)))
    runner = StrategyRunner()
    assert _dispatch(runner, rejected, invalid_quote, now) == []
    assert len(_dispatch(runner, entry, quote, now)) == 1


@pytest.mark.parametrize("kind,family", [
    ("failure", "SF_RANGE_FAILURE"), ("rotation", "SF_RANGE_BOUND_FADE"), ("vwap", "SF_VWAP_FADE"),
])
def test_named_range_fades_protect_partial_fill_and_exit(measured_fade, kind, family):
    from src.strategies.range_bound_fade.strategy import (
        RangeFailureReplayCandidate, RangeRotationReplayCandidate, RangeVwapFadeReplayCandidate,
    )
    base, _, quote, now = measured_fade
    bars = list(base.history.bars)
    if kind == "failure":
        candidate_type = RangeFailureReplayCandidate
        bars[-2] = replace(bars[-2], open=10.05, volume=900)
    elif kind == "rotation":
        candidate_type = RangeRotationReplayCandidate
        for index, close in enumerate((10.1, 10.65, 10.13)):
            bars[index] = replace(bars[index], close=close)
    else:
        candidate_type = RangeVwapFadeReplayCandidate
    replay = candidate_type(base.candidate, replace(base.history, bars=tuple(bars)), base.target_r,
                            base.maximum_hold, base.baseline_bars)
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.setup_family_id == family
    assert intent.trigger_id == "XL_LIQUIDITY_SWEEP_RECLAIM"
    assert intent.stop_loss_price == 9.9
    target = (sum((bar.high + bar.low + bar.close) * bar.volume for bar in bars[:-2])
              / (3 * sum(bar.volume for bar in bars[:-2]))) if kind == "vwap" else 10.4
    assert intent.take_profit_price == pytest.approx(target)
    assert not _dispatch(runner, replay, quote, now)
    for mode in (RunMode.READ_ONLY, RunMode.PAPER, RunMode.LIVE):
        assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.13, 10.60, 10.01, 10.45, 1000, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={intent.decision_id: SimReplayExitBar(base.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="range_bound_fade",
                                                  cycles=(entry, exit_cycle), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_TARGET"

    if kind == "failure":
        bars[-1] = replace(bars[-1], volume=bars[-2].volume)
    elif kind == "rotation":
        bars[1] = replace(bars[1], close=10.4)
    else:
        # Positive midpoint reward can still be insufficient for the VWAP objective.
        replay = replace(replay, target_r=1.16)
    assert not _dispatch(StrategyRunner(), replace(replay, history=replace(replay.history, bars=tuple(bars))), quote, now)


def test_completed_box_requires_two_candle_sweep_and_preserves_family(measured_edge_probe):
    from src.strategies.range_bound_fade.strategy import RangeBoundFadeBoxSweepReplayCandidate

    edge, quote, now = measured_edge_probe
    old_probe = edge.history.bars[-1]
    sweep = replace(old_probe, low=9.99, close=10.01)
    reclaim = Candle(10.01, 10.12, 10.00, 10.09, 1200, old_probe.timestamp + timedelta(minutes=1))
    now += timedelta(minutes=1)
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    history = replace(edge.history, bars=(*edge.history.bars[:-1], sweep, reclaim),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    entry = RangeBoundFadeBoxSweepReplayCandidate(edge.candidate, history, 0.5, edge.maximum_hold, 6)
    intent, = _dispatch(StrategyRunner(), entry, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_BOX_RANGE", "XL_LIQUIDITY_SWEEP_RECLAIM")
    assert intent.stop_loss_price == sweep.low
    assert intent.take_profit_price == pytest.approx(10.24)
    no_sweep = replace(entry, history=replace(history, bars=(*history.bars[:-2], old_probe, reclaim)))
    assert not _dispatch(StrategyRunner(), no_sweep, quote, now)
