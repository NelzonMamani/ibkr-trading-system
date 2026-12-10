from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from src.config.runtime_config import RunMode
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.pairs_divergence_reversion.research import (
    PairedAdjustedCloseCandidate,
    PairResearchLeg,
    measure_pair_spread_reentry,
)
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "pairs_divergence_reversion"


@pytest.fixture
def paired_daily_closes(measured_opening, monkeypatch):
    opening, _, assessed = measured_opening
    configure_measured_replay(
        monkeypatch, STRATEGY_KEY,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-05", "2026-11-16")),
        MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set(),
    )
    dates = tuple(datetime(2026, 11, day, 21, tzinfo=timezone.utc) for day in (6, 9, 10, 11, 12))

    def leg(symbol, con_id, prices):
        row = replace(opening.candidate, symbol=symbol, con_id=con_id)
        contract = replace(opening.history.contract_identity, symbol=symbol, con_id=con_id)
        spec = replace(opening.history.request_spec, bar_size_setting="1 day", what_to_show="ADJUSTED_LAST",
                       format_date=1, timestamp_semantics="SIM_SESSION_CLOSE")
        series = tuple(Candle(price, price, price, price, 100000, market_close)
                       for price, market_close in zip(prices, dates))

        def capture(bars, request_id):
            dispatched = bars[-1].timestamp + timedelta(minutes=1)
            return replace(
                opening.history, bars=bars, request_id=request_id, request_spec=spec,
                contract_identity=contract, dispatched_contract_identity=contract,
                request_dispatched_at_utc=dispatched.isoformat(),
                completed_at_utc=(dispatched + timedelta(seconds=2)).isoformat(),
            )

        return PairResearchLeg(row, capture(series[:3], con_id * 10), capture(series[3:], con_id * 10 + 1))

    left = leg("ALFA", 42, (20.1, 21.8, 24.1, 25.55, 27.9))
    right = leg("BETA", 73, (10, 11, 12, 13, 14))
    return PairedAdjustedCloseCandidate(left, right), assessed


def _process(candidate, assessed, mode, *extra):
    return StrategyRunner().process(
        strategy_key=STRATEGY_KEY, watchlist=[candidate, *extra], snapshots={}, mode=mode,
        session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=assessed.isoformat(),
    )


def test_p15_measures_formed_hedge_and_out_of_sample_reentry_without_order_intent(paired_daily_closes, capsys):
    candidate, assessed = paired_daily_closes
    observed = measure_pair_spread_reentry(candidate, assessed_at=assessed)
    assert observed is not None
    assert (observed.left_con_id, observed.right_con_id) == (42, 73)
    assert observed.formation_end == candidate.left.formation[-1].timestamp
    assert observed.formation_observed_at < observed.excursion_end < observed.reentry_end < observed.observed_at < assessed
    assert observed.hedge_ratio == pytest.approx(2)
    assert observed.excursion_zscore == pytest.approx(-3.181980515)
    assert observed.reentry_zscore == pytest.approx(-0.707106781)
    assert _process(candidate, assessed, RunMode.SIM) == []
    output = capsys.readouterr().out
    assert "[PAIRS][SIM_OBSERVATION] left_con_id=42 right_con_id=73 setup=SF_SPREAD_REVERSION" in output
    assert "reason=COORDINATED_PAIR_LIFECYCLE_UNAVAILABLE" in output


@pytest.mark.parametrize("fault", [
    "foreign_dispatch", "late_fit", "future_outcome", "stale_outcomes", "misaligned_closes", "unadjusted",
    "reused_request_id", "conflicting_listing",
    "bad_quality", "same_contract", "same_symbol", "flat_hedge", "no_excursion", "no_reentry", "already_converged",
])
def test_p15_rejects_unqualified_pair_research_without_falling_back(paired_daily_closes, capsys, fault):
    candidate, assessed = paired_daily_closes
    right = candidate.right
    left = candidate.left
    if fault == "foreign_dispatch":
        right = replace(right, outcomes=replace(
            right.outcomes, dispatched_contract_identity=left.outcomes.contract_identity,
        ))
    elif fault == "late_fit":
        right = replace(right, formation=replace(
            right.formation, completed_at_utc=right.outcomes[0].timestamp.isoformat(),
        ))
    elif fault == "future_outcome":
        right = replace(right, outcomes=replace(
            right.outcomes, completed_at_utc=(assessed + timedelta(seconds=1)).isoformat(),
        ))
    elif fault == "stale_outcomes":
        assessed += timedelta(days=3)
    elif fault == "misaligned_closes":
        malformed = replace(right.outcomes[0], timestamp=right.outcomes[0].timestamp - timedelta(hours=1))
        right = replace(right, outcomes=replace(right.outcomes, bars=(malformed, right.outcomes[1])))
    elif fault == "unadjusted":
        request = replace(right.outcomes.request_spec, what_to_show="TRADES")
        right = replace(right, outcomes=replace(right.outcomes, request_spec=request))
    elif fault == "reused_request_id":
        right = replace(right, outcomes=replace(right.outcomes, request_id=right.formation.request_id))
    elif fault == "conflicting_listing":
        formation_listing = replace(right.formation.contract_identity, primary_exchange="NYSE")
        outcome_listing = replace(right.outcomes.contract_identity, primary_exchange="NASDAQ")
        right = replace(
            right,
            formation=replace(right.formation, contract_identity=formation_listing,
                              dispatched_contract_identity=formation_listing),
            outcomes=replace(right.outcomes, contract_identity=outcome_listing,
                             dispatched_contract_identity=outcome_listing),
        )
    elif fault == "bad_quality":
        right = replace(right, candidate=replace(right.candidate, data_integrity_flags=["CONTRACT_CONFLICT"]))
    elif fault == "same_contract":
        right = replace(right, candidate=replace(right.candidate, con_id=left.candidate.con_id))
    elif fault == "same_symbol":
        right = replace(right, candidate=replace(right.candidate, symbol=" alfa "))
    elif fault == "flat_hedge":
        bars = tuple(replace(bar, open=10, high=10, low=10, close=10) for bar in right.formation)
        right = replace(right, formation=replace(right.formation, bars=bars))
    else:
        index, new_price = {"no_excursion": (0, 25.9), "no_reentry": (1, 27.6), "already_converged": (1, 28.1)}[fault]
        bars = list(left.outcomes.bars)
        bars[index] = replace(bars[index], open=new_price, high=new_price, low=new_price, close=new_price)
        left = replace(left, outcomes=replace(left.outcomes, bars=tuple(bars)))
    malformed = PairedAdjustedCloseCandidate(left, right)

    proxy = {"symbol": "ALFA", "pair_symbol": "BETA", "zscore": -3, "spread_reversion_signal": True}
    assert _process(malformed, assessed, RunMode.SIM, proxy) == []
    assert "[PAIRS][" not in capsys.readouterr().out
    assert measure_pair_spread_reentry(malformed, assessed_at=assessed) is None


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_p15_pair_observation_stays_sim_only(paired_daily_closes, capsys, mode):
    candidate, assessed = paired_daily_closes
    assert _process(candidate, assessed, mode) == []
    assert "[PAIRS][SIM_OBSERVATION]" not in capsys.readouterr().out
