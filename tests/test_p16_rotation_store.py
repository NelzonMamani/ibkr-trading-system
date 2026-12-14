from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest
from src.strategies.cross_sectional_relative_strength_rotation.portfolio import RotationQuote
from src.strategies.cross_sectional_relative_strength_rotation.rotation_store import RotationStore


T = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
Q = RotationQuote(1, T+timedelta(seconds=1), 9, 10, 100, 100)
def run(store, quotes=(Q,)):
    return store.rebalance((1,), quotes, ranked_at=T, as_of=Q.at, target_count=1, exit_rank=1)


def test_failed_batch_rolls_back_and_state_survives_restart(tmp_path):
    path = tmp_path / "rotation.sqlite"
    store = RotationStore(path, initial_cash=100)
    with pytest.raises(ValueError):
        run(store, ())
    result = run(store)
    assert result.book.holdings == ((1,10),)
    recovered = RotationStore(path, initial_cash=100)
    assert recovered.book() == result.book
    with pytest.raises(ValueError):
        run(recovered)
    with pytest.raises(ValueError):
        RotationStore(path, initial_cash=200)


def test_concurrent_rebalance_has_one_owner(tmp_path):
    store = RotationStore(tmp_path/"rotation.db", initial_cash=100)
    def attempt(_):
        try:
            run(store)
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(attempt, range(2))) == 1
    assert store.book().cash == 0


def test_unsettled_sale_survives_restart(tmp_path):
    path = tmp_path / "rotation.sqlite"
    store = RotationStore(path, initial_cash=100)
    run(store)
    ranked_at = T + timedelta(minutes=5)
    tick = ranked_at + timedelta(seconds=1)
    sale = RotationQuote(1, tick, 9, 10, 100, 100)
    result = store.rebalance((), (sale,), ranked_at=ranked_at, as_of=tick, target_count=1, exit_rank=1)
    assert result.book.unsettled
    assert RotationStore(path, initial_cash=100).book() == result.book


def test_restart_refuses_rank_before_previous_execution(tmp_path):
    path = tmp_path / "rotation.sqlite"
    first = run(RotationStore(path, initial_cash=100))
    recovered = RotationStore(path, initial_cash=100)
    with pytest.raises(ValueError):
        recovered.rebalance((), (Q,), ranked_at=T+timedelta(microseconds=1),
                            as_of=Q.at, target_count=1, exit_rank=1)
    assert recovered.book() == first.book


def test_legacy_book_remains_readable_but_cannot_guess_prior_execution_time(tmp_path):
    import sqlite3
    path = tmp_path / "rotation.sqlite"
    first = run(RotationStore(path, initial_cash=100))
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE p16_execution_clock")
    legacy = RotationStore(path, initial_cash=100)
    assert legacy.book().holdings == first.book.holdings
    with pytest.raises(ValueError):
        legacy.rebalance((), (Q,), ranked_at=T+timedelta(microseconds=1),
                         as_of=Q.at, target_count=1, exit_rank=1)
