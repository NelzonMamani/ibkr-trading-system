from dataclasses import replace
from datetime import timedelta

from src.strategies.pairs_divergence_reversion.managed_replay import EntryInputs, admit_replay_batch
from src.strategies.pairs_divergence_reversion.pair_journal import PairJournal
from src.strategies.pairs_divergence_reversion.portfolio_risk import PairBudget
from src.strategies.pairs_divergence_reversion.research import PairedAdjustedCloseCandidate
from src.strategies.pairs_divergence_reversion.setup_replay import PairSetupRequest
from test_p15_walk_forward import fold, paired_daily_closes, measured_opening


def test_measured_setup_to_reservation_and_partial_fill_recovery(fold, tmp_path):
    pair = PairedAdjustedCloseCandidate(*fold.legs)
    req = PairSetupRequest(pair, "LOG_RATIO", "SF_ZSCORE_EXTREME")
    inputs = {(42, 73): EntryInputs(*fold.entry_quotes, replace(fold.locates[0], valid_until=fold.decision_at + timedelta(seconds=3)), 1, .01)}
    db = tmp_path / "pair.db"
    journal = PairJournal(db)
    budget = PairBudget(1000, 1000, 1000, 1000, 1)

    def evaluate(limits):
        decision, = admit_replay_batch((req, req), as_of=fold.decision_at, inputs=inputs,
                                       budget=limits, journal=journal)
        return decision

    assert evaluate(budget).admission.reason == "SHORT_DISABLED"
    sim_budget = replace(budget, allow_short=True)
    decision = evaluate(sim_budget)
    order = decision.opportunity
    assert decision.admission.reservation.left_shares == -4
    assert evaluate(sim_budget).admission.reason == "OPPORTUNITY_ALREADY_RECORDED"
    assert journal.record_fill(order, "left-1", 42, -1, 103, "ENTRY").phase == "ENTRY_PARTIAL"

    recovered = PairJournal(db)
    assert recovered.on_clock(order, fold.decision_at + timedelta(seconds=3)).phase == "CANCEL_PENDING"
    assert recovered.confirm_entry_orders_terminal(order, left_terminal=True, right_terminal=True).unwind == (1, 0)
    assert recovered.record_fill(order, "left-close", 42, 1, 102, "EXIT").phase == "FLAT"
    assert recovered.reconcile(order, {42: 0, 73: 0}).phase == "FLAT"
    assert evaluate(sim_budget).admission.reason == "OPPORTUNITY_ALREADY_RECORDED"
