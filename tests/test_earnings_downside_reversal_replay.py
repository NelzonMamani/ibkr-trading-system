from dataclasses import replace
from datetime import timedelta

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_earnings_reaction.strategy import EarningsDownsideReversalReplayCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_earnings_reaction_replay import STRATEGY_KEY, _process, earnings_opening, measured_opening


def test_reversal_requires_negative_release_gap_and_confirmed_down_then_up_sequence(earnings_opening):
    original, quote, now = earnings_opening
    bars = list(original.history.bars)
    bars[0] = replace(bars[0], close=10.14)
    replay = EarningsDownsideReversalReplayCandidate(
        replace(original.candidate, prev_close=10.50), replace(original.history, bars=tuple(bars)),
        original.target_r, original.maximum_hold, replace(original.release, actual_eps=0.95),
    )
    runner = StrategyRunner()
    for refused in (
        replace(replay, release=original.release),
        replace(replay, candidate=original.candidate),
        replace(replay, history=original.history),
        replace(replay, release=replace(replay.release, consensus_observed_at=replay.release.released_at)),
        replace(replay, history=replace(replay.history, bars=(*bars[:-1], replace(bars[-1], close=10.29)))),
    ):
        assert not _process(runner, refused, quote, now)
    for mode in (RunMode.READ_ONLY, RunMode.PAPER, RunMode.LIVE):
        assert not _process(runner, replay, quote, now, mode=mode)
    intent, = _process(runner, replay, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_EVENT_REVERSAL", "XL_ORB_BREAK")
    assert intent.setup_metadata["opening_gap_pct"] < -2
    assert intent.stop_loss_price == 10.10
    assert not _process(runner, replay, quote, now)
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.40, 10.43, 10.25, 10.28, 1400, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar),
    })
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(entry, exit_cycle), requested_quantity=4)
    assert trade.initial_protection == trade.entry_filled == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_EARNINGS_REVERSAL_FAILED"
