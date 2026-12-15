from __future__ import annotations

import asyncio
import os
import sys
import sqlite3
import time
import pytest


@pytest.fixture(scope="session")
def runtime_schema_template(tmp_path_factory):
    """Closed, data-free schema; never a shared mutable runtime database."""
    from src.storage.sqlite_store import SQLiteStore
    path = tmp_path_factory.mktemp("runtime-schema") / "pristine.sqlite3"
    store = SQLiteStore(str(path))
    try:
        store.initialize_schema()
    finally:
        store.close()
    return path


@pytest.fixture
def isolated_runtime_schema(runtime_schema_template, tmp_path, monkeypatch,
                            _isolate_float_workers):
    # Opt-in via the existing Core harness reset fixture. Copy only an empty
    # initialized schema; real StorageEngine/LearningStorage still initialize,
    # write, commit and reconcile their own independently writable database.
    import shutil
    path = tmp_path / "runtime.sqlite3"
    shutil.copyfile(runtime_schema_template, path)
    monkeypatch.setenv("PERSISTENCE_SQLITE_PATH", str(path))
    return path


@pytest.fixture(autouse=True)
def _force_test_execution_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXECUTION_ENV", "TEST")


@pytest.fixture(autouse=True)
def _isolate_historical_pacing_ledger(tmp_path_factory, monkeypatch, request):
    """Isolate production pacing; legacy tests leave policy to dedicated suites."""
    module_name = "src.adapters.brokers.ibkr.ibkr_client"
    # Keep test pacing state outside the test's own ``tmp_path``. Several
    # release/capture tests deliberately assert that directory's full contents;
    # the separate path also keeps any child process away from operator state.
    path = (tmp_path_factory.mktemp("historical-pacing-state")
            / "historical-pacing.sqlite3")
    monkeypatch.setenv("IBKR_HISTORICAL_PACING_STATE_PATH", str(path))
    # Production deliberately rejects an explicit pacing path whose existing
    # parent is not owner-only.  Pytest creates ``tmp_path`` with the process
    # umask (commonly 0755 on Linux), so make this test-owned directory satisfy
    # the same contract before seeding the isolated ledger.
    if os.name == "posix":
        path.parent.chmod(0o700)
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE pacing_meta (id INTEGER PRIMARY KEY, "
                           "schema_version INTEGER NOT NULL, saved_at REAL NOT NULL, "
                           "quarantine_until REAL)")
        connection.execute("CREATE TABLE pacing_reservations (at REAL NOT NULL, "
                           "identical_hash TEXT NOT NULL, burst_hash TEXT NOT NULL, "
                           "weight INTEGER NOT NULL)")
        connection.execute("CREATE TABLE historical_active (token TEXT PRIMARY KEY, "
                           "created_at REAL NOT NULL, expires_at REAL NOT NULL)")
        connection.execute("INSERT INTO pacing_meta VALUES(1,1,?,NULL)", (time.time(),))
    if os.name == "posix":
        path.chmod(0o600)

    def clear_if_loaded():
        module = sys.modules.get(module_name)
        if module is not None:
            with module._HISTORICAL_PACING_LOCK:
                module._HISTORICAL_PACING_RESERVATIONS.clear()
                module._HISTORICAL_ACTIVE_OWNERS.clear()

    clear_if_loaded()

    # Historical ownership/lifecycle tests predate the pacing policy and often
    # issue the same synthetic request repeatedly without advancing 15 seconds.
    # Keep those tests scoped to their stated authority while the two dedicated
    # modules below exercise every durable and in-process pacing boundary.
    if request.node.get_closest_marker("real_historical_pacing") is None:
        from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
        from src.ibkr.historical_pacing import HistoricalPacingOwner

        monkeypatch.setattr(
            IbkrClient, "_reserve_historical_pacing",
            lambda _self, _contract, **_kwargs: None,
        )
        monkeypatch.setattr(
            HistoricalPacingOwner, "acquire_active",
            lambda _self, _token, **_kwargs: None,
        )
        monkeypatch.setattr(
            HistoricalPacingOwner, "release_active",
            lambda _self, *_tokens: True,
        )
    yield
    clear_if_loaded()


@pytest.fixture(scope="session", autouse=True)
def _session_event_loop_bootstrap():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        yield
    finally:
        try:
            loop.close()
        finally:
            asyncio.set_event_loop(None)


@pytest.fixture(autouse=True)
def _isolate_process_mutation_evidence(monkeypatch):
    # Each test models an independent runtime; production counters have no reset API.
    import weakref
    from src.ibkr import mutation_audit
    monkeypatch.setattr(mutation_audit, "_counts", {"place": 0, "modify": 0, "cancel": 0})
    monkeypatch.setattr(mutation_audit, "_seen", weakref.WeakKeyDictionary())


@pytest.fixture(autouse=True)
def _isolate_allocator_persistence(monkeypatch, tmp_path):
    # A new client is not a fresh allocator when it reads the operator's saved
    # order high-water mark. Tests may explicitly override this private path to
    # exercise restart/rebase behavior, but never read/write the operator file.
    monkeypatch.setenv('IBKR_ORDER_ID_STATE_PATH', str(tmp_path / 'order-state.json'))


@pytest.fixture(autouse=True)
def _isolate_float_workers(monkeypatch, tmp_path):
    from src.market_data import float_discovery_worker as workers
    monkeypatch.setenv('SCANNER_FLOAT_CACHE_FILE', str(tmp_path / 'float.json'))
    monkeypatch.setenv('PERSISTENCE_SQLITE_PATH', str(tmp_path / 'fundamentals.sqlite3'))
    monkeypatch.setattr(workers, '_WORKERS', {})
    created = []
    original = workers.FloatDiscoveryWorker.__init__

    def tracked(self, *args, **kwargs):
        original(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(workers.FloatDiscoveryWorker, '__init__', tracked)
    yield
    # Track objects, not just the registry: individual tests can replace it.
    # This finalizer runs before monkeypatch restores provider fixtures.
    escaped = [worker for worker in created if not worker.shutdown(timeout=3)]
    assert not escaped, 'Float discovery worker survived test teardown'
