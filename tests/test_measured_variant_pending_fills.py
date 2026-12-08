from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from test_channel_range_expansion_replay import measured_channel_expansion
from test_coil_range_expansion_replay import measured_coil_expansion
from test_opening_drive_strategy_modes import measured_opening
from test_sim_market_replay import forbid_broker
from test_support_resistance_replay import measured_channel
from test_volatility_contraction_replay import measured_coil
from test_volatility_expansion_coil_replay import measured_local_coil
from test_volatility_expansion_replay import expansion_evidence


@pytest.mark.parametrize(("fixture_name", "strategy_key", "family", "stop_reason"), [
    ("measured_local_coil", "volatility_expansion", "SF_COMPRESSION_COIL", "REPLAY_BASELINE_LOW_STOP"),
    ("measured_channel_expansion", "support_resistance_channel", "SF_RANGE_EXPANSION", "REPLAY_CHANNEL_SUPPORT_STOP"),
    ("measured_coil_expansion", "volatility_contraction_breakout", "SF_RANGE_EXPANSION", "REPLAY_COIL_LOW_STOP"),
])
@pytest.mark.parametrize("quantity", [2, 4], ids=["partial", "full"])
def test_measured_variant_protects_only_its_later_entry_fill(request, fixture_name, strategy_key,
                                                           family, stop_reason, quantity):
    replay, quote, now = request.getfixturevalue(fixture_name)
    snapshots = {replay.symbol: quote}
    intent, = StrategyRunner().process(
        strategy_key=strategy_key, watchlist=[replay], snapshots=snapshots,
        session_label="RTH", timestamp_utc=now.isoformat(), mode=RunMode.SIM, session_phase="RTH_OPEN",
    )
    contract_id = replay.candidate.con_id
    decision_id = intent.decision_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), snapshots)
    receipt = SimReplayEntryFill(contract_id, quantity, quote.ask)
    foreign = SimMarketCycle(
        now + timedelta(seconds=15), "RTH", "RTH_OPEN",
        later_entry_fills={decision_id: replace(receipt, contract_id=contract_id + 1)},
    )
    other_decision = replace(
        foreign, assessed_at=now + timedelta(seconds=30),
        later_entry_fills={decision_id + "-other": receipt},
    )

    def run(*cycles):
        trade, = ReplayEngine().replay_market_cycles(
            strategy_key=strategy_key, cycles=cycles, requested_quantity=4,
        )
        return trade

    pending = run(entry, foreign, other_decision)
    assert pending.setup_family_id == family
    assert pending.state == PositionState.PENDING_ENTRY
    assert pending.entry_filled == pending.working_protection == pending.remaining == 0

    filled_at = now + timedelta(minutes=1)
    qualified = replace(foreign, assessed_at=filled_at, later_entry_fills={decision_id: receipt})
    duplicate = replace(qualified, assessed_at=filled_at + timedelta(seconds=15))
    held = run(entry, foreign, other_decision, qualified, duplicate)
    assert held.state == (PositionState.PARTIALLY_FILLED if quantity == 2 else PositionState.OPEN)
    assert held.entry_filled == held.initial_protection == held.working_protection == held.remaining == quantity

    stop = intent.stop_loss_price
    bar = Candle(stop + .02, stop + .04, stop - .05, stop - .02, 1300, filled_at + timedelta(minutes=1))
    closed_bar = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={decision_id: SimReplayExitBar(contract_id, bar)},
    )
    closed = run(entry, foreign, other_decision, qualified, duplicate, closed_bar)
    assert closed.state == PositionState.CLOSED and closed.exit_reason == stop_reason
    assert closed.entry_filled == quantity
    assert closed.remaining == closed.working_protection == 0
