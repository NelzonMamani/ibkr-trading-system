from copy import deepcopy

import pytest

from src.config.config_resolver import set_config_overrides
from src.core.engines.trade_lifecycle_engine import TradeLifecycleEngine
from src.storage.sqlite_store import SQLiteStore
from src.storage.storage_engine import StorageEngine
from test_trade_lifecycle_engine import _apply_native, _native_event


_ROOT = "owned-entry"
_STOP = f"{_ROOT}:stop:72"
_INACTIVE_FEEDBACK = {
    "explicit-none": None,
    "empty-list": [],
    "empty-dict": {},
    "false": False,
    "zero": 0,
    "empty-string": "",
    "unrelated-journal-error": {"malformed": True},
}


@pytest.fixture
def committed_round_trip(isolated_runtime_schema, request):
    mode, case = request.param
    set_config_overrides(dict(RUN_MODE=mode, RUN_MODE_EFFECTIVE=mode, PERSISTENCE_ENABLED=True,
        PERSISTENCE_SQLITE_PATH=str(isolated_runtime_schema), PERSISTENCE_BACKEND="sqlite",
        PERSIST_FLUSH_EACH_CYCLE=True))
    storage = StorageEngine()
    try:
        lifecycle = TradeLifecycleEngine(storage)
        preserve_prefix = case in {"losing-prefix", "aliased-losing-prefix"}
        quantity = 2 if preserve_prefix else 1
        entry, owner = _native_event("owned-fill", "ENTRY_FILL", quantity, 10.5, root=_ROOT)
        _apply_native(lifecycle, entry, owner, 0)
        exit_fill, child_owner = _native_event("stop-fill", "STOP_EXIT", 1, 10., root=_ROOT,
            native_id=99 if case == "foreign-stop" else 72, timestamp="2026-10-20T13:36:00+00:00")
        if case != "no-perm":
            exit_fill.metadata["broker_perm_id"] = 9033 if case == "wrong-perm" else 9032
        _apply_native(lifecycle, exit_fill, child_owner, quantity)
        if preserve_prefix:
            phantom, foreign_owner = _native_event("foreign-close", "STOP_EXIT", 1, 9.9, root=_ROOT,
                native_id=71 if case == "aliased-losing-prefix" else 99,
                timestamp="2026-10-20T13:37:00+00:00")
            _apply_native(lifecycle, phantom, foreign_owner, 1)

        def frame(event, identity):
            return dict(identity=identity, event_type=event.event_type, state="COMPLETE",
                        accounting_complete=True, applied_execution_ids=[event.execution_id])

        def order(client_id, side, order_type, native_id, frames, quantity, *, owner=owner):
            return dict(mode=mode, account=owner["account"], symbol=owner["symbol"], side=side,
                        request=dict(client_order_id=client_id, direction=side, order_type=order_type,
                                     strategy_name=owner["strategy"], symbol=owner["symbol"]),
                        broker_order_id=str(native_id), filled=quantity, canonical_feedback=frames)

        parent = order(_ROOT, "LONG", "LMT", 71, [frame(entry, owner)], quantity)
        parent.update(security_id=123, native_client_id=71, native_connection_epoch=3)
        child = order(_STOP, "SELL", "STP", 72, [frame(exit_fill, child_owner)], 1)
        child.update(protection_parent_order_id=_ROOT, protection_trade_id=_ROOT)
        if case != "no-perm":
            child["broker_perm_id"] = 9032
        if case == "foreign-stop":
            # A financial event says a different native SELL reduced the
            # position. The actual protective stop's journal never witnessed it.
            child.update(filled=0, canonical_feedback=[])
        elif case == "wrong-containing-order":
            child["broker_order_id"] = "99"
        elif case == "wrong-containing-root":
            child["protection_parent_order_id"] = "unrelated-root"
        elif case == "wrong-role":
            child["request"]["order_type"] = "LMT"
        elif case == "wrong-account":
            child["account"] = "FOREIGN_TEST_ACCOUNT"
        elif case == "duplicate-frame":
            child["canonical_feedback"].extend([deepcopy(child["canonical_feedback"][0]) for _ in range(2)])
        elif case == "incomplete-frame":
            child["canonical_feedback"][0]["state"] = "UNCERTAIN"
        orders = {_ROOT: parent, _STOP: child}
        if case == "aliased-losing-prefix":
            alias_id = f"{_ROOT}:stop:71"
            alias = order(alias_id, "SELL", "STP", 71, [frame(phantom, foreign_owner)], 1)
            alias.update(protection_parent_order_id=_ROOT, protection_trade_id=_ROOT)
            orders[alias_id] = alias
        if case == "missing-feedback":
            orders["00-unrelated"] = dict(filled=0)
        elif case in _INACTIVE_FEEDBACK:
            orders["00-unrelated"] = dict(filled=0, canonical_feedback=_INACTIVE_FEEDBACK[case])
        elif case in {"reused-id-new-account", "reused-id-new-session"}:
            other_root, other_stop = "second-entry", "second-entry:stop:72"
            other_buy, other_owner = _native_event("second-fill", "ENTRY_FILL", 1, 10.5, root=other_root)
            other_exit, other_child_owner = _native_event("second-stop", "STOP_EXIT", 1, 10., root=other_root,
                native_id=72, timestamp="2026-10-20T13:36:00+00:00")
            scope = dict(account="SECOND_TEST_ACCOUNT") if case == "reused-id-new-account" else dict(connection_epoch=4)
            other_owner.update(scope)
            other_child_owner.update(scope)
            _apply_native(lifecycle, other_buy, other_owner, 0)
            _apply_native(lifecycle, other_exit, other_child_owner, 1)
            orders[other_root] = order(other_root, "LONG", "LMT", 71, [frame(other_buy, other_owner)], 1,
                                      owner=other_owner)
            orders[other_root].update(security_id=123, native_client_id=71,
                                      native_connection_epoch=other_owner["connection_epoch"])
            orders[other_stop] = order(other_stop, "SELL", "STP", 72, [frame(other_exit, other_child_owner)], 1,
                                      owner=other_child_owner)
            orders[other_stop].update(protection_parent_order_id=other_root, protection_trade_id=other_root)
        storage.store_execution_order_state(f"execution.native_orders.v1:{mode}",
            dict(version=1, mode=mode, orders=orders), expected=None)
    finally:
        storage.shutdown()
        set_config_overrides(None)

    cold_store = SQLiteStore(str(isolated_runtime_schema))
    try:
        cold_store.connection.execute("PRAGMA query_only = ON")
        yield cold_store, mode
    finally:
        cold_store.close()


@pytest.mark.parametrize("committed_round_trip", [("LIVE", "exact"), ("LIVE", "no-perm"),
    ("LIVE", "explicit-none"), ("LIVE", "empty-list"), ("LIVE", "missing-feedback"),
    ("PAPER", "exact"), ("PAPER", "wrong-containing-order")], indirect=True)
def test_cold_reader_preserves_witnessed_live_and_existing_paper_financial_basis(committed_round_trip):
    store, mode = committed_round_trip
    before = store.fetch_committed_lifecycle_accounting(run_mode=mode)
    reader = TradeLifecycleEngine(store)
    report = reader.committed_accounting_snapshot(run_mode=mode)
    assert report["available"] and report["verified_historical_roots"] == [_ROOT]
    assert [event["event_type"] for event in report["events"]] == ["ENTRY_FILL", "STOP_EXIT"]
    assert report["trades"][0]["gross_realized_pnl"] == -.5
    assert not reader._trades and not reader._native_committed_event_ids
    assert store.fetch_committed_lifecycle_accounting(run_mode=mode) == before
    assert not store.connection.in_transaction


@pytest.mark.parametrize("committed_round_trip", [("LIVE", "foreign-stop"), ("LIVE", "wrong-containing-order"),
    ("LIVE", "wrong-containing-root"), ("LIVE", "wrong-role"), ("LIVE", "wrong-account"),
    ("LIVE", "wrong-perm"), ("LIVE", "duplicate-frame")], indirect=True)
def test_live_cold_reader_refuses_stop_without_exact_owning_witness(committed_round_trip):
    store, mode = committed_round_trip
    before = store.fetch_committed_lifecycle_accounting(run_mode=mode)
    report = TradeLifecycleEngine(store).committed_accounting_snapshot(run_mode=mode)
    assert not report["available"]
    assert _ROOT not in report["verified_historical_roots"]
    assert [event["event_type"] for event in report["events"]] == ["ENTRY_FILL"]
    assert report["trades"][0]["quantity_open"] == 1
    assert store.fetch_committed_lifecycle_accounting(run_mode=mode) == before


@pytest.mark.parametrize("committed_round_trip", [
    ("LIVE", "losing-prefix"), ("LIVE", "aliased-losing-prefix"), ("LIVE", "incomplete-frame"),
], indirect=True)
def test_unavailable_live_root_retains_its_already_witnessed_loss(committed_round_trip):
    store, mode = committed_round_trip
    report = TradeLifecycleEngine(store).committed_accounting_snapshot(run_mode=mode)
    assert not report["available"]
    assert _ROOT not in report["verified_historical_roots"]
    assert [event["event_type"] for event in report["events"]] == ["ENTRY_FILL", "STOP_EXIT"]
    assert report["trades"][0]["gross_realized_pnl"] == -.5


@pytest.mark.parametrize("committed_round_trip", [
    ("LIVE", shape) for shape in ("unrelated-journal-error", "empty-dict", "false", "zero", "empty-string")
], indirect=True)
def test_live_bad_order_does_not_erase_an_independently_witnessed_root(committed_round_trip):
    store, mode = committed_round_trip
    report = TradeLifecycleEngine(store).committed_accounting_snapshot(run_mode=mode)
    assert not report["available"]
    assert report["findings"]["00-unrelated"] == "COMMITTED_LIVE_WITNESS_FRAMES_INVALID"
    assert report["verified_historical_roots"] == [_ROOT]
    assert report["trades"][0]["gross_realized_pnl"] == -.5


@pytest.mark.parametrize("committed_round_trip", [
    ("LIVE", "reused-id-new-account"), ("LIVE", "reused-id-new-session"),
], indirect=True)
def test_live_distinct_scopes_can_use_the_same_native_order_ids(committed_round_trip):
    store, mode = committed_round_trip
    report = TradeLifecycleEngine(store).committed_accounting_snapshot(run_mode=mode)
    assert report["available"]
    assert report["verified_historical_roots"] == [_ROOT, "second-entry"]
    assert [(event["lifecycle_trade_id"], event["order_id"]) for event in report["events"]] == [
        (_ROOT, "71"), (_ROOT, "72"), ("second-entry", "71"), ("second-entry", "72"),
    ]
