from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.support_resistance_channel.strategy import ChannelVwapReclaimReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_sim_market_replay import forbid_broker
from test_support_resistance_replay import _dispatch, measured_channel


@pytest.fixture
def measured_support_reclaim(measured_channel):
    channel, _, quote, now = measured_channel
    baseline = channel.history.bars[:-2]
    probe = Candle(10.19, 10.19, 9.98, 10.01, 1000, channel.history.bars[-2].timestamp)
    reclaim = Candle(10.01, 10.34, 10.00, 10.30, 1800, channel.history.bars[-1].timestamp)
    history = replace(channel.history, bars=(*baseline, probe, reclaim))
    quote = replace(quote, last=10.30, bid=10.29, ask=10.31)
    return ChannelVwapReclaimReplayCandidate(channel.candidate, history, 0.34, channel.maximum_hold), quote, now


def test_channel_support_reclaim_targets_the_frozen_opposite_boundary(measured_support_reclaim):
    candidate, quote, now = measured_support_reclaim
    runner = StrategyRunner()
    intent, = _dispatch(runner, candidate, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_KEY_LEVEL_RECLAIM", "XL_VWAP_RECLAIM")
    assert intent.setup_metadata["channel_branch"] == "LONG_SUPPORT_RECLAIM"
    assert intent.setup_metadata["channel_support"] == 10.04
    assert 10.04 < intent.setup_metadata["vwap"] < quote.bid
    assert intent.stop_loss_price == intent.invalidation_level == 9.98
    assert intent.take_profit_price == intent.setup_metadata["channel_resistance"] == 10.44
    assert not _dispatch(runner, candidate, quote, now)

    key, contract_id = intent.decision_id, candidate.candidate.con_id
    pending = SimMarketCycle(now, "RTH", "RTH_OPEN", (candidate,), {candidate.symbol: quote})
    filled = SimMarketCycle(now + timedelta(seconds=30), "RTH", "RTH_OPEN",
                            later_entry_fills={key: SimReplayEntryFill(contract_id, 2, quote.ask)})
    loss = Candle(10.31, 10.34, 10.00, 10.02, 1100, now + timedelta(minutes=1))
    closed_bar = SimMarketCycle(loss.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={key: SimReplayExitBar(contract_id, loss)})
    held, = ReplayEngine().replay_market_cycles(
        strategy_key="support_resistance_channel", cycles=(pending, filled), requested_quantity=4,
    )
    assert held.state == PositionState.PARTIALLY_FILLED
    assert held.entry_filled == held.initial_protection == held.working_protection == 2
    closed, = ReplayEngine().replay_market_cycles(
        strategy_key="support_resistance_channel", cycles=(pending, filled, closed_bar), requested_quantity=4,
    )
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.exit_reason == "REPLAY_CHANNEL_SUPPORT_LOSS"


@pytest.mark.parametrize("fault", ["unflat_baseline", "probe_inside", "stop_lost", "below_vwap",
                                  "weak_volume", "opposite_level_spent", "foreign_quote", "stale_quote"])
def test_channel_support_reclaim_refuses_unqualified_setup(measured_support_reclaim, fault):
    candidate, quote, now = measured_support_reclaim
    bars = list(candidate.history.bars)
    if fault == "unflat_baseline":
        bars[2] = replace(bars[2], high=10.36)
    elif fault == "probe_inside":
        bars[-2] = replace(bars[-2], close=10.06)
    elif fault == "stop_lost":
        bars[-1] = replace(bars[-1], low=9.98)
    elif fault == "below_vwap":
        quote = replace(quote, last=10.20, bid=10.19, ask=10.21)
    elif fault == "weak_volume":
        bars[-1] = replace(bars[-1], volume=800)
    elif fault == "opposite_level_spent":
        quote = replace(quote, last=10.44, bid=10.43, ask=10.44)
    elif fault == "foreign_quote":
        quote = replace(quote, con_id=candidate.candidate.con_id + 1)
    else:
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    candidate = replace(candidate, history=replace(candidate.history, bars=tuple(bars)))
    assert not _dispatch(StrategyRunner(), candidate, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_channel_support_reclaim_is_sim_only(measured_support_reclaim, mode):
    candidate, quote, now = measured_support_reclaim
    assert not _dispatch(StrategyRunner(), candidate, quote, now, mode=mode)


@pytest.mark.parametrize("fault", ["untyped_scanner_row", "unrepresentable_reference", "partial_history"])
def test_channel_reclaim_requires_typed_successful_receipts(measured_support_reclaim, fault):
    replay, quote, now = measured_support_reclaim
    if fault == "untyped_scanner_row":
        malformed = replace(replay, candidate=SimpleNamespace(symbol=replay.symbol))
    elif fault == "unrepresentable_reference":
        malformed = replace(replay, candidate=replace(replay.candidate, reference_price=10**400))
    else:
        malformed = replace(replay, history=replace(replay.history, partial_count=2))

    runner = StrategyRunner()
    assert not _dispatch(runner, malformed, quote, now)
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.trigger_id == "XL_VWAP_RECLAIM" and intent.stop_loss_price == 9.98
    assert intent.take_profit_price == 10.44


@pytest.mark.parametrize("high", [10.44, 10.45])
def test_channel_reclaim_rejects_spent_resistance_before_quote(measured_support_reclaim, high):
    candidate, quote, now = measured_support_reclaim
    bars = candidate.history.bars
    spent = replace(candidate, history=replace(candidate.history, bars=(*bars[:-1], replace(bars[-1], high=high))))
    runner = StrategyRunner()
    assert not _dispatch(runner, spent, quote, now)
    intent, = _dispatch(runner, candidate, quote, now)
    assert intent.take_profit_price == 10.44
