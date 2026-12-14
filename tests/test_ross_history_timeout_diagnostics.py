"""Exercise the owner and retirement paths without a broker connection."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.adapters.brokers.ibkr import ibkr_client as client


@pytest.mark.parametrize("outer", [True, False])
def test_history_deadline_diagnostics(monkeypatch, capsys, outer):
    monkeypatch.delenv("PR1090_PREMARKET_HISTORY_EVIDENCE", raising=False)
    owner = object.__new__(client.IbkrClient)
    owner.__dict__.update(
        _lock=threading.RLock(), _stop_event=threading.Event(),
        _order_status_events={}, _order_state_registry={}, _last_reserved_order_id=None,
        _req_id=0, _historical_states={}, _historical_events={}, _historical_data={},
        _request_type_by_req_id={}, _position_connection_epoch=1, client_id=71,
        snapshot_timeout_seconds=5, isConnected=lambda: True, serverVersion=lambda: 1,
        _register_request=Mock(), _request_id_conflicted=Mock(return_value=False),
        _raise_if_request_id_conflicted=Mock(),
    )
    now = [100.0]
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now[0]))
    def send(*args):
        now[0] += 1 if outer else 5

    monkeypatch.setattr(client.EClient, "reqHistoricalData", send)
    cancel = Mock()
    monkeypatch.setattr(client.EClient, "cancelHistoricalData", cancel)
    monkeypatch.setattr(client, "checkpoint", Mock(side_effect=[
        None, client.AcquisitionDeadlineExceeded("test") if outer else None,
    ]))
    contract = client.Contract()
    contract.symbol, contract.secType, contract.exchange = "TEST", "STK", "SMART"
    contract.currency, contract.conId = "USD", 123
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
