from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.opening_drive.strategy import OpeningDriveExpansionReplayCandidate
from test_opening_drive_strategy_modes import _run_replay, measured_opening
from test_sim_market_replay import forbid_broker


@pytest.fixture
def measured_opening_expansion(measured_opening):
    ordinary, quote, now = measured_opening
    breakout = replace(ordinary.history.bars[-1], high=10.54, low=10.23, close=10.48)
    history = replace(ordinary.history, bars=(*ordinary.history.bars[:-1], breakout))
    return OpeningDriveExpansionReplayCandidate(
        ordinary.candidate, history, ordinary.target_r, ordinary.maximum_hold,
    ), quote, now


def test_opening_drive_expansion_requires_more_than_an_ordinary_range_break(
        measured_opening, measured_opening_expansion):
    ordinary, _, _ = measured_opening
    drive, quote, now = measured_opening_expansion
    ordinary_intent, = _run_replay(StrategyRunner(), ordinary, quote, now)
    assert ordinary_intent.setup_family_id == "OPENING_RANGE_BREAKOUT"
    assert not _run_replay(StrategyRunner(), replace(drive, history=ordinary.history), quote, now)

    intent, = _run_replay(StrategyRunner(), drive, quote, now)
    assert intent.setup_family_id == "SF_OPENING_DRIVE" and intent.trigger_id == "XL_ORB_BREAK"
    assert intent.setup_metadata["opening_baseline_range"] == pytest.approx(.20)
    assert intent.stop_loss_price == intent.invalidation_level == 10.10

    key, contract = intent.decision_id, drive.candidate.con_id
    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (drive,), {drive.symbol: quote}, {key: 2})
    bar = Candle(10.40, 10.43, 10.21, 10.27, 1200, now + timedelta(minutes=1))
    stopped = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={key: SimReplayExitBar(contract, bar)},
    )
    open_trade, = ReplayEngine().replay_market_cycles(
        strategy_key="opening_drive", cycles=(entered,), requested_quantity=4,
    )
    assert open_trade.working_protection == open_trade.entry_filled == 2
    closed, = ReplayEngine().replay_market_cycles(
        strategy_key="opening_drive", cycles=(entered, stopped), requested_quantity=4,
    )
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.exit_reason == "REPLAY_RANGE_FAILURE"


@pytest.mark.parametrize("fault", ["early_decline", "bearish_break", "foreign_quote", "forming_bar", "range_low_lost"])
def test_opening_drive_expansion_refuses_incomplete_impulse_and_replay_evidence(measured_opening_expansion, fault):
    drive, quote, now = measured_opening_expansion
    bars = list(drive.history.bars)
    if fault == "early_decline":
        bars[1] = replace(bars[1], close=10.22)
    elif fault == "bearish_break":
        bars[-1] = replace(bars[-1], open=10.50)
    elif fault == "foreign_quote":
        quote = replace(quote, con_id=drive.candidate.con_id + 1)
    elif fault == "forming_bar":
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    else:
        bars[-1] = replace(bars[-1], low=10.10)
    drive = replace(drive, history=replace(drive.history, bars=tuple(bars)))
    assert not _run_replay(StrategyRunner(), drive, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_opening_drive_expansion_is_sim_only(measured_opening_expansion, mode):
    drive, quote, now = measured_opening_expansion
    assert not _run_replay(StrategyRunner(), drive, quote, now, mode=mode)


@pytest.mark.parametrize("fault", ["absent", "symbol_only", "duck_quote"])
def test_opening_drive_refuses_malformed_candidate_then_evaluates_valid_row(measured_opening_expansion, fault):
    drive, quote, now = measured_opening_expansion
    malformed = {
        "absent": None,
        "symbol_only": SimpleNamespace(symbol=drive.symbol),
        "duck_quote": SimpleNamespace(**vars(drive.candidate)),
    }[fault]
    intents = StrategyRunner().process(
        strategy_key="opening_drive", watchlist=[replace(drive, candidate=malformed, target_r=drive.target_r + 1), drive],
        snapshots={drive.symbol: quote}, session_label="RTH", timestamp_utc=now.isoformat(),
        mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    intent, = intents
    assert intent.symbol == drive.symbol and intent.setup_family_id == "SF_OPENING_DRIVE"
    assert intent.take_profit_price == pytest.approx(quote.ask + drive.target_r * (quote.ask - intent.stop_loss_price))
