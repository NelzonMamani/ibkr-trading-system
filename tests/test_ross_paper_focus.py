"""No socket or order submission. Exercise the adapter with isolated request IDs."""
from datetime import datetime, timedelta, timezone
from threading import Event, RLock
from types import SimpleNamespace as NS

import pytest

from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.core.ross_paper_focus import PaperFocus, identities
from src.core.ross_paper_journal import supervised_recording
from tools.ross.paper_experiments import trial, review


class QuoteClient:
    open_paper_focus = IbkrClient.open_paper_focus
    retire_paper_focus = IbkrClient.retire_paper_focus
    paper_focus_current = IbkrClient.paper_focus_current
    _register_request = IbkrClient._register_request
    _next_req_id = IbkrClient._next_req_id
    _cleanup_market_request = IbkrClient._cleanup_market_request
    _request_id_conflicted = IbkrClient._request_id_conflicted
    _build_ticker = IbkrClient._build_ticker

    def __init__(self, journal):
        self._ross_paper_journal = journal
        self._lock, self._stop_event = RLock(), Event()
        self.client_id, self._position_connection_epoch = 71, 7
        self.market_data_type = "LIVE"
        self._req_id, self._last_reserved_order_id, self._next_valid_order_id = 10, 12, 20
        self._order_status_events, self._order_state_registry = {}, {}
        self._pending_request_allocations = set()
        self._market_data, self._market_events, self._ticker_by_req_id = {}, {}, {}
        self._active_market_req_ids = {10}
        self._req_id_by_contract_key = {(41, "AAA", "STK", "SMART", "USD"): 10}
        self.sent, self.cancelled = [], []

    def is_connected(self):
        return True

    def serverVersion(self):
        return 180

    def _send_quote(self, *args):
        self.sent.append(args)

    def cancelMktData(self, req):
        self.cancelled.append(req)
        self._cleanup_market_request(req)


def row(n):
    return NS(symbol=chr(65+n)*3, con_id=41+n)


def focus(log):
    c = QuoteClient(log)
    release = NS(scope=(c, 71, 7, 0), _scope=lambda client: (client, client.client_id, client._position_connection_epoch, 0),
                 journal=log, rejection=None, attempted=False)
    return c, PaperFocus(release)


def test_rotate_with_active_signal(tmp_path, monkeypatch):
    timer = [100]
    monkeypatch.setattr("src.core.ross_paper_focus.monotonic", lambda: timer[0])
    with supervised_recording(tmp_path) as log:
        client, streams = focus(log)
        streams.refresh([row(i) for i in range(6)])
        assert len(client.sent) == 5
        assert [a[0] for a in client.sent] == list(range(21, 26))
        assert all(a[2:] == ("", False, False, []) for a in client.sent)
        assert all(a[1].secType == "STK" and a[1].currency == "USD" for a in client.sent)
        streams.pin("AAA")
        streams.refresh([row(i) for i in range(1,6)])
        assert len(client.sent) == 5 and client.cancelled == []
        timer[0] += 126
        streams.refresh([row(i) for i in range(1,6)])
        assert len(client.sent) == 6 and client.cancelled == [21]
        assert client._req_id_by_contract_key == {(41, "AAA", "STK", "SMART", "USD"): 10}
        streams.release.attempted = True
        streams.refresh([])
        assert len(streams.active) == 5
    report = review(log.path)
    assert len(report["coverage"]) == 6
    assert all(r["bid_count"] == 0 for r in report["coverage"])


def test_scope_loss_never_cancels_another_epoch(tmp_path):
    with supervised_recording(tmp_path) as log:
        c, pool = focus(log)
        pool.refresh([row(0)])
        c._position_connection_epoch += 1
        pool.refresh([row(1)])
        assert pool.disabled and not c.cancelled and len(c.sent) == 1
        assert pool.bindings({"AAA":41}) == {}
        pool.pin("AAA",41)
        assert not pool.until
    assert review(log.path)["focus_interruptions"] == 1


def test_unbound_stream_and_failed_send(tmp_path):
    assert identities([row(0), NS(symbol="AAA", con_id=40), row(1), NS(symbol="XYZ", con_id=42)]) == {}
    with supervised_recording(tmp_path) as log:
        c, pool = focus(log)
        c._send_quote = lambda *a: (_ for _ in ()).throw(RuntimeError("send failed"))
        pool.refresh([row(0)])
        assert pool.disabled and not c._ticker_by_req_id and c._active_market_req_ids == {10}
    with pytest.raises(RuntimeError, match="SCOPE"):
        c.open_paper_focus("AAA", 41, journal=log, epoch=7)


def test_coverage_and_request_isolation(tmp_path):
    start = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    signal = dict(symbol="AAA", stop_loss_price=9.95)
    tape = []
    for s, bid in enumerate((999, 1005, 1010, 1015, 1008), 1):
        for i, (field, tick, value) in enumerate((("market_timestamp", 45, (start+timedelta(seconds=s)).isoformat()),
                                                 ("ask", 2, (bid+1)/100), ("bid", 1, bid/100))):
            now = start+timedelta(seconds=s, milliseconds=10*i)
            for request in (10, 21):
                tape.append((len(tape)+1, now, dict(field=field, tick_type=tick, value=value,
                    request=request, epoch=7, continuous=request == 21, con_id=41, symbol="AAA",
                    feed=1, confirmed=True, received_at=now.isoformat(), feed_at=start.isoformat())))
    result = trial(signal, start, tape, {"AAA": 41})
    assert result["state"] == "MATCHED" and result["request"] == 21
    assert trial(signal, start, tape, {"AAA": 42})["state"] == "NO_FRESH_BOOK"
    tape[7][2]["interrupted"] = True
    assert trial(signal, start, tape, {"AAA": 41})["state"] == "INCOMPLETE"


def test_one_bounded_replacement_on_no_initial_book(tmp_path, monkeypatch):
    timer = [0]
    monkeypatch.setattr("src.core.ross_paper_focus.monotonic", lambda: timer[0])
    with supervised_recording(tmp_path) as log:
        client, pool = focus(log)
        pool.refresh([row(0), row(1)])
        healthy = pool.active[("BBB", 42)]
        healthy.marketDataTypeConfirmed, healthy.marketDataType = True, 1
        healthy.fieldReceivedAt.update(bid="received", ask="received")
        timer[0] = 9
        pool.refresh([row(0), row(1)])
        assert not client.cancelled
        for t in (11, 24, 100):
            timer[0] = t
            pool.refresh([row(0), row(1)])
        assert client.cancelled == [21]
        assert pool.active[("AAA", 41)].reqId == 23
        assert pool.active[("BBB", 42)] is healthy
    report = review(log.path)
    assert len(report["coverage"]) == 3
    assert sum("focus_startup_timeout" in x for x in report["coverage"]) == 2


def test_broker_rejection_not_retried(tmp_path):
    with supervised_recording(tmp_path) as log:
        client, pool = focus(log)
        pool.refresh([row(0)])
        pool.active[("AAA", 41)].brokerErrors.append({"code":354})
        for _ in range(4):
            pool.refresh([row(0)])
        assert len(client.sent) == 1 and client.cancelled == [21]
        assert not pool.active
