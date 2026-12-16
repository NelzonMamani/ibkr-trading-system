"""Synthetic historical-tick request ownership; no broker connection or orders."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import threading
from types import SimpleNamespace
import sqlite3

import pytest
from ibapi.client import EClient
from ibapi.contract import Contract, ContractDetails

from src.adapters.brokers.ibkr import ibkr_client as native_module
from src.adapters.brokers.ibkr.ibkr_client import IbkrClient
from src.core.acquisition import (
    AcquisitionCancelled,
    AcquisitionDeadlineExceeded,
    acquisition_deadline,
    acquisition_scope,
)
from src.ibkr.historical_pacing import HistoricalPacingOwner
from src.market_data.candidate_identity import CandidateIdentity


pytestmark = pytest.mark.real_historical_pacing


def contract():
    value = Contract()
    value.symbol = "TEST"
    value.secType = "STK"
    value.exchange = "SMART"
    value.primaryExchange = "NASDAQ"
    value.currency = "USD"
    value.localSymbol = "TEST"
    value.tradingClass = "TEST"
    value.conId = 42
    return value


def last_tick(at, *, price="10.25", size="100"):
    return SimpleNamespace(
        time=int(at.timestamp()), price=Decimal(price), size=Decimal(size),
        tickAttribLast=SimpleNamespace(pastLimit=False, unreported=False),
        exchange="NASDAQ", specialConditions="",
    )


def bid_ask_tick(at, *, bid="10.24", ask="10.26", bid_size="300", ask_size="250"):
    return SimpleNamespace(
        time=int(at.timestamp()), priceBid=Decimal(bid), priceAsk=Decimal(ask),
        sizeBid=Decimal(bid_size), sizeAsk=Decimal(ask_size),
        tickAttribBidAsk=SimpleNamespace(bidPastLow=False, askPastHigh=False),
    )


@pytest.fixture
def cutoff():
    return datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=5)


@pytest.fixture
def client(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("network/order path must not be used")

    monkeypatch.setattr(EClient, "connect", forbidden)
    monkeypatch.setattr(EClient, "placeOrder", forbidden)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", forbidden)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda *_args: None)
    value = IbkrClient("127.0.0.1", 7497, 17, 0.02, "DELAYED", True)
    # These cases exercise synchronous callback ownership after real durable
    # SQLite admission. Windows suite contention has exceeded 0.2s before
    # dispatch, so keep bounded headroom here; explicit deadline tests override
    # or advance their own clocks.
    value.snapshot_timeout_seconds = 2.0
    monkeypatch.setattr(value, "isConnected", lambda: True)
    monkeypatch.setattr(
        value, "_qualify_halt_resume_contract",
        lambda selected, identity: deepcopy(selected)
        if CandidateIdentity.from_contract(selected) == identity else None,
    )
    return value


def assert_clean(client):
    assert client._historical_tick_states == {}
    assert not any(kind.startswith("HISTORICAL_TICKS_")
                   for kind in client._request_type_by_req_id.values())


def assert_no_active_lease(client):
    assert not native_module._HISTORICAL_ACTIVE_OWNERS
    with sqlite3.connect(client._historical_pacing_owner.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM historical_active").fetchone()[0] == 0


def contract_detail(value):
    detail = ContractDetails()
    detail.contract = value
    detail.longName = "Synthetic exact issuer"
    detail.validExchanges = "SMART,NASDAQ"
    detail.marketRuleIds = "26,26"
    return detail


def assert_qualification_clean(client, req_id):
    assert req_id not in client._contract_events
    assert req_id not in client._contract_details
    assert req_id not in client._request_type_by_req_id
    assert req_id not in client._request_context_by_req_id
    assert req_id not in client._errors


def restore_native_halt_qualification(client, monkeypatch):
    monkeypatch.setattr(
        client,
        "_qualify_halt_resume_contract",
        IbkrClient._qualify_halt_resume_contract.__get__(client, IbkrClient),
    )


class FailingRegistration(dict):
    def __setitem__(self, _key, _value):
        raise MemoryError("synthetic registration failure")


def test_pair_uses_two_owned_ids_and_preserves_raw_quote_facts(
    client, cutoff, monkeypatch,
):
    sent = []

    def send(self, req_id, _contract, start, end, count, family, use_rth, ignore_size, options):
        sent.append((req_id, start, end, count, family, use_rth, ignore_size, options))
        boundary = cutoff - timedelta(seconds=2)
        if family == "TRADES":
            # IBKR may complete the earliest requested second in full.
            self.historicalTicksLast(
                req_id,
                [last_tick(boundary), last_tick(boundary, price="10.26", size="25")],
                True,
            )
        else:
            # Transport retains zero size and crossed/locked raw facts.
            self.historicalTicksBidAsk(
                req_id,
                [
                    bid_ask_tick(boundary, bid="10.25", ask="10.25", bid_size="0", ask_size="0"),
                    bid_ask_tick(boundary, bid="10.26", ask="10.25", bid_size="0", ask_size="5"),
                ],
                True,
            )

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    evidence = client.acquire_halt_resume_evidence(
        contract(), end_at_utc=cutoff, number_of_ticks=1, use_rth=False,
    )

    assert [row[0] for row in sent] == [1, 2]
    assert [row[4] for row in sent] == ["TRADES", "BID_ASK"]
    assert all(row[1] == "" and row[3] == 1 and row[5:] == (0, False, []) for row in sent)
    assert evidence.trades.request_id != evidence.bid_ask.request_id
    assert evidence.trades.received_count == evidence.bid_ask.received_count == 2
    assert evidence.bid_ask.rows[0].bid_size == Decimal("0")
    assert evidence.bid_ask.rows[0].bid == evidence.bid_ask.rows[0].ask
    assert evidence.bid_ask.rows[1].bid > evidence.bid_ask.rows[1].ask
    assert sum(row[3] for row in client._historical_pacing_reservations) == 3
    assert_clean(client)


def test_pair_freezes_one_qualified_contract_against_caller_mutation(
    client, cutoff, monkeypatch,
):
    qualified = contract()
    dispatched = []

    def send(self, req_id, frozen, _start, _end, _count, family, *_args):
        dispatched.append((family, frozen.symbol, frozen.conId))
        if family == "TRADES":
            qualified.symbol = "MUTATED"
            qualified.conId = 99
            self.historicalTicksLast(
                req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
            )
        else:
            self.historicalTicksBidAsk(
                req_id, [bid_ask_tick(cutoff - timedelta(seconds=1))], True,
            )

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    evidence = client.acquire_halt_resume_evidence(
        qualified, end_at_utc=cutoff, number_of_ticks=1,
    )
    assert dispatched == [("TRADES", "TEST", 42), ("BID_ASK", "TEST", 42)]
    assert evidence.contract_identity.symbol == "TEST"
    assert evidence.contract_identity.con_id == 42
    assert (qualified.symbol, qualified.conId) == ("MUTATED", 99)
    assert_clean(client)


def test_done_false_accumulates_batches_until_genuine_done(client, cutoff, monkeypatch):
    def send(self, req_id, *_args):
        self.historicalTicksLast(req_id, [last_tick(cutoff - timedelta(seconds=2))], False)
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1), price="10.30")], True,
        )

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=2, what_to_show="TRADES",
    )
    assert receipt.completed and receipt.done
    assert [row.ordinal for row in receipt.rows] == [0, 1]
    assert [row.price for row in receipt.rows] == [Decimal("10.25"), Decimal("10.30")]
    assert_clean(client)


def test_foreign_wrong_family_and_late_callbacks_cannot_mutate_receipt(
    client, cutoff, monkeypatch,
):
    request_id = None

    def send(self, req_id, *_args):
        nonlocal request_id
        request_id = req_id
        row = last_tick(cutoff - timedelta(seconds=1))
        self.historicalTicksLast(req_id + 100, [row], True)
        self.historicalTicksBidAsk(req_id, [bid_ask_tick(cutoff - timedelta(seconds=1))], True)
        self.historicalTicksLast(req_id, [row], True)

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="TRADES",
    )
    client.historicalTicksLast(
        request_id, [last_tick(cutoff, price="99.00")], True,
    )
    assert len(receipt.rows) == 1
    assert receipt.rows[0].price == Decimal("10.25")
    assert request_id + 100 not in client._request_context_by_req_id
    assert_clean(client)


def test_broker_error_is_terminal_and_cleans_owner(client, cutoff, monkeypatch):
    cancelled = []

    def send(self, req_id, *_args):
        self.error(req_id, 162, "synthetic historical data error")

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda _self, req_id: cancelled.append(req_id))
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="TRADES",
    )
    assert receipt.status == "ERROR" and receipt.error_code == 162 and not receipt.done
    assert cancelled == [receipt.request_id]
    assert_clean(client)
    assert_no_active_lease(client)


def test_timeout_is_terminal_cancelled_once_and_cleans_owner(client, cutoff, monkeypatch):
    cancelled = []
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: None)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda _self, req_id: cancelled.append(req_id))
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="BID_ASK",
    )
    assert receipt.status == "TIMEOUT"
    assert receipt.timeout_source == "REQUEST_BUDGET"
    assert cancelled == [receipt.request_id]
    assert_clean(client)
    assert_no_active_lease(client)


def test_completed_request_retains_identical_pacing_reservation(
    client, cutoff, monkeypatch,
):
    sent = []

    def send(self, req_id, *_args):
        sent.append(req_id)
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
        )

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    first = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="TRADES",
    )
    second = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="TRADES",
    )
    assert first.completed
    assert second.status == "ERROR"
    assert second.error_code == client.HISTORICAL_PACING_ERROR_CODE
    assert sent == [first.request_id]
    assert len(client._historical_pacing_reservations) == 1
    assert_clean(client)


def test_disconnect_scope_change_during_retirement_suppresses_stale_cancel(
    client, cutoff, monkeypatch,
):
    cancelled = []
    conflict_checks = 0

    def conflict(_req_id):
        nonlocal conflict_checks
        conflict_checks += 1
        if conflict_checks == 2:
            # Model disconnect winning immediately after the owner is removed.
            client._stop_event.set()
            client._invalidate_position_queries()
        return False

    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: None)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda _self, req_id: cancelled.append(req_id))
    monkeypatch.setattr(client, "_request_id_conflicted", conflict)
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="TRADES",
    )
    assert receipt.status == "TIMEOUT"
    assert conflict_checks == 2
    assert client._position_connection_epoch == 1
    assert cancelled == []
    assert_clean(client)


def test_disconnect_wakes_owner_without_wire_cancel(client, cutoff, monkeypatch):
    cancelled = []

    def send(self, _req_id, *_args):
        self.connectionClosed()

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda _self, req_id: cancelled.append(req_id))
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1, what_to_show="TRADES",
    )
    assert receipt.status == "DISCONNECTED"
    assert receipt.connection_epoch == 0
    assert client._position_connection_epoch == 1
    assert cancelled == []
    assert_clean(client)
    assert_no_active_lease(client)


def test_disconnect_after_terminal_tick_callback_preserves_completion(
    client, cutoff, monkeypatch,
):
    def send(self, req_id, *_args):
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
        )
        self.connectionClosed()

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )

    assert receipt.completed
    assert receipt.received_count == 1
    assert_clean(client)
    assert_no_active_lease(client)


def test_disconnect_after_terminal_bar_callback_preserves_completion(client, monkeypatch):
    def send(self, req_id, *_args):
        self.historicalDataEnd(req_id, "", "")
        self.connectionClosed()

    monkeypatch.setattr(EClient, "reqHistoricalData", send)
    result = client.reqHistoricalData(
        contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
        whatToShow="TRADES", useRTH=True, formatDate=1, keepUpToDate=False,
        chartOptions=[],
    )

    assert result.completed
    assert result.status == "COMPLETE_EMPTY"
    assert client._historical_states == {}
    assert_no_active_lease(client)


def test_disconnect_cannot_publish_stop_inside_tick_dispatch(
    client, cutoff, monkeypatch,
):
    checks = 0
    disconnect_started = threading.Event()
    disconnect_finished = threading.Event()
    threads = []
    sent_after_stop = []

    def disconnect():
        disconnect_started.set()
        try:
            client.disconnect()
        finally:
            disconnect_finished.set()

    def connected():
        nonlocal checks
        checks += 1
        if checks == 3:
            thread = threading.Thread(target=disconnect)
            threads.append(thread)
            thread.start()
            assert disconnect_started.wait(timeout=1)
            # The request owns the client lock. Shutdown may begin, but it may
            # not publish the stop state in the middle of the guarded send.
            assert not disconnect_finished.wait(timeout=.05)
        return True

    def send(self, req_id, *_args):
        sent_after_stop.append(self._stop_event.is_set())
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
        )

    monkeypatch.setattr(client, "isConnected", connected)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )
    for thread in threads:
        thread.join(timeout=1)

    assert receipt.completed
    assert sent_after_stop == [False]
    assert disconnect_finished.is_set()
    assert_clean(client)
    assert_no_active_lease(client)


def test_unavailable_pacing_state_blocks_tick_before_wire(client, cutoff, monkeypatch):
    client._historical_pacing_owner.path.write_bytes(b"not a sqlite database")
    sent = []
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )
    assert receipt.status == "ERROR"
    assert receipt.error_code == client.HISTORICAL_PACING_STATE_ERROR_CODE
    assert sent == []
    assert_clean(client)


@pytest.mark.parametrize("invalidated", ["DEADLINE", "DISCONNECT", "SOURCE"])
def test_tick_rechecks_owner_scope_after_durable_reservation(
    client, cutoff, monkeypatch, invalidated,
):
    connected = [True]
    sent = []
    monkeypatch.setattr(client, "isConnected", lambda: connected[0])
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))

    def reserve(*_args, **_kwargs):
        state = next(iter(client._historical_tick_states.values()))
        if invalidated == "DEADLINE":
            state["deadline"] = native_module.time.monotonic() - 1.0
        elif invalidated == "DISCONNECT":
            connected[0] = False
        else:
            client.client_id += 1
        return None

    monkeypatch.setattr(client, "_reserve_historical_pacing", reserve)
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )
    assert receipt.status == ("TIMEOUT" if invalidated == "DEADLINE" else "DISCONNECTED")
    assert sent == []
    assert_clean(client)
    assert_no_active_lease(client)


@pytest.mark.parametrize("invalidated", ["DEADLINE", "DISCONNECT", "SOURCE"])
def test_bar_rechecks_owner_scope_after_durable_reservation(client, monkeypatch, invalidated):
    connected = [True]
    sent = []
    monkeypatch.setattr(client, "isConnected", lambda: connected[0])
    monkeypatch.setattr(EClient, "reqHistoricalData", lambda *_args: sent.append(True))

    def reserve(*_args, **_kwargs):
        state = next(iter(client._historical_states.values()))
        if invalidated == "DEADLINE":
            state["deadline"] = native_module.time.monotonic() - 1.0
        elif invalidated == "DISCONNECT":
            connected[0] = False
        else:
            client.client_id += 1
        return None

    monkeypatch.setattr(client, "_reserve_historical_pacing", reserve)
    result = client.reqHistoricalData(
        contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
        whatToShow="TRADES", useRTH=True, formatDate=1, keepUpToDate=False,
        chartOptions=[],
    )
    assert result.status == ("TIMEOUT" if invalidated == "DEADLINE" else "DISCONNECTED")
    assert sent == []
    assert client._historical_states == {}
    assert_no_active_lease(client)


@pytest.mark.parametrize("family", ["TICKS", "BARS"])
def test_upstream_scope_loss_before_callback_invalidates_owner(
    client, cutoff, monkeypatch, family,
):
    # Prove this reaches callback scope invalidation, not pre-dispatch timeout.
    dispatched = []

    def send_ticks(self, req_id, *_args):
        dispatched.append("TICKS")
        self.error(-1, 1100, "synthetic upstream loss")
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
        )

    def send_bars(self, req_id, *_args):
        dispatched.append("BARS")
        self.error(-1, 1100, "synthetic upstream loss")
        self.historicalData(req_id, SimpleNamespace(date="20261215 10:00:00"))
        self.historicalDataEnd(req_id, "", "")

    if family == "TICKS":
        monkeypatch.setattr(EClient, "reqHistoricalTicks", send_ticks)
        result = client.request_historical_tick_receipt(
            contract(), end_at_utc=cutoff, number_of_ticks=1,
            what_to_show="TRADES",
        )
        assert result.status == "DISCONNECTED"
        assert result.rows == () and not result.done
        assert result.connection_epoch == 0
        assert_clean(client)
    else:
        monkeypatch.setattr(EClient, "reqHistoricalData", send_bars)
        result = client.reqHistoricalData(
            contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
            whatToShow="TRADES", useRTH=True, formatDate=1,
            keepUpToDate=False, chartOptions=[],
        )
        assert result.status == "DISCONNECTED"
        assert result.bars == () and not result.end_received
        assert client._historical_states == {}
    assert dispatched == [family]
    assert client._position_connection_epoch == 1
    assert_no_active_lease(client)


@pytest.mark.parametrize("family", ["TICKS", "BARS"])
def test_terminal_callback_before_upstream_loss_remains_complete(
    client, cutoff, monkeypatch, family,
):
    def send_ticks(self, req_id, *_args):
        row = last_tick(cutoff - timedelta(seconds=1))
        self.historicalTicksLast(req_id, [row], True)
        self.error(-1, 1100, "synthetic upstream loss")
        self.historicalTicksLast(req_id, [row], True)

    def send_bars(self, req_id, *_args):
        self.historicalDataEnd(req_id, "", "")
        self.error(-1, 1100, "synthetic upstream loss")
        self.historicalData(req_id, SimpleNamespace(date="20261215 10:00:00"))

    if family == "TICKS":
        monkeypatch.setattr(EClient, "reqHistoricalTicks", send_ticks)
        result = client.request_historical_tick_receipt(
            contract(), end_at_utc=cutoff, number_of_ticks=1,
            what_to_show="TRADES",
        )
        assert result.completed and result.received_count == 1
        assert result.connection_epoch == 0
        assert_clean(client)
    else:
        monkeypatch.setattr(EClient, "reqHistoricalData", send_bars)
        result = client.reqHistoricalData(
            contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
            whatToShow="TRADES", useRTH=True, formatDate=1,
            keepUpToDate=False, chartOptions=[],
        )
        assert result.completed and result.status == "COMPLETE_EMPTY"
        assert result.bars == () and result.end_received
        assert client._historical_states == {}
    assert client._position_connection_epoch == 1
    assert_no_active_lease(client)


@pytest.mark.parametrize("family", ["TICKS", "BARS"])
def test_stop_predicate_armed_during_pacing_prevents_sdk_dispatch(
    client, cutoff, monkeypatch, family,
):
    stopped = [False]
    sent = []

    def reserve(*_args, **_kwargs):
        stopped[0] = True
        return None

    monkeypatch.setattr(client, "_reserve_historical_pacing", reserve)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))
    monkeypatch.setattr(EClient, "reqHistoricalData", lambda *_args: sent.append(True))
    with pytest.raises(AcquisitionCancelled), acquisition_scope(lambda: stopped[0]):
        if family == "TICKS":
            client.request_historical_tick_receipt(
                contract(), end_at_utc=cutoff, number_of_ticks=1,
                what_to_show="TRADES",
            )
        else:
            client.reqHistoricalData(
                contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
                whatToShow="TRADES", useRTH=True, formatDate=1,
                keepUpToDate=False, chartOptions=[],
            )

    assert sent == []
    assert_clean(client)
    assert client._historical_states == {}
    assert_no_active_lease(client)


@pytest.mark.parametrize("family", ["TICKS", "BARS"])
def test_acquisition_deadline_crossed_during_pacing_prevents_sdk_dispatch(
    client, cutoff, monkeypatch, family,
):
    clock = [100.0]
    sent = []
    client.snapshot_timeout_seconds = .2
    client._historical_pacing_owner._monotonic = lambda: clock[0]
    monkeypatch.setattr(native_module.time, "monotonic", lambda: clock[0])

    def reserve(*_args, **_kwargs):
        clock[0] = 100.15
        return None

    monkeypatch.setattr(client, "_reserve_historical_pacing", reserve)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))
    monkeypatch.setattr(EClient, "reqHistoricalData", lambda *_args: sent.append(True))
    with pytest.raises(AcquisitionDeadlineExceeded), acquisition_deadline(100.1):
        if family == "TICKS":
            client.request_historical_tick_receipt(
                contract(), end_at_utc=cutoff, number_of_ticks=1,
                what_to_show="TRADES",
            )
        else:
            client.reqHistoricalData(
                contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
                whatToShow="TRADES", useRTH=True, formatDate=1,
                keepUpToDate=False, chartOptions=[],
            )

    assert sent == []
    assert_clean(client)
    assert client._historical_states == {}
    assert_no_active_lease(client)


def test_halt_qualification_selects_exact_second_row_and_retires_success(
    client, monkeypatch,
):
    restore_native_halt_qualification(client, monkeypatch)
    selected = contract()
    original = CandidateIdentity.from_contract(selected)
    rival = deepcopy(selected)
    rival.conId = 99
    rival.primaryExchange = "NYSE"

    def respond(self, req_id, _requested):
        self.contractDetails(req_id, contract_detail(rival))
        self.contractDetails(req_id, contract_detail(deepcopy(selected)))
        self.contractDetailsEnd(req_id)

    monkeypatch.setattr(EClient, "reqContractDetails", respond)
    qualified = client._qualify_halt_resume_contract(selected, original)
    req_id = client._req_id

    assert CandidateIdentity.from_contract(qualified) == original
    assert qualified is not selected
    assert (selected.conId, selected.primaryExchange) == (42, "NASDAQ")
    assert_qualification_clean(client, req_id)


def test_halt_qualification_stop_armed_during_registration_prevents_sdk_dispatch(
    client, monkeypatch,
):
    restore_native_halt_qualification(client, monkeypatch)
    selected = contract()
    stopped = [False]
    sent = []
    register = client._register_request

    def register_then_stop(*args, **kwargs):
        result = register(*args, **kwargs)
        stopped[0] = True
        return result

    monkeypatch.setattr(client, "_register_request", register_then_stop)
    monkeypatch.setattr(EClient, "reqContractDetails", lambda *_args: sent.append(True))
    with pytest.raises(AcquisitionCancelled), acquisition_scope(lambda: stopped[0]):
        client._qualify_halt_resume_contract(
            selected, CandidateIdentity.from_contract(selected),
        )

    assert sent == []
    assert_qualification_clean(client, client._req_id)


@pytest.mark.parametrize("rows", ["RIVAL_ONLY", "DUPLICATE_EXACT", "STRING_EXACT"])
def test_halt_qualification_rejects_missing_or_ambiguous_exact_identity(
    client, monkeypatch, rows,
):
    restore_native_halt_qualification(client, monkeypatch)
    selected = contract()
    original = CandidateIdentity.from_contract(selected)
    rival = deepcopy(selected)
    rival.conId = 99
    rival.primaryExchange = "NYSE"

    def respond(self, req_id, _requested):
        string_exact = deepcopy(selected)
        string_exact.conId = "42"
        returned = ([rival] if rows == "RIVAL_ONLY" else
                    [string_exact] if rows == "STRING_EXACT" else
                    [deepcopy(selected), deepcopy(selected)])
        for value in returned:
            self.contractDetails(req_id, contract_detail(value))
        self.contractDetailsEnd(req_id)

    monkeypatch.setattr(EClient, "reqContractDetails", respond)
    with pytest.raises(RuntimeError, match="Contract resolution failed"):
        client._qualify_halt_resume_contract(selected, original)
    assert (selected.conId, selected.primaryExchange) == (42, "NASDAQ")
    assert_qualification_clean(client, client._req_id)


def test_halt_qualification_retires_error_owner(client, monkeypatch):
    restore_native_halt_qualification(client, monkeypatch)
    selected = contract()

    def fail(self, req_id, _requested):
        # A partial exact row is not qualification without a genuine end.
        self.contractDetails(req_id, contract_detail(deepcopy(selected)))
        self.error(req_id, 200, "synthetic qualification error")

    monkeypatch.setattr(EClient, "reqContractDetails", fail)
    with pytest.raises(RuntimeError, match="Contract resolution failed"):
        client._qualify_halt_resume_contract(
            selected, CandidateIdentity.from_contract(selected),
        )
    assert_qualification_clean(client, client._req_id)


def test_halt_qualification_retires_timeout_and_ignores_late_callbacks(
    client, monkeypatch,
):
    restore_native_halt_qualification(client, monkeypatch)
    selected = contract()
    client.snapshot_timeout_seconds = .001
    monkeypatch.setattr(EClient, "reqContractDetails", lambda *_args: None)

    with pytest.raises(RuntimeError, match="timeout"):
        client._qualify_halt_resume_contract(
            selected, CandidateIdentity.from_contract(selected),
        )
    req_id = client._req_id
    assert_qualification_clean(client, req_id)

    client.contractDetails(req_id, contract_detail(deepcopy(selected)))
    client.contractDetailsEnd(req_id)
    assert_qualification_clean(client, req_id)


@pytest.mark.parametrize("con_id", [True, "42"])
def test_halt_acquisition_rejects_non_literal_retained_contract_id(
    client, cutoff, con_id,
):
    selected = contract()
    selected.conId = con_id
    with pytest.raises(RuntimeError, match="HALT_RESUME_CONTRACT_QUALIFICATION_FAILED"):
        client.acquire_halt_resume_evidence(selected, end_at_utc=cutoff)
    assert client._req_id == 0


def test_qualification_failure_sends_no_historical_tick_request(
    client, cutoff, monkeypatch,
):
    def reject(*_args):
        raise RuntimeError("synthetic qualification failure")

    monkeypatch.setattr(client, "_qualify_halt_resume_contract", reject)
    with pytest.raises(RuntimeError, match="HALT_RESUME_CONTRACT_QUALIFICATION_FAILED"):
        client.acquire_halt_resume_evidence(contract(), end_at_utc=cutoff)
    assert client._req_id == 0
    assert_clean(client)


def test_qualification_scope_change_before_dispatch_sends_nothing(
    client, cutoff, monkeypatch,
):
    sent = []
    original = client.request_historical_tick_receipt

    def scope_change(*args, **kwargs):
        client._position_connection_epoch += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(client, "request_historical_tick_receipt", scope_change)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))
    with pytest.raises(RuntimeError, match="TRADES_HISTORICAL_TICKS_DISCONNECTED"):
        client.acquire_halt_resume_evidence(contract(), end_at_utc=cutoff)
    assert sent == []
    assert_clean(client)


def test_scope_change_after_first_receipt_prevents_second_request(
    client, cutoff, monkeypatch,
):
    sent = []

    def send(self, req_id, _contract, _start, _end, _count, family, *_args):
        sent.append(family)
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
        )
        self._position_connection_epoch += 1

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    with pytest.raises(RuntimeError, match="SOURCE_SCOPE_CHANGED"):
        client.acquire_halt_resume_evidence(contract(), end_at_utc=cutoff)
    assert sent == ["TRADES"]
    assert_clean(client)


def test_client_id_change_between_registration_and_dispatch_sends_nothing(
    client, cutoff, monkeypatch,
):
    sent = []

    def change_client_id():
        client.client_id = 18

    monkeypatch.setattr(native_module, "checkpoint", change_client_id)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES", expected_client_id=17,
        expected_connection_epoch=0,
    )
    assert receipt.status == "DISCONNECTED"
    assert receipt.client_id == 17 and client.client_id == 18
    assert sent == []
    assert_clean(client)


def test_dispatched_contract_is_frozen_before_registration(client, cutoff, monkeypatch):
    original_contract = contract()
    register = client._register_request

    def mutate_then_register(req_id, request_type, frozen):
        original_contract.symbol = "MUTATED"
        register(req_id, request_type, frozen)

    def send(self, req_id, frozen, *_args):
        assert frozen is not original_contract
        assert (frozen.symbol, frozen.conId) == ("TEST", 42)
        self.historicalTicksLast(
            req_id, [last_tick(cutoff - timedelta(seconds=1))], True,
        )

    monkeypatch.setattr(client, "_register_request", mutate_then_register)
    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    receipt = client.request_historical_tick_receipt(
        original_contract, end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )
    assert receipt.contract_identity.symbol == "TEST"
    assert_clean(client)


def test_bar_and_tick_history_share_one_capacity_bound(client, cutoff, monkeypatch):
    for _ in range(client.HISTORICAL_ACTIVE_LIMIT):
        assert client._acquire_historical_active(
            {"deadline": native_module.time.monotonic() + 10}
        ) is None
    sent = []
    monkeypatch.setattr(EClient, "reqHistoricalTicks", lambda *_args: sent.append(True))
    with pytest.raises(RuntimeError, match="capacity exhausted"):
        client.request_historical_tick_receipt(
            contract(), end_at_utc=cutoff, number_of_ticks=1,
            what_to_show="TRADES",
        )
    assert sent == []
    assert_clean(client)


def test_tick_registration_exception_releases_durable_active_lease(client, cutoff):
    client._historical_tick_states = FailingRegistration()
    with pytest.raises(MemoryError, match="synthetic registration failure"):
        client.request_historical_tick_receipt(
            contract(), end_at_utc=cutoff, number_of_ticks=1,
            what_to_show="TRADES",
        )
    assert_no_active_lease(client)


def test_bar_registration_exception_releases_durable_active_lease(client):
    client._historical_states = FailingRegistration()
    with pytest.raises(MemoryError, match="synthetic registration failure"):
        client.reqHistoricalData(
            contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
            whatToShow="TRADES", useRTH=True, formatDate=1, keepUpToDate=False,
            chartOptions=[],
        )
    assert_no_active_lease(client)


def test_tick_history_capacity_also_blocks_new_bar_history(client, monkeypatch):
    for _ in range(client.HISTORICAL_ACTIVE_LIMIT):
        assert client._acquire_historical_active(
            {"deadline": native_module.time.monotonic() + 10}
        ) is None
    sent = []
    monkeypatch.setattr(EClient, "reqHistoricalData", lambda *_args: sent.append(True))
    result = client.reqHistoricalData(
        contract(), endDateTime="", durationStr="1 D", barSizeSetting="1 min",
        whatToShow="TRADES", useRTH=True, formatDate=1, keepUpToDate=False,
        chartOptions=[],
    )
    assert result.status == "ATTEMPT_CAPACITY"
    assert sent == []
    assert client._historical_states == {}


def test_identical_pacing_boundary_is_monotonic_and_allows_exact_15_seconds(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    descriptor = contract()
    assert client._reserve_historical_pacing(
        descriptor, request_signature=("TICKS", 1),
        what_to_show="TRADES", now=100.0,
    ) is None
    assert client._reserve_historical_pacing(
        descriptor, request_signature=("TICKS", 1),
        what_to_show="TRADES", now=114.999,
    ) == "IDENTICAL_15_SECONDS"
    assert client._reserve_historical_pacing(
        descriptor, request_signature=("TICKS", 1),
        what_to_show="TRADES", now=115.0,
    ) is None


def test_same_contract_tick_type_concurrency_accepts_only_five_weight_units(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    descriptor = contract()

    def reserve(index):
        return client._reserve_historical_pacing(
            descriptor, request_signature=("BARS", index),
            what_to_show="TRADES", now=200.0,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(reserve, range(6)))
    assert outcomes.count(None) == 5
    assert outcomes.count("SAME_CONTRACT_TICK_TYPE_2_SECONDS") == 1
    assert len(client._historical_pacing_reservations) == 5
    assert client._reserve_historical_pacing(
        descriptor, request_signature=("BARS", 6),
        what_to_show="TRADES", now=202.0,
    ) is None


def test_pacing_is_process_shared_across_client_ids_concurrently(
    client, monkeypatch,
):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    other = IbkrClient("127.0.0.1", 7497, 18, 0.02, "DELAYED", True)
    monkeypatch.setattr(other, "isConnected", lambda: True)
    descriptor = contract()
    owners = (client, other, client, other, client, other)

    def reserve(index):
        return owners[index]._reserve_historical_pacing(
            descriptor, request_signature=("BARS", index),
            what_to_show="TRADES", now=250.0,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(reserve, range(6)))
    assert outcomes.count(None) == 5
    assert outcomes.count("SAME_CONTRACT_TICK_TYPE_2_SECONDS") == 1
    assert client._historical_pacing_reservations is other._historical_pacing_reservations


def test_identical_boundary_is_shared_across_client_ids(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    other = IbkrClient("127.0.0.1", 7497, 18, 0.02, "DELAYED", True)
    monkeypatch.setattr(other, "isConnected", lambda: True)
    descriptor = contract()
    signature = ("TICKS", "same")
    assert client._reserve_historical_pacing(
        descriptor, request_signature=signature,
        what_to_show="TRADES", now=260.0,
    ) is None
    assert other._reserve_historical_pacing(
        descriptor, request_signature=signature,
        what_to_show="TRADES", now=274.999,
    ) == "IDENTICAL_15_SECONDS"
    assert other._reserve_historical_pacing(
        descriptor, request_signature=signature,
        what_to_show="TRADES", now=275.0,
    ) is None


def test_process_clock_is_sampled_inside_shared_admission_lock(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    other = IbkrClient("127.0.0.1", 7497, 18, 0.02, "DELAYED", True)
    monkeypatch.setattr(other, "isConnected", lambda: True)
    entered = threading.Event()
    release = threading.Event()
    other_done = threading.Event()

    def blocked_clock():
        entered.set()
        assert release.wait(timeout=1)
        return 100.0

    monkeypatch.setattr(client, "_historical_pacing_now", blocked_clock)
    monkeypatch.setattr(other, "_historical_pacing_now", lambda: 110.0)
    descriptor = contract()

    def reserve_other():
        try:
            return other._reserve_historical_pacing(
                descriptor, request_signature=("BARS", "other"),
                what_to_show="TRADES",
            )
        finally:
            other_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            client._reserve_historical_pacing, descriptor,
            request_signature=("BARS", "first"), what_to_show="TRADES",
        )
        assert entered.wait(timeout=1)
        second = pool.submit(reserve_other)
        try:
            assert not other_done.wait(timeout=.05)
        finally:
            release.set()
        assert first.result(timeout=1) is None
        assert second.result(timeout=1) is None
    assert [row[0] for row in client._historical_pacing_reservations] == [100.0, 110.0]


def test_bid_ask_counts_twice_for_burst_and_global_pacing(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    descriptor = contract()
    outcomes = [client._reserve_historical_pacing(
        descriptor, request_signature=("TICKS", index),
        what_to_show="BID_ASK", now=300.0,
    ) for index in range(3)]
    assert outcomes == [None, None, "SAME_CONTRACT_TICK_TYPE_2_SECONDS"]
    assert sum(row[3] for row in client._historical_pacing_reservations) == 4


def test_global_pacing_boundary_rejects_61st_and_expires_at_10_minutes(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    for index in range(60):
        descriptor = contract()
        descriptor.conId = 1000 + index
        assert client._reserve_historical_pacing(
            descriptor, request_signature=("BARS", index),
            what_to_show="TRADES", now=400.0,
        ) is None
    extra = contract()
    extra.conId = 9999
    assert client._reserve_historical_pacing(
        extra, request_signature=("BARS", 61),
        what_to_show="TRADES", now=401.0,
    ) == "GLOBAL_60_PER_10_MINUTES"
    assert client._reserve_historical_pacing(
        extra, request_signature=("BARS", 61),
        what_to_show="TRADES", now=1000.0,
    ) is None
    assert len(client._historical_pacing_reservations) == 1


def test_bid_ask_weight_is_two_at_global_limit(client, monkeypatch):
    monkeypatch.setattr(HistoricalPacingOwner, "reserve", lambda *_args, **_kwargs: None)
    for index in range(30):
        descriptor = contract()
        descriptor.conId = 2000 + index
        assert client._reserve_historical_pacing(
            descriptor, request_signature=("TICKS", index),
            what_to_show="BID_ASK", now=500.0,
        ) is None
    extra = contract()
    extra.conId = 9999
    assert sum(row[3] for row in client._historical_pacing_reservations) == 60
    assert client._reserve_historical_pacing(
        extra, request_signature=("TICKS", 31),
        what_to_show="TRADES", now=501.0,
    ) == "GLOBAL_60_PER_10_MINUTES"


def test_bar_reservations_block_tick_owner_without_sleep_or_wire(
    client, cutoff,
):
    descriptor = contract()
    now = native_module.time.monotonic()
    for index in range(5):
        assert client._reserve_historical_pacing(
            descriptor, request_signature=("BARS", index),
            what_to_show="TRADES", now=now,
        ) is None
    receipt = client.request_historical_tick_receipt(
        descriptor, end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )
    assert receipt.status == "ERROR"
    assert receipt.error_code == client.HISTORICAL_PACING_ERROR_CODE
    assert len(client._historical_pacing_reservations) == 5
    assert_clean(client)
    with pytest.raises(RuntimeError, match="TRADES_HISTORICAL_TICKS_PACING_LIMIT"):
        client.acquire_halt_resume_evidence(
            descriptor, end_at_utc=cutoff, number_of_ticks=1,
        )
    assert len(client._historical_pacing_reservations) == 5
    assert_clean(client)


def test_tick_reservations_block_bar_owner_without_sleep_or_wire(client, monkeypatch):
    descriptor = contract()
    now = native_module.time.monotonic()
    for index in range(5):
        assert client._reserve_historical_pacing(
            descriptor, request_signature=("TICKS", index),
            what_to_show="TRADES", now=now,
        ) is None
    sent = []
    monkeypatch.setattr(EClient, "reqHistoricalData", lambda *_args: sent.append(True))
    result = client.reqHistoricalData(
        descriptor, endDateTime="", durationStr="1 D", barSizeSetting="1 min",
        whatToShow="TRADES", useRTH=True, formatDate=1, keepUpToDate=False,
        chartOptions=[],
    )
    assert result.status == "PACING_LIMIT"
    assert sent == []
    assert len(client._historical_pacing_reservations) == 5


def test_distinct_nonempty_chart_options_are_not_identical(
    client, monkeypatch,
):
    sent = []

    def send(self, req_id, *_args):
        sent.append(req_id)
        self.historicalDataEnd(req_id, "", "")

    monkeypatch.setattr(EClient, "reqHistoricalData", send)
    option_a = [SimpleNamespace(tag="foo", value="one")]
    option_b = [SimpleNamespace(tag="foo", value="two")]
    first = client.reqHistoricalData(contract(), chartOptions=option_a)
    second = client.reqHistoricalData(contract(), chartOptions=option_b)
    duplicate = client.reqHistoricalData(contract(), chartOptions=option_a)
    assert first.completed and second.completed
    assert duplicate.status == "PACING_LIMIT"
    assert sent == [first.request_id, second.request_id]
    assert len(client._historical_pacing_reservations) == 2


def test_bar_wire_contract_and_options_match_frozen_pacing_identity(
    client, monkeypatch,
):
    original_contract = contract()
    original_options = [SimpleNamespace(tag="foo", value="one")]
    reserve = client._reserve_historical_pacing
    sent = []

    def reserve_then_mutate(*args, **kwargs):
        outcome = reserve(*args, **kwargs)
        original_contract.symbol = "MUTATED"
        original_contract.conId = 99
        original_options[0].value = "mutated"
        return outcome

    def send(self, req_id, frozen_contract, *_args):
        frozen_options = _args[-1]
        sent.append((frozen_contract.symbol, frozen_contract.conId,
                     [(row.tag, row.value) for row in frozen_options]))
        self.historicalDataEnd(req_id, "", "")

    monkeypatch.setattr(client, "_reserve_historical_pacing", reserve_then_mutate)
    monkeypatch.setattr(EClient, "reqHistoricalData", send)
    first = client.reqHistoricalData(original_contract, chartOptions=original_options)
    duplicate = client.reqHistoricalData(
        contract(), chartOptions=[SimpleNamespace(tag="foo", value="one")],
    )
    assert first.completed
    assert duplicate.status == "PACING_LIMIT"
    assert sent == [("TEST", 42, [("foo", "one")])]


def test_request_order_id_collision_wakes_and_retires_without_cancel(
    client, cutoff, monkeypatch,
):
    cancelled = []

    def send(self, req_id, *_args):
        self._observe_order_id(req_id)

    monkeypatch.setattr(EClient, "reqHistoricalTicks", send)
    monkeypatch.setattr(EClient, "cancelHistoricalData", lambda _self, req_id: cancelled.append(req_id))
    receipt = client.request_historical_tick_receipt(
        contract(), end_at_utc=cutoff, number_of_ticks=1,
        what_to_show="TRADES",
    )
    assert receipt.status == "ERROR" and receipt.error_code == -1
    assert client._request_id_conflicted(receipt.request_id)
    assert cancelled == []
    assert_clean(client)
