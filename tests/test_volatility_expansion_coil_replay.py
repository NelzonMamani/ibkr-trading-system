from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.foundation_detectors import SetupContext, detect_setup_family
from src.strategies.volatility_expansion.strategy import VolatilityExpansionCoilReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_replay import _dispatch, expansion_evidence


def _narrowing_coil(start):
    return tuple(
        Candle(10.34, high, 10.10, 10.35, 1000, start + timedelta(minutes=index))
        for index, high in enumerate((10.44, 10.4375, 10.435, 10.4325, 10.43, 10.4275))
    )


@pytest.fixture
def measured_local_coil(expansion_evidence):
    first, quote, _ = expansion_evidence
    opened = first.history.bars[0].timestamp
    reference = Candle(10.40, 10.80, 10.18, 10.42, 1200, opened)
    coil = _narrowing_coil(opened + timedelta(minutes=1))
    breakout = Candle(10.23, 10.70, 10.13, 10.52, 1600, opened + timedelta(minutes=7))
    now = breakout.timestamp + timedelta(minutes=1, seconds=2)
    history = replace(first.history, bars=(reference, *coil, breakout), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    quote = replace(quote, last=10.52, bid=10.51, ask=10.53, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return VolatilityExpansionCoilReplayCandidate(first.candidate, history, first.target_r, first.maximum_hold, 6), quote, now


def test_compression_detector_accepts_real_narrowing_inside_the_existing_range_limit(measured_local_coil):
    candidate, _, _ = measured_local_coil
    coil = candidate.history.bars[1:-1]
    assert detect_setup_family("SF_COMPRESSION_COIL", SetupContext(candles=coil)).detected
    assert not detect_setup_family("SF_COMPRESSION_COIL", SetupContext(candles=tuple(reversed(coil)))).detected
    oversized = (replace(coil[0], high=11), *coil[1:])
    assert not detect_setup_family("SF_COMPRESSION_COIL", SetupContext(candles=oversized)).detected


def test_compression_coil_breaks_a_local_level_and_replays_owned_exit(measured_local_coil):
    candidate, quote, now = measured_local_coil
    intent, = _dispatch(StrategyRunner(), candidate, quote, now)
    assert intent.setup_family_id == "SF_COMPRESSION_COIL" and intent.trigger_id == "XL_RANGE_BREAK"
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert intent.setup_metadata["coil_high"] == 10.44
    assert intent.setup_metadata["prior_hod"] == 10.80 > quote.bid

    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (candidate,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.51, 10.56, 10.35, 10.42, 1300, now + timedelta(minutes=1))
    completed = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={intent.decision_id: SimReplayExitBar(candidate.candidate.con_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(strategy_key="volatility_expansion",
                                                 cycles=(entered, completed), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_COIL_RESISTANCE_LOSS"


@pytest.mark.parametrize("fault", ["reversing_compression", "ordinary_range", "weak_volume", "wick_touch",
                                  "stop_breach", "prior_trade", "foreign_quote", "wrong_window"])
def test_local_coil_needs_compression_expansion_and_current_contract(measured_local_coil, fault):
    candidate, quote, now = measured_local_coil
    bars = list(candidate.history.bars)
    if fault == "reversing_compression":
        bars[-2] = replace(bars[-2], high=10.44)
    if fault == "ordinary_range":
        bars[-1] = replace(bars[-1], high=10.55)
    if fault == "weak_volume":
        bars[-1] = replace(bars[-1], volume=1000)
    if fault == "wick_touch":
        bars[-1] = replace(bars[-1], close=10.44)
    if fault == "stop_breach":
        bars[-1] = replace(bars[-1], low=10.09)
    if fault == "prior_trade":
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    if fault == "foreign_quote":
        quote = replace(quote, con_id=candidate.candidate.con_id + 1)
    if fault == "wrong_window":
        candidate = replace(candidate, baseline_bars=5)
    assert not _dispatch(StrategyRunner(), replace(candidate, history=replace(candidate.history, bars=tuple(bars))),
                         quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_local_coil_is_sim_only(measured_local_coil, mode):
    candidate, quote, now = measured_local_coil
    assert not _dispatch(StrategyRunner(), candidate, quote, now, mode=mode)


def test_squeeze_requires_completed_contraction_then_session_high_break(measured_local_coil):
    from src.strategies.volatility_expansion.strategy import VolatilityExpansionSqueezeReplayCandidate

    coil, quote, now = measured_local_coil
    squeeze = VolatilityExpansionSqueezeReplayCandidate(
        coil.candidate, coil.history, coil.target_r, coil.maximum_hold, coil.baseline_bars,
    )
    # A local coil breakout below a prior session high is insufficient for this variant.
    assert not _dispatch(StrategyRunner(), squeeze, quote, now)
    bars = list(squeeze.history.bars)
    bars[0] = replace(bars[0], high=10.43)
    squeeze = replace(squeeze, history=replace(squeeze.history, bars=tuple(bars)))
    intent, = _dispatch(StrategyRunner(), squeeze, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_VOLATILITY_SQUEEZE", "XL_HOD_BREAK")
    assert intent.setup_metadata["prior_hod"] == 10.44
    assert intent.stop_loss_price == 10.10
    for mode in (RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY):
        assert not _dispatch(StrategyRunner(), squeeze, quote, now, mode=mode)
    bars[-2] = replace(bars[-2], high=10.44)
    assert not _dispatch(StrategyRunner(), replace(squeeze, history=replace(squeeze.history, bars=tuple(bars))), quote, now)

    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (squeeze,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.51, 10.56, 10.35, 10.42, 1300, now + timedelta(minutes=1))
    exited = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                            exit_bars={intent.decision_id: SimReplayExitBar(squeeze.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key="volatility_expansion",
                                                 cycles=(entered, exited), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_EXPANSION_FAILURE"
