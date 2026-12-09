from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.volatility_expansion.strategy import (
    VolatilityExpansionRangeReplayCandidate,
    VolatilityExpansionReplayCandidate,
)
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_coil_replay import measured_local_coil
from test_volatility_expansion_replay import _dispatch, expansion_evidence


@pytest.fixture
def local_rectangle_expansion(measured_local_coil):
    coil, quote, now = measured_local_coil
    first, *middle, breakout = coil.history.bars
    rectangle = tuple(replace(bar, high=10.43 + .01 * (index % 2)) for index, bar in enumerate(middle))
    history = replace(coil.history, bars=(first, *rectangle, breakout))
    replay = VolatilityExpansionRangeReplayCandidate(
        coil.candidate, history, coil.target_r, coil.maximum_hold, baseline_bars=6,
    )
    return replay, replace(coil, history=history), quote, now


def test_local_range_can_expand_without_a_narrowing_coil_or_a_new_day_high(local_rectangle_expansion):
    replay, coil, quote, now = local_rectangle_expansion
    assert not _dispatch(StrategyRunner(), coil, quote, now)
    broad = VolatilityExpansionReplayCandidate(
        replay.candidate, replay.history, replay.target_r, replay.maximum_hold, replay.baseline_bars,
    )
    assert not _dispatch(StrategyRunner(), broad, quote, now)

    intent, = _dispatch(StrategyRunner(), replay, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_RANGE_EXPANSION", "XL_RANGE_BREAK")
    assert intent.setup_metadata["range_high"] == 10.44
    assert intent.setup_metadata["prior_hod"] == 10.80 > quote.bid
    assert intent.stop_loss_price == intent.invalidation_level == 10.10

    contract_id = replay.candidate.con_id
    key = intent.decision_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {replay.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN",
                          later_entry_fills={key: SimReplayEntryFill(contract_id, 2, quote.ask)})
    exit_bar = Candle(10.53, 10.56, 10.39, 10.42, 1000, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(exit_bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={key: SimReplayExitBar(contract_id, exit_bar)})
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="volatility_expansion", cycles=(entry, fill, exit_cycle), requested_quantity=4,
    )
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_LOCAL_RANGE_RESISTANCE_LOSS"


@pytest.mark.parametrize("fault", ["sloped_boundary", "ordinary_range", "weak_volume", "foreign_quote", "forming"])
def test_local_range_rejects_unqualified_receipts(local_rectangle_expansion, fault):
    replay, _, quote, now = local_rectangle_expansion
    bars = list(replay.history.bars)
    if fault == "sloped_boundary":
        bars[1] = replace(bars[1], high=10.64)
    elif fault == "ordinary_range":
        bars[-1] = replace(bars[-1], high=10.54)
    elif fault == "weak_volume":
        bars[-1] = replace(bars[-1], volume=900)
    elif fault == "foreign_quote":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    else:
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    replay = replace(replay, history=replace(replay.history, bars=tuple(bars)))
    assert not _dispatch(StrategyRunner(), replay, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_local_range_expansion_is_sim_only(local_rectangle_expansion, mode):
    replay, _, quote, now = local_rectangle_expansion
    assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)


@pytest.mark.parametrize("fault", [
    "oversized_quote", "untyped_request", "untyped_contract", "noninteger_format", "request_before_trade",
    "noninteger_dispatched_contract", "history_request_error", "history_partial_count",
])
def test_local_range_drops_malformed_evidence_without_disabling_valid_replay(local_rectangle_expansion, fault):
    replay, _, quote, now = local_rectangle_expansion
    candidate, snapshot = replay, quote
    if fault == "oversized_quote":
        snapshot = replace(quote, last=10**1000)
    elif fault == "untyped_request":
        candidate = replace(replay, history=replace(replay.history, request_spec={"format_date": 2}))
    elif fault == "untyped_contract":
        identity = {"symbol": replay.symbol, "con_id": replay.candidate.con_id}
        candidate = replace(replay, history=replace(
            replay.history, contract_identity=identity, dispatched_contract_identity=identity,
        ))
    elif fault == "noninteger_format":
        request = replace(replay.history.request_spec, format_date=2.0)
        candidate = replace(replay, history=replace(replay.history, request_spec=request))
    elif fault == "request_before_trade":
        snapshot = replace(quote, request_completed_at_utc=quote.market_timestamp_utc - timedelta(microseconds=1))
    elif fault == "noninteger_dispatched_contract":
        dispatched = replace(replay.history.dispatched_contract_identity, con_id=float(replay.candidate.con_id))
        candidate = replace(replay, history=replace(replay.history, dispatched_contract_identity=dispatched))
    elif fault == "history_request_error":
        candidate = replace(replay, history=replace(replay.history, error_code=162))
    elif fault == "history_partial_count":
        candidate = replace(replay, history=replace(replay.history, partial_count=2))

    runner = StrategyRunner()
    assert not _dispatch(runner, candidate, snapshot, now)
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.setup_family_id == "SF_RANGE_EXPANSION"
