"""Offline dispatch races with the existing supervised one-share ABCD fixture."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.core import paper_release
from test_ross_paper_release import Client, clean_account_observer, engine


def _prepare(gate, client, engine):
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100")
    return gate.authorize(request, client, SimpleNamespace(secType="STK"), order,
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
