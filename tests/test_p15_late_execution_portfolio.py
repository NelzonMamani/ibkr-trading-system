"""Late receipts remain owned by their original pair after its capacity has been reused."""
from datetime import datetime, timedelta, timezone

from src.strategies.pairs_divergence_reversion.pair_journal import PairJournal
from src.strategies.pairs_divergence_reversion.portfolio_risk import PairAdmission, PairReservation


def test_late_fill_after_flat_reuse_quarantines_original_and_blocks_new_entries(tmp_path):
    path = tmp_path / "pairs.sqlite"
    j = PairJournal(path)
    deadline = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    first = PairReservation(1, 2, 1, -2, 100, 100, 200)
    second = PairReservation(1, 3, 1, -1, 100, 100, 200)

    def plan(item):
        def decide(active):
            if active:
                return PairAdmission("CAPACITY")
            return PairAdmission("APPROVED", item)
        return decide

    assert j.admit("first", plan(first), entry_deadline=deadline).reason == "APPROVED"
    j.record_fill("first", "buy", 1, 1, 100, "ENTRY")
    assert j.on_clock("first", deadline).phase == "CANCEL_PENDING"
    assert j.admit("second", plan(second)).reason == "CAPACITY"
    assert j.confirm_entry_orders_terminal("first", left_terminal=True, right_terminal=True).unwind == (-1, 0)
    assert j.record_fill("first", "sell", 1, -1, 101, "EXIT").phase == "FLAT"
    assert j.admit("second", plan(second)).reason == "CAPACITY"
    assert j.reconcile("first", {1: 0, 2: 0}).phase == "FLAT"
    assert j.admit("second", plan(second), entry_deadline=deadline+timedelta(days=1)).reason == "APPROVED"
    j = PairJournal(path)
    assert j.record_fill("first", "late", 2, -2, 50, "ENTRY").phase == "QUARANTINED"
    assert j.record_fill("first", "late", 2, -2, 50, "ENTRY").right_position == -2
    assert j.state("second").phase == "ENTRY_PENDING"
    assert j.state("second").left_position == j.state("second").right_position == 0
    assert j.admit("third", plan(second)).reason == "QUARANTINED_PORTFOLIO"
