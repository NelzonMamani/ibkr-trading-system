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
    VolatilityExpansionBullFlagReplayCandidate,
    VolatilityExpansionTightFlagReplayCandidate,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_volatility_contraction_replay import (
    _dispatch as dispatch_contraction,
    measured_bull_flag,
    measured_coil,
    measured_tight_flag,
)
from test_volatility_expansion_replay import _dispatch


@pytest.fixture
def measured_flag_expansion(measured_bull_flag, monkeypatch):
    bull, _, quote, now = measured_bull_flag
    configure_measured_replay(monkeypatch, "volatility_expansion")
    replay = VolatilityExpansionBullFlagReplayCandidate(
        bull.candidate, bull.history, bull.target_r, bull.maximum_hold, baseline_bars=5,
    )
    return replay, quote, now


@pytest.fixture
def measured_tight_flag_expansion(measured_tight_flag, monkeypatch):
    tight, quote, now = measured_tight_flag
    configure_measured_replay(monkeypatch, "volatility_expansion")
    replay = VolatilityExpansionTightFlagReplayCandidate(
        tight.candidate, tight.history, tight.target_r, tight.maximum_hold, baseline_bars=5,
    )
    return replay, quote, now


@pytest.mark.parametrize(("fixture", "family", "stop"), [
    ("measured_flag_expansion", "SF_BULL_FLAG", 10.47),
    ("measured_tight_flag_expansion", "SF_TIGHT_FLAG", 10.63),
])
def test_p08_flag_expansion_replays_owned_later_fill_and_resistance_exit(request, fixture, family, stop):
    replay, quote, now = request.getfixturevalue(fixture)
    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    contract_id = replay.candidate.con_id
    decision_id = intent.decision_id
    assert intent.synthetic and intent.strategy_name == "VolatilityExpansionStrategy"
    assert (intent.setup_family_id, intent.trigger_id) == (family, "XL_FLAG_BREAK")
    assert intent.setup_metadata["flag_resistance"] == 10.79
    assert intent.setup_metadata["trigger_bar_range"] > intent.setup_metadata["baseline_average_range"]
    assert intent.stop_loss_price == intent.invalidation_level == stop
    assert not _dispatch(runner, replay, quote, now)

    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {replay.symbol: quote})
    fill = SimMarketCycle(
        now + timedelta(minutes=1), "RTH", "RTH_OPEN",
        later_entry_fills={decision_id: SimReplayEntryFill(contract_id, 2, quote.ask)},
    )
    bar = Candle(10.84, 10.86, 10.73, 10.75, 950, now + timedelta(minutes=2))
    end = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={decision_id: SimReplayExitBar(contract_id, bar)},
    )
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key="volatility_expansion", cycles=(entry, fill, end), requested_quantity=4,
    )
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_FLAG_RESISTANCE_LOSS"


def test_p08_adds_range_expansion_to_the_existing_flag_trigger(measured_flag_expansion, measured_bull_flag, monkeypatch):
    replay, quote, now = measured_flag_expansion
    bull, _, _, _ = measured_bull_flag
    breakout = replace(replay.history.bars[-1], open=10.78, low=10.78)
    history = replace(replay.history, bars=(*replay.history.bars[:-1], breakout))
    assert not _dispatch(StrategyRunner(), replace(replay, history=history), quote, now)

    configure_measured_replay(monkeypatch, "volatility_contraction_breakout")
    intent, = dispatch_contraction(StrategyRunner(), replace(bull, history=history), quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_BULL_FLAG", "XL_FLAG_BREAK")


@pytest.mark.parametrize("fault", ["volume", "wrong_contract", "timing", "quote_inside", "window"])
def test_p08_flag_expansion_requires_a_closed_qualified_expansion(measured_flag_expansion, fault):
    replay, quote, now = measured_flag_expansion
    bar = replay.history.bars[-1]
    if fault == "volume":
        bar = replace(bar, volume=300)
    elif fault == "wrong_contract":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    elif fault == "timing":
        quote = replace(quote, market_timestamp_utc=bar.timestamp + timedelta(seconds=59))
    elif fault == "quote_inside":
        quote = replace(quote, last=10.78, bid=10.77, ask=10.79)
    else:
        replay = replace(replay, baseline_bars=4)
    replay = replace(replay, history=replace(replay.history, bars=(*replay.history.bars[:-1], bar)))
    assert not _dispatch(StrategyRunner(), replay, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_p08_flag_expansion_is_sim_only(measured_flag_expansion, mode):
    replay, quote, now = measured_flag_expansion
    assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)



def test_p08_tight_flag_requires_the_width_filter(measured_flag_expansion):
    bull, quote, now = measured_flag_expansion
    assert _dispatch(StrategyRunner(), bull, quote, now)

    wide = VolatilityExpansionTightFlagReplayCandidate(
        bull.candidate, bull.history, bull.target_r, bull.maximum_hold, bull.baseline_bars,
    )
    assert not _dispatch(StrategyRunner(), wide, quote, now)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_p08_tight_flag_is_sim_only(measured_tight_flag_expansion, mode):
    replay, quote, now = measured_tight_flag_expansion
    assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)
