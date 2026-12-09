from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.vwap_reclaim.strategy import VwapKeyLevelReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_sim_market_replay import forbid_broker
from test_vwap_reclaim_replay import _dispatch, measured_reclaim


@pytest.fixture
def measured_key_reclaim(measured_reclaim):
    replay, quote, _ = measured_reclaim
    start = replay.history.bars[0].timestamp
    opening = tuple(
        Candle(10.33, 10.40, 10.25, 10.33, 1000, start + timedelta(minutes=index))
        for index in range(5)
    )
    accepted = Candle(10.38, 10.50, 10.32, 10.46, 1200, start + timedelta(minutes=5))
    sweep = Candle(10.45, 10.50, 10.20, 10.29, 1100, start + timedelta(minutes=6))
    reclaim = Candle(10.29, 10.48, 10.22, 10.42, 2000, start + timedelta(minutes=7))
    now = start + timedelta(minutes=8, seconds=2)
    history = replace(replay.history, bars=opening + (accepted, sweep, reclaim),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    quote = replace(quote, last=10.42, bid=10.41, ask=10.43, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return VwapKeyLevelReplayCandidate(replay.candidate, history, replay.target_r, replay.maximum_hold), quote, now


@pytest.mark.parametrize("later_entry", [False, True], ids=["decision-cycle-fill", "later-fill"])
def test_key_level_reclaim_protects_only_owned_sim_fill_and_exits_on_key_loss(
        measured_key_reclaim, later_entry):
    replay, quote, now = measured_key_reclaim
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_KEY_LEVEL_RECLAIM"
    assert intent.trigger_id == "XL_LIQUIDITY_SWEEP_RECLAIM"
    assert intent.setup_metadata["key_level"] == 10.40
    assert intent.setup_metadata["vwap"] < 10.37
    assert intent.stop_loss_price == intent.invalidation_level == 10.20
    assert not _dispatch(runner, replay, quote, now)

    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    cycles = [entered]
    if later_entry:
        cycles = [replace(entered, entry_fills={})]
        receipt = SimReplayEntryFill(replay.candidate.con_id, 2, quote.ask)
        wrong_contract = replace(receipt, contract_id=receipt.contract_id + 1)
        foreign = SimMarketCycle(
            now + timedelta(seconds=15), "RTH", "RTH_OPEN",
            later_entry_fills={intent.decision_id: wrong_contract},
        )
        cycles.append(foreign)
        pending, = ReplayEngine().replay_market_cycles(
            strategy_key="vwap_reclaim", cycles=cycles, requested_quantity=4,
        )
        assert pending.state == PositionState.PENDING_ENTRY
        assert pending.remaining == pending.working_protection == 0
        fill = replace(foreign, assessed_at=now + timedelta(seconds=30),
                       later_entry_fills={intent.decision_id: receipt})
        cycles.extend([fill, replace(fill, assessed_at=now + timedelta(seconds=45))])
    bar = Candle(10.41, 10.45, 10.35, 10.37, 1300, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(strategy_key="vwap_reclaim", cycles=(*cycles, exit_cycle),
                                                 requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.exit_reason == "REPLAY_KEY_LEVEL_LOSS"
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0


@pytest.mark.parametrize("fault", ["no_acceptance", "below_vwap_only", "floor_lost", "above_key_only",
                                  "weak_reclaim", "different_contract", "pre_reclaim_trade",
                                  "incomplete_opening", "gapped_sweep"])
def test_key_level_reclaim_refuses_unproved_setup(measured_key_reclaim, fault):
    replay, quote, now = measured_key_reclaim
    opening = replay.history.bars[:-3]
    accepted, sweep, reclaim = replay.history.bars[-3:]
    if fault == "no_acceptance":
        accepted = replace(accepted, close=10.40)
    if fault == "below_vwap_only":
        reclaim = replace(reclaim, close=10.39)
    if fault == "floor_lost":
        reclaim = replace(reclaim, low=10.20)
    if fault == "above_key_only":
        sweep = replace(sweep, close=10.36)
    if fault == "weak_reclaim":
        reclaim = replace(reclaim, volume=1000)
    if fault == "different_contract":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    if fault == "pre_reclaim_trade":
        quote = replace(quote, market_timestamp_utc=reclaim.timestamp + timedelta(seconds=59))
    if fault == "incomplete_opening":
        opening = opening[1:]
    if fault == "gapped_sweep":
        sweep = replace(sweep, timestamp=sweep.timestamp + timedelta(seconds=5))
    history = replace(replay.history, bars=opening + (accepted, sweep, reclaim))
    assert not _dispatch(StrategyRunner(), replace(replay, history=history), quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_key_level_reclaim_is_sim_only(measured_key_reclaim, mode):
    replay, quote, now = measured_key_reclaim
    assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)


def test_first_qualified_opening_high_cannot_move_retroactively(measured_key_reclaim):
    replay, quote, now = measured_key_reclaim
    runner = StrategyRunner()
    weak_quote = replace(quote, ask=10.40, bid=10.39)
    assert not _dispatch(runner, replay, weak_quote, now)
    first, *rest = replay.history.bars
    changed = replace(replay.history, bars=(replace(first, high=10.41), *rest))
    stronger = replace(quote, ask=10.44, bid=10.42)
    assert not _dispatch(runner, replace(replay, history=changed), stronger, now)
    assert _dispatch(runner, replay, quote, now)


@pytest.mark.parametrize("bad_receipt", [
    pytest.param({"error_code": 162}, id="request-error"),
    pytest.param({"partial_count": 2}, id="partial-count"),
])
def test_bad_history_cannot_freeze_the_opening_high(measured_key_reclaim, bad_receipt):
    replay, quote, now = measured_key_reclaim
    first, *rest = replay.history.bars
    history = replace(replay.history, bars=(replace(first, high=10.41), *rest), **bad_receipt)
    stronger = replace(quote, ask=10.44, bid=10.42)
    runner = StrategyRunner()

    assert _dispatch(runner, replace(replay, history=history), stronger, now) == []
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.setup_family_id == "SF_KEY_LEVEL_RECLAIM" and intent.setup_metadata["key_level"] == 10.40
