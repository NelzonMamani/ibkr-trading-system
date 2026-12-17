from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, Inexact, ROUND_UP, localcontext

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.regime_adaptive_meta_allocator.strategy import (
    SimSettlementCohort, SimSleeveSettlementObservation, measure_sim_sleeve_settlements,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import _opening_order, _run, forbid_broker


STRATEGY_KEY = "regime_adaptive_meta_allocator"


@pytest.fixture
def owned_settlement(measured_opening, monkeypatch):
    replay, quote, now = measured_opening
    decision_id, entry = _opening_order(measured_opening, fill=2)
    bar = Candle(10.40, 10.45, 10.25, 10.28, 1200, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(
        bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
        exit_bars={decision_id: SimReplayExitBar(replay.candidate.con_id, bar)},
    )
    trade, = _run([entry, exit_cycle])
    configure_measured_replay(monkeypatch, STRATEGY_KEY)
    return trade, exit_cycle.assessed_at


def _process(cohort, now, mode=RunMode.SIM):
    return StrategyRunner().process(
        strategy_key=STRATEGY_KEY, watchlist=[cohort], snapshots={},
        session_label="RTH", session_phase="RTH_OPEN", mode=mode, timestamp_utc=now.isoformat(),
    )


def test_p20_reports_owned_gross_settlements_without_allocating(owned_settlement, capsys):
    trade, now = owned_settlement
    cohort = SimSettlementCohort((trade,))
    assert measure_sim_sleeve_settlements(cohort, assessed_at=now) == (
        SimSleeveSettlementObservation("OpeningDriveStrategy", 1, Decimal("-0.26")),
    )
    assert _process(cohort, now) == []
    output = capsys.readouterr().out
    assert "[META_ALLOCATOR][SIM_OBSERVATION] owner=OpeningDriveStrategy settled_trades=1 gross_realised_pnl=-0.26" in output
    assert "[META_ALLOCATOR][BLOCK] reason=VALIDATED_STRATEGY_ALLOCATIONS_UNAVAILABLE" in output


def test_p20_keeps_gross_research_observations_separate_by_strategy_owner(owned_settlement):
    trade, now = owned_settlement
    other_owner = replace(trade, decision_id="other-sim-decision", strategy_owner="TrendFollowingClassicStrategy")
    same_owner = replace(trade, decision_id="next-sim-decision")
    cohort = SimSettlementCohort((same_owner, other_owner, trade))
    assert measure_sim_sleeve_settlements(cohort, assessed_at=now) == (
        SimSleeveSettlementObservation("OpeningDriveStrategy", 2, Decimal("-0.52")),
        SimSleeveSettlementObservation("TrendFollowingClassicStrategy", 1, Decimal("-0.26")),
    )


def test_p20_runner_keeps_valid_receipt_under_caller_rounding(owned_settlement, capsys):
    trade, now = owned_settlement
    cohort = SimSettlementCohort((trade,))
    with localcontext() as context:
        context.rounding = ROUND_UP
        assert _process(cohort, now) == []
    assert "settled_trades=1 gross_realised_pnl=-0.26" in capsys.readouterr().out


def test_p20_aggregates_all_cents_under_low_caller_precision(owned_settlement):
    trade, now = owned_settlement
    cohort = SimSettlementCohort(tuple(replace(trade, decision_id=f"sim-{index}") for index in range(13)))
    with localcontext() as context:
        context.prec = 2
        result = measure_sim_sleeve_settlements(cohort, assessed_at=now)
    assert result == (SimSleeveSettlementObservation("OpeningDriveStrategy", 13, Decimal("-3.38")),)


def test_p20_keeps_half_even_cent_validation_under_caller_traps(owned_settlement):
    trade, now = owned_settlement
    tie = replace(
        trade, entry_filled=1, initial_protection=1, entry_fill_price=Decimal("10"),
        exit_fill_price=Decimal("10.125"), gross_realised_pnl=Decimal("0.12"),
    )
    with localcontext() as context:
        context.rounding = ROUND_UP
        context.traps[Inexact] = True
        result = measure_sim_sleeve_settlements(SimSettlementCohort((tie,)), assessed_at=now)
        wrong = replace(tie, gross_realised_pnl=Decimal("0.13"))
        assert measure_sim_sleeve_settlements(SimSettlementCohort((wrong,)), assessed_at=now) == ()
    assert result == (SimSleeveSettlementObservation("OpeningDriveStrategy", 1, Decimal("0.12")),)


@pytest.mark.parametrize("fault", ["duplicate", "open", "future", "unmatched_gross", "missing_gross", "no_exit"])
def test_p20_refuses_incomplete_or_contradictory_settlement_cohorts(owned_settlement, capsys, fault):
    trade, now = owned_settlement
    other = replace(trade, decision_id="next-sim-decision")
    if fault == "duplicate":
        other = trade
    elif fault == "open":
        other = replace(other, state=PositionState.OPEN, remaining=2)
    elif fault == "future":
        other = replace(other, exit_filled_at=now + timedelta(seconds=1))
    elif fault == "unmatched_gross":
        other = replace(other, gross_realised_pnl=Decimal("100"))
    elif fault == "missing_gross":
        other = replace(other, gross_realised_pnl=None)
    else:
        other = replace(other, exit_filled_at=None)
    cohort = SimSettlementCohort((trade, other))
    assert measure_sim_sleeve_settlements(cohort, assessed_at=now) == ()
    assert _process(cohort, now) == []
    assert "[META_ALLOCATOR][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.mark.parametrize("protection", [0, 1, 3, 2.0])
def test_p20_requires_initial_protection_matching_the_entry_fill(owned_settlement, capsys, protection):
    trade, now = owned_settlement
    invalid = replace(trade, decision_id="invalid-stop-receipt", initial_protection=protection)
    cohort = SimSettlementCohort((trade, invalid))

    assert _process(cohort, now) == []
    assert "[META_ALLOCATOR][SIM_OBSERVATION]" not in capsys.readouterr().out


def test_p20_refuses_a_settlement_from_outside_the_owned_replay_session(owned_settlement, capsys):
    trade, now = owned_settlement
    next_session = now + timedelta(days=3)
    delayed_exit = replace(trade, exit_filled_at=next_session)
    cohort = SimSettlementCohort((delayed_exit,))
    assert measure_sim_sleeve_settlements(cohort, assessed_at=next_session) == ()
    assert _process(cohort, next_session) == []
    assert "[META_ALLOCATOR][SIM_OBSERVATION]" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p20_settlement_research_is_only_available_to_sim(owned_settlement, capsys, mode):
    trade, now = owned_settlement
    assert _process(SimSettlementCohort((trade,)), now, mode) == []
    assert "[META_ALLOCATOR][SIM_OBSERVATION]" not in capsys.readouterr().out
