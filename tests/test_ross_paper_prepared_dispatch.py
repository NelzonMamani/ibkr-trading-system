"""Offline dispatch races with the existing supervised one-share ABCD fixture."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.core import paper_release
from test_ross_paper_release import Client, clean_account_observer, engine


def _prepare(gate, client, engine):
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    return gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                          datetime.now(timezone.utc), engine)


@pytest.mark.parametrize("first", [0, 1])
def test_prepared_entries_share_one_dispatch_attempt(engine, clean_account_observer, first):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    pending = [_prepare(gate, client, engine) for _ in range(2)]
    assert not gate.attempted
    pending[first]()
    assert gate.attempted
    for consume in pending:
        with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_ATTEMPT_USED"):
            consume()


@pytest.mark.parametrize("field", ["client_id", "_position_connection_epoch", "_managed_accounts_generation"])
def test_scope_change_invalidates_every_prepared_entry(engine, clean_account_observer, field):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    first = _prepare(gate, client, engine)
    second = _prepare(gate, client, engine)
    prior = getattr(client, field, 0)
    setattr(client, field, prior + 1)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_NATIVE_SCOPE_CHANGED"):
        first()
    # Restoring the old identity cannot resurrect another stale authorization.
    setattr(client, field, prior)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_NATIVE_SCOPE_CHANGED"):
        second()
    assert not gate.attempted


@pytest.mark.parametrize("field", ["_native_quarantined", "_failsafe_block_new_entries",
                                    "startup_recovery_complete"])
def test_recovery_loss_after_preparation_vetoes_dispatch(engine, clean_account_observer, field):
    gate = paper_release.PaperRelease("DU100")
    consume = _prepare(gate, Client(), engine)
    setattr(engine, field, (lambda: False) if field == "startup_recovery_complete" else True)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_RECOVERY_NOT_CLEAR"):
        consume()
    assert not gate.attempted


@pytest.mark.parametrize("stop", [True, -1, "10.0", float("inf"), float("nan"), 10.25, 10.50])
def test_preparation_refuses_invalid_or_crossed_protective_stop(
        engine, clean_account_observer, stop):
    gate = paper_release.PaperRelease("DU100")
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=stop,
                              take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_REQUIRES_STANDALONE_ABCD_ONE_SHARE"):
        gate.authorize(request, Client(), SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                       datetime.now(timezone.utc), engine)
    assert not gate.attempted and gate.scope is None


@pytest.mark.parametrize("limit", [None, float("inf"), True, 10**400])
def test_preparation_requires_finite_limit_to_evaluate_stop(engine, clean_account_observer, limit):
    gate = paper_release.PaperRelease("DU100")
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=limit, stop_loss_price=0.75,
                              take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_REQUIRES_STANDALONE_ABCD_ONE_SHARE"):
        gate.authorize(request, Client(), SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                       datetime.now(timezone.utc), engine)
    assert not gate.attempted and gate.scope is None


@pytest.mark.parametrize("invalid", [None, False, 0, "", {}, ()])
def test_missing_order_snapshot_also_revokes_prepared_permission(engine, clean_account_observer, invalid):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    consume = _prepare(gate, client, engine)
    client.orders = invalid
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_CURRENT_CLIENT_ORDERS_UNAVAILABLE"):
        _prepare(gate, client, engine)
    client.orders = []
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_CURRENT_CLIENT_ORDERS_UNAVAILABLE"):
        consume()
    assert not gate.attempted


def test_order_query_error_revokes_pending_dispatch(engine, clean_account_observer, monkeypatch):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    consume = _prepare(gate, client, engine)

    def unavailable(**kwargs):
        raise RuntimeError("disconnected")

    with monkeypatch.context() as scope:
        scope.setattr(client, "openOrders", unavailable)
        with pytest.raises(RuntimeError, match="CURRENT_CLIENT_ORDERS_UNAVAILABLE"):
            _prepare(gate, client, engine)
    with pytest.raises(RuntimeError, match="CURRENT_CLIENT_ORDERS_UNAVAILABLE"):
        consume()
    assert not gate.attempted


@pytest.mark.parametrize("stage", ["observe_account_orders", "collect_broker_position_snapshot"])
def test_incomplete_refresh_invalidates_past_permission_only(engine, clean_account_observer, monkeypatch, stage):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    old = _prepare(gate, client, engine)

    def interrupted(*args, **kwargs):
        with pytest.raises(RuntimeError, match="REFRESH_IN_PROGRESS"):
            old()
        raise TimeoutError("interrupted")

    with monkeypatch.context() as scope:
        scope.setattr(gate if stage == "observe_account_orders" else paper_release, stage, interrupted)
        with pytest.raises(TimeoutError):
            _prepare(gate, client, engine)
    new = _prepare(gate, client, engine)
    with pytest.raises(RuntimeError, match="REFRESH_FAILED"):
        old()
    assert not gate.attempted
    new()
    assert gate.attempted
