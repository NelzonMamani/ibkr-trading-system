"""Exercise the owner and retirement paths without a broker connection."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.adapters.brokers.ibkr import ibkr_client as client


@pytest.fixture
def historical_owner(monkeypatch):
    monkeypatch.delenv("PR1090_PREMARKET_HISTORY_EVIDENCE", raising=False)
    owner = object.__new__(client.IbkrClient)
    owner.__dict__.update(
        _lock=threading.RLock(), _stop_event=threading.Event(),
        _order_status_events={}, _order_state_registry={}, _last_reserved_order_id=None,
        _req_id=0, _historical_states={}, _historical_events={}, _historical_data={},
        _historical_tick_states={},
        _historical_pacing_owner=SimpleNamespace(
            acquire_active=lambda _token, **_kwargs: None,
            release_active=lambda *_tokens: True,
        ),
        _request_type_by_req_id={}, _position_connection_epoch=1, client_id=71,
        snapshot_timeout_seconds=5, isConnected=lambda: True, serverVersion=lambda: 1,
        _register_request=Mock(), _request_id_conflicted=Mock(return_value=False),
        _raise_if_request_id_conflicted=Mock(),
    )
    now = [100.0]
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now[0]))
    contract = client.Contract()
    contract.symbol, contract.secType, contract.exchange = "TEST", "STK", "SMART"
    contract.currency, contract.conId = "USD", 123
    return owner, contract, now


@pytest.mark.parametrize("outer", [True, False])
def test_history_deadline_diagnostics(monkeypatch, capsys, outer, historical_owner):
    owner, contract, now = historical_owner

    def send(*args):
        now[0] += 1 if outer else 5

    monkeypatch.setattr(client.EClient, "reqHistoricalData", send)
    cancel = Mock()
    monkeypatch.setattr(client.EClient, "cancelHistoricalData", cancel)
    monkeypatch.setattr(client, "checkpoint", Mock(side_effect=[
        None, None, None,
        client.AcquisitionDeadlineExceeded("test") if outer else None,
    ]))
    if outer:
        with pytest.raises(client.AcquisitionDeadlineExceeded):
            owner._owned_historical_request(5, contract)
    else:
        owner._owned_historical_request(5, contract)
    output = capsys.readouterr().out
    assert "req_id=5 outcome=TIMEOUT" in output
    assert ("elapsed_seconds=1.000000 timeout_source=ACQUISITION_DEADLINE" if outer else
            "elapsed_seconds=5.000000 timeout_source=REQUEST_BUDGET") in output
    cancel.assert_called_once_with(5)
    assert not owner._historical_states


@pytest.mark.parametrize("delay,outer", [(5, False), (6, False), (1, True)])
def test_expired_history_never_dispatches_or_cancels(monkeypatch, capsys, historical_owner, delay, outer):
    from src.core import acquisition

    owner, contract, now = historical_owner

    def late_scope():
        now[0] += delay
        return 1

    owner.serverVersion = late_scope
    monkeypatch.setattr(acquisition, "time", client.time)
    send, cancel = Mock(), Mock()
    monkeypatch.setattr(client.EClient, "reqHistoricalData", send)
    monkeypatch.setattr(client.EClient, "cancelHistoricalData", cancel)
    if outer:
        with pytest.raises(client.AcquisitionDeadlineExceeded):
            with acquisition.acquisition_deadline(101):
                owner._owned_historical_request(5, contract)
    else:
        result = owner._owned_historical_request(5, contract)
        assert result.status == "TIMEOUT"
        assert result.request_dispatched_at_utc is None
        assert result.dispatched_contract_identity is None and result.request_spec is None
    send.assert_not_called()
    cancel.assert_not_called()
    assert not owner._historical_states and not owner._historical_events and not owner._historical_data
    output = capsys.readouterr().out
    assert "timeout_source=" + ("ACQUISITION_DEADLINE" if outer else "REQUEST_BUDGET") in output
