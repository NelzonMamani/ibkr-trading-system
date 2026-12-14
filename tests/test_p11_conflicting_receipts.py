from dataclasses import replace
import pytest
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from test_p11_price_runtime import p11_case
from test_earnings_reaction_replay import earnings_opening, measured_opening, _process


@pytest.mark.parametrize("reverse", [True, False])
def test_conflicting_release_blocks_all_setups(earnings_opening, reverse):
    row, quote, now = p11_case(earnings_opening)
    conflicting = replace(row, release=replace(row.release, actual_eps=row.release.actual_eps + 1))
    records = [row, conflicting]
    if reverse:
        records.reverse()
    runner = StrategyRunner()
    assert _process(runner, row, quote, now, watchlist=records) == []
    assert len(_process(runner, row, quote, now)) == 1


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE])
def test_new_reactions_are_sim_only(earnings_opening, mode):
    row, quote, now = p11_case(earnings_opening)
    assert _process(StrategyRunner(), row, quote, now, mode=mode) == []


def test_late_overnight_receipt_cannot_shift_the_session_open(earnings_opening):
    row, quote, now = p11_case(earnings_opening)
    late = row.history.bars[1].timestamp
    row = replace(row, release=replace(row.release, observed_at=late),
                  facts=replace(row.facts, observed_at=late))
    assert _process(StrategyRunner(), row, quote, now) == []
