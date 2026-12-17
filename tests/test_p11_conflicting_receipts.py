from dataclasses import replace
import pytest
from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.event_earnings_reaction.strategy import EarningsOpeningBreakReplayCandidate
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


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("conflict", ["opening_range", "target"])
def test_equal_rank_conflicts_skip_only_the_affected_contract(earnings_opening, reverse, conflict):
    replay, quote, now = earnings_opening
    if conflict == "opening_range":
        first, *rest = replay.history.bars
        changed = replace(replay, history=replace(replay.history, bars=(replace(first, low=10.09), *rest)))
    else:
        changed = replace(replay, target_r=replay.target_r + 1)
    variants = [changed, replay] if reverse else [replay, changed]

    identity = replace(replay.history.contract_identity, symbol="PEER", con_id=replay.candidate.con_id + 1)
    peer = replace(
        replay,
        candidate=replace(replay.candidate, symbol=identity.symbol, con_id=identity.con_id),
        history=replace(replay.history, contract_identity=identity, dispatched_contract_identity=identity),
        release=replace(replay.release, symbol=identity.symbol, con_id=identity.con_id),
    )
    runner = StrategyRunner()
    intents = runner.process(
        strategy_key="event_earnings_reaction", watchlist=[*variants, peer],
        snapshots={replay.symbol: quote, peer.symbol: replace(quote, symbol=peer.symbol, con_id=identity.con_id)},
        mode=RunMode.SIM, session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=now.isoformat(),
    )
    assert [intent.symbol for intent in intents] == [peer.symbol]
    intent, = _process(runner, replay, quote, now)
    assert intent.stop_loss_price == 10.10
    assert _process(runner, replay, quote, now) == []


def test_identical_winning_proposals_keep_existing_pattern_order(earnings_opening):
    replay, quote, now = earnings_opening
    named_setup = EarningsOpeningBreakReplayCandidate(
        replay.candidate, replay.history, replay.target_r, replay.maximum_hold, replay.release,
    )
    qualified, = _process(StrategyRunner(), named_setup, quote, now)
    assert qualified.setup_family_id == "SF_OPENING_RANGE_BREAKOUT"
    runner = StrategyRunner()
    intent, = _process(runner, replay, quote, now, watchlist=[named_setup, replay, replay])
    assert intent.pattern_name == "Earnings opening-range break"
    assert _process(runner, replay, quote, now) == []


def test_completed_unambiguous_opening_range_stays_frozen_before_entry(earnings_opening):
    replay, quote, now = earnings_opening
    bars = replay.history.bars
    failed_breakout = replace(
        replay, history=replace(replay.history, bars=(*bars[:-1], replace(bars[-1], close=10.30))),
    )
    revised_opening = replace(replay, history=replace(
        replay.history, bars=(replace(bars[0], low=10.09), *bars[1:]),
    ))
    runner = StrategyRunner()
    assert _process(runner, failed_breakout, quote, now) == []
    assert _process(runner, revised_opening, quote, now) == []
    intent, = _process(runner, replay, quote, now)
    assert intent.stop_loss_price == 10.10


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
