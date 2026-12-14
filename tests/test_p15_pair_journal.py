from concurrent.futures import ThreadPoolExecutor
import pytest

from src.strategies.pairs_divergence_reversion.pair_journal import PairJournal


@pytest.fixture
def journal(tmp_path):
    j = PairJournal(tmp_path / "pairs.sqlite")
    j.create("P", 11, 12, 4, -2)
    return j


def test_partial_entry_restart_late_fill_and_unwind(journal):
    j = journal
    assert j.record_fill("P", "e1", 11, 3, 10, "ENTRY").phase == "ENTRY_PARTIAL"
    assert j.request_exit("P").unwind == (0, 0)
    j = PairJournal(j.path)
    assert j.confirm_entry_orders_terminal("P", left_terminal=True, right_terminal=False).phase == "CANCEL_PENDING"
    assert j.record_fill("P", "e2", 12, -1, 21, "ENTRY").phase == "CANCEL_PENDING"
    assert j.confirm_entry_orders_terminal("P", left_terminal=True, right_terminal=True).unwind == (-3, 1)
    assert j.record_fill("P", "x1", 11, -2, 11, "EXIT").unwind == (-1, 1)
    assert PairJournal(j.path).reconcile("P", {11: 1, 12: -1}).phase == "EXITING"
    j.record_fill("P", "x2", 12, 1, 20, "EXIT")
    s = j.record_fill("P", "x3", 11, -1, 11, "EXIT")
    assert s.phase == "FLAT" and s.cash_flow == 4


def test_repeated_fill_delivery_concurrent_and_conflict(journal):
    def record(_):
        return journal.record_fill("P", "1", 11, 4, 10, "ENTRY")
    with ThreadPoolExecutor(max_workers=4) as exe:
        assert all(s.left_position == 4 for s in exe.map(record, range(16)))
    assert journal.record_fill("P", "2", 12, -2, 20, "ENTRY").phase == "OPEN"
    assert journal.record_fill("P", "1", 11, 3, 10, "ENTRY").phase == "QUARANTINED"
    assert PairJournal(journal.path).state("P").left_position == 4


def test_fills_after_barrier_retained_and_quarantined(journal):
    journal.request_exit("P")
    assert journal.confirm_entry_orders_terminal("P", left_terminal=True, right_terminal=True).phase == "FLAT"
    s = journal.record_fill("P", "late", 12, -1, 21, "ENTRY")
    assert s.phase == "QUARANTINED" and s.right_position == -1 and s.unwind == (0, 0)


def test_wrong_position_not_adopted(journal):
    assert journal.reconcile("P", {11: 99}).phase == "QUARANTINED"
    assert journal.state("P").left_position == 0
    with pytest.raises(ValueError):
        journal.create("P", 11, 12, 5, -2)


def test_foreign_fill_quarantines_without_touching_ledger(journal):
    s = journal.record_fill("P", "foreign", 13, -2, 20, "ENTRY")
    assert s.quarantine_reason == "FOREIGN_CONTRACT" and s.cash_flow == 0


def test_atomic_reservations_release_only_when_flat_and_unique(tmp_path):
    from src.strategies.pairs_divergence_reversion.portfolio_risk import PairAdmission, PairReservation
    j = PairJournal(tmp_path / "reserved.sqlite")
    item = PairReservation(13, 14, 1, -2, 10, 10, 20)

    def plan(active):
        return PairAdmission("CAPACITY") if active else PairAdmission("APPROVED", item)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda p: j.admit(p, plan).reason, ("A","B")))
    assert sorted(results) == ["APPROVED", "CAPACITY"]
    owner, waiting = ("A","B") if results[0] == "APPROVED" else ("B","A")
    j.request_exit(owner)
    assert PairJournal(j.path).admit(waiting, plan).reason == "CAPACITY"
    j.confirm_entry_orders_terminal(owner, left_terminal=True,right_terminal=True)
    assert PairJournal(j.path).admit(waiting, plan).reason == "CAPACITY"
    assert j.reconcile(owner, {13: 0, 14: 0}).phase == "FLAT"
    assert j.admit(owner, plan).reason == "OPPORTUNITY_ALREADY_RECORDED"
    assert j.admit(waiting, plan).reason == "APPROVED"
    with pytest.raises(ValueError):
        j.create("UNMANAGED", 15, 16, 1, -1)


def test_unreserved_and_quarantined_exposure_blocks_capital(journal):
    def never(active):
        pytest.fail("unresolved inventory reached admission")
    assert journal.admit("X", never).reason == "UNRESERVED_ACTIVE_PAIR"
    journal.reconcile("P", {})
    assert journal.admit("X", never).reason == "QUARANTINED_PORTFOLIO"


def test_deadline_survives_restart_and_waits_for_terminal_evidence(tmp_path):
    from datetime import datetime, timedelta, timezone
    from src.strategies.pairs_divergence_reversion.portfolio_risk import PairAdmission, PairReservation
    j = PairJournal(tmp_path / "deadline.sqlite")
    until = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    def plan(_):
        return PairAdmission("APPROVED", PairReservation(13, 14, 1, -2, 10, 10, 20))
    assert j.admit("T", plan, entry_deadline=until).reason == "APPROVED"
    j.record_fill("T", "short", 14, -1, 5, "ENTRY")
    j = PairJournal(j.path)
    assert j.on_clock("T", until-timedelta(seconds=1)).phase == "ENTRY_PARTIAL"
    assert j.on_clock("T", until).phase == "CANCEL_PENDING"
    assert j.state("T").unwind == (0, 0)
    assert j.confirm_entry_orders_terminal("T",left_terminal=True,right_terminal=True).unwind == (0,1)


def test_overflowing_fill_notional_cannot_corrupt_book(journal):
    before = journal.state("P")
    with pytest.raises(ValueError):
        journal.record_fill("P", "invalid", 11, 4, 1e308, "ENTRY")
    assert journal.state("P") == before
