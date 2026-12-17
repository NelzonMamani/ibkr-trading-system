from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import stat
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from src.config.runtime_config import RunMode
from src.core import paper_release
from src.ibkr.position_snapshot import BrokerPositionResult
from scripts.certification import ross_paper_release_operator as release_operator
from scripts.certification import capture_ross_paper_external_inventory as inventory_capture


@pytest.mark.parametrize("case, status", [
    ("fractional", "PAPER_EXTERNAL_CANDIDATE_SAVED"),
    ("flat", "PAPER_EXTERNAL_ACCOUNT_FLAT"),
    ("working_order", "PAPER_EXTERNAL_WORKING_ORDERS_PRESENT"),
    ("changed", "PAPER_EXTERNAL_POSITIONS_CHANGED"),
    ("whole_share", "PAPER_EXTERNAL_INVENTORY_NOT_ELIGIBLE"),
    ("wrong_account", "PAPER_EXTERNAL_ACCOUNT_UNVERIFIED"),
    ("position_incomplete", "PAPER_EXTERNAL_POSITIONS_UNVERIFIED"),
    ("disconnect_unverified", "PAPER_EXTERNAL_DISCONNECT_UNVERIFIED"),
    ("mutation_attempt", "PAPER_EXTERNAL_MUTATION_AUDIT_UNVERIFIED"),
    ("account_positive", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_nonpositive", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_later_shortfall", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_future_credit", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_future_debit", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_transient_credit", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_blockers", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_unverified_cash", "PAPER_ACCOUNT_READ_ONLY"),
    ("account_changed_scope", "PAPER_EXTERNAL_POSITIONS_UNVERIFIED"),
])
def test_paper_external_inventory_cli_uses_only_scoped_reads(tmp_path, monkeypatch, capsys, case, status):
    from ibapi.client import EClient
    from ibapi.contract import Contract

    from src.adapters.brokers.ibkr.open_order_observer import AccountOpenOrderObserver
    from src.ibkr import mutation_audit, sdk_profile
    from test_account_open_order_observer import order_row

    account = "DU90001"
    account_only = case.startswith("account_")
    traces = []

    def connect(observer):
        assert (observer.host, observer.port, observer.client_id, observer.readonly_enabled) == ("127.0.0.1", 7497, 73, True)
        assert inventory_capture.os.environ["IBKR_API_WRITE_ALLOWED"] == "false"
        observer.setConnState(EClient.CONNECTED)
        observer.conn = SimpleNamespace(isConnected=lambda: True)
        observer.clientId = observer.client_id
        observer._thread = SimpleNamespace(is_alive=lambda: True)
        observer._position_transport_available = True
        observer.managedAccounts("DU90002" if case == "wrong_account" else account)
        traces.append("connect")

    def positions(observer, request_id, requested_account, model):
        assert requested_account == account and model == ""
        traces.append("positions")
        quantity = {"whole_share": "-1", "changed": "-0.8" if traces.count("positions") == 2 else "-0.9"}.get(case, "-0.9")
        if case == "account_blockers" or not account_only and case != "flat":
            for symbol, con_id, amount in [("TESTA", 11, quantity), ("TESTB", 12, "-0.1111")]:
                contract = Contract()
                contract.symbol, contract.conId, contract.secType = symbol, con_id, "STK"
                observer.positionMulti(request_id, "DU90002" if case == "position_incomplete" else account,
                                       "", contract, Decimal(amount), 3.0)
        observer.positionMultiEnd(request_id)

    def orders(observer):
        traces.append("orders")
        if case in {"working_order", "account_blockers"}:
            observer.openOrder(*order_row(account=account, client_id=999))
        observer.openOrderEnd()

    expected_positive_date = None

    def settled_usd(observer, request_id, requested_account, model, ledger_and_nlv):
        assert requested_account == account and model == "" and ledger_and_nlv is False
        traces.append("settled-cash")
        query = observer._request_context_by_req_id[request_id]["account_currency_query"]
        nonlocal expected_positive_date
        today = query["cash_as_of_date"]
        current_date = today.strftime("%Y%m%d")
        cash = "10.125" if case in {"account_positive", "account_later_shortfall"} else "-24.315"
        tag = "SettledCashByDate" if case == "account_unverified_cash" else "SettledCashByDate-S"
        schedule = f"{current_date}:{cash}"
        future = {
            "account_later_shortfall": ("0",),
            "account_future_credit": ("10",),
            "account_future_debit": ("10", "0", "11"),
            "account_transient_credit": ("10", "-1"),
        }.get(case, ())
        for index, value in enumerate(future, start=1):
            settlement_date = today + timedelta(days=index)
            schedule += f";{settlement_date:%Y%m%d}:{value}"
        if case in {"account_future_credit", "account_future_debit"}:
            expected_positive_date = (today + timedelta(days=len(future))).isoformat()
        observer.accountUpdateMulti(request_id, account, "", tag, schedule, "USD")
        observer.accountUpdateMultiEnd(request_id)

    def capital_summary(observer, request_id, group, tags):
        assert group == "All" and set(tags.split(",")) == {"NetLiquidation", "AvailableFunds", "BuyingPower"}
        traces.append("capital")
        for tag in tags.split(","):
            observer.accountSummary(request_id, account, tag, "90000", "USD")
        observer.accountSummaryEnd(request_id)
        if case == "account_changed_scope":
            observer.managedAccounts("DU90002")
            observer.managedAccounts(account)

    def disconnect(observer):
        traces.append("disconnect")
        if case != "disconnect_unverified":
            observer._thread = None
            observer.setConnState(EClient.DISCONNECTED)

    def forbidden(*args, **kwargs):
        pytest.fail("Inventory capture unexpectedly attempted broker mutation or transport")

    monkeypatch.setattr(inventory_capture.os, "environ", inventory_capture.os.environ.copy())
    monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", account)
    monkeypatch.setattr(sdk_profile, "require_supported_sdk", lambda: "10.50.2")
    monkeypatch.setattr(AccountOpenOrderObserver, "connect", connect)
    monkeypatch.setattr(AccountOpenOrderObserver, "disconnect", disconnect)
    monkeypatch.setattr(EClient, "reqPositionsMulti", positions)
    monkeypatch.setattr(EClient, "cancelPositionsMulti", lambda *_: traces.append("retire-position-query"))
    monkeypatch.setattr(EClient, "reqAllOpenOrders", orders)
    if account_only:
        monkeypatch.setattr(EClient, "reqAccountUpdatesMulti", settled_usd)
        monkeypatch.setattr(EClient, "cancelAccountUpdatesMulti", lambda *_: traces.append("retire-settled-cash"))
        monkeypatch.setattr(EClient, "reqAccountSummary", capital_summary)
        monkeypatch.setattr(EClient, "cancelAccountSummary", lambda *_: traces.append("retire-capital"))
        monkeypatch.chdir(tmp_path)
        (tmp_path / inventory_capture.CANDIDATE_NAME).write_text("leave this candidate untouched", encoding="utf-8")
    for name in ("connect", "placeOrder", "cancelOrder", "reqGlobalCancel"):
        monkeypatch.setattr(EClient, name, forbidden)
    if case == "mutation_attempt":
        monkeypatch.setattr(mutation_audit, "snapshot", lambda: {"place": 1, "modify": 0, "cancel": 0})

    complete = case in {"fractional", "flat", "account_positive", "account_nonpositive", "account_blockers"}
    scheduled = case in {"account_later_shortfall", "account_future_credit", "account_future_debit", "account_transient_credit"}
    complete = complete or scheduled
    args = ["--account-only"] if account_only else ["--private-dir", str(tmp_path)]
    previous_umask = os.umask(0o022) if os.name == "posix" else None
    try:
        assert inventory_capture.main(args) == (0 if complete else 2)
    finally:
        if previous_umask is not None:
            os.umask(previous_umask)
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert report["status"] == status
    assert not output.err and all(secret not in output.out for secret in (
        account, "TESTA", "-0.1111", "10.125", "-24.315", "90000", str(tmp_path),
    ))
    assert traces[0] == "connect" and traces[-1] == "disconnect"
    path = tmp_path / inventory_capture.CANDIDATE_NAME
    assert not (tmp_path / "external-positions.json").exists()
    if account_only:
        assert path.read_text(encoding="utf-8") == "leave this candidate untouched"
        assert list(tmp_path.iterdir()) == [path]
        if case != "account_changed_scope":
            capital_reads = [] if case == "account_unverified_cash" else ["capital", "retire-capital"]
            assert traces == [
                "connect", "positions", "retire-position-query", "orders", "settled-cash", "retire-settled-cash",
                *capital_reads, "positions", "retire-position-query", "disconnect",
            ]
            observed = datetime.fromisoformat(report["observed_at_utc"])
            assert observed.tzinfo == timezone.utc
            assert report["positions"] == (2 if case == "account_blockers" else 0)
            assert report["open_orders"] == (1 if case == "account_blockers" else 0)
            assert report["settled_usd_state"] == {
                "account_positive": "POSITIVE", "account_unverified_cash": "UNVERIFIED",
            }.get(case, "NONPOSITIVE")
            assert report.get("settled_usd_block_basis") == (
                "FUTURE_DEBIT" if case == "account_later_shortfall" else
                None if case in {"account_positive", "account_unverified_cash"} else "AS_OF_DATE"
            )
            assert report["blocked_checks"] == {
                "account_positive": [],
                "account_nonpositive": ["PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT"],
                "account_blockers": ["PAPER_RELEASE_START_NOT_FLAT", "PAPER_RELEASE_ACCOUNT_ORDERS_PRESENT",
                                     "PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT"],
                "account_unverified_cash": ["PAPER_CAPITAL_SETTLED_CASH_UNAVAILABLE"],
            }["account_nonpositive" if scheduled else case]
            assert report.get("projected_positive_usd_date") == expected_positive_date
            assert ("projected_positive_usd_date" in report) == (expected_positive_date is not None)
        assert report["paper_ready"] is False
    elif case == "fractional":
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert traces == ["connect", "positions", "retire-position-query", "orders", "positions",
                          "retire-position-query", "disconnect"]
        assert paper_release.ExternalPaperInventory.load(path, expected_account=account).quantities == (
            (11, Decimal("-0.9")), (12, Decimal("-0.1111")))
    else:
        assert not path.exists()


def test_paper_external_inventory_cli_keeps_existing_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", "DU90001")
    monkeypatch.setattr(inventory_capture, "_capture", lambda *_: pytest.fail("An existing candidate triggered a query"))
    path = tmp_path / inventory_capture.CANDIDATE_NAME
    path.write_bytes(b"private review in progress\n")
    assert inventory_capture.main(["--private-dir", str(tmp_path)]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "PAPER_EXTERNAL_CANDIDATE_EXISTS"
    assert path.read_bytes() == b"private review in progress\n"


def _create_private_state(state):
    state.mkdir()
    with closing(sqlite3.connect(state / "ibkr_system.db")) as db:
        db.execute("CREATE TABLE fixture (value INTEGER)")
    (state / "order-id.json").write_text('{"last_reserved_order_id":361}', encoding="utf-8")
    (state / "submission-guard.json").write_text('{"submitted_count":0,"client_order_ids":[]}', encoding="utf-8")


@pytest.mark.parametrize("guard", [{"submitted_count": 2}, {"client_order_ids": ["prior-order"]}])
def test_state_check_preserves_existing_wal_database_and_legacy_guard(tmp_path, guard):
    state = tmp_path / "private-state"
    _create_private_state(state)
    with closing(sqlite3.connect(state / "ibkr_system.db")) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    (state / "order-id.json").write_text('{"last_reserved_order_id":"361"}', encoding="utf-8")
    (state / "submission-guard.json").write_text(json.dumps(guard), encoding="utf-8")
    before = {path.name: path.read_bytes() for path in state.iterdir()}
    assert not any(name.endswith(("-shm", "-wal")) for name in before)

    release_operator._require_state_files(state)

    assert {path.name: path.read_bytes() for path in state.iterdir()} == before


@pytest.mark.parametrize("filename,contents,reason", [
    pytest.param("ibkr_system.db", lambda data: data[:-1],
                 "PAPER_RELEASE_STATE_DATABASE_FORMAT_INVALID", id="db-partial"),
    pytest.param("ibkr_system.db", lambda data: data[:len(data) // 2],
                 "PAPER_RELEASE_STATE_DATABASE_FORMAT_INVALID", id="db-whole"),
    pytest.param("ibkr_system.db", lambda data: data[:21] + b"\x00" + data[22:],
                 "PAPER_RELEASE_STATE_DATABASE_FORMAT_INVALID", id="db-payload"),
    ("ibkr_system.db", b"", "PAPER_RELEASE_STATE_DATABASE_FORMAT_INVALID"),
    ("ibkr_system.db", b"SQLite format 3\x00", "PAPER_RELEASE_STATE_DATABASE_FORMAT_INVALID"),
    ("order-id.json", b"", "PAPER_RELEASE_ORDER_ID_STATE_INVALID"),
    ("order-id.json", b'{"last_reserved_order_id":true}', "PAPER_RELEASE_ORDER_ID_STATE_INVALID"),
    pytest.param("order-id.json", b'{"last_reserved_order_id":2147483647}',
                 "PAPER_RELEASE_ORDER_ID_STATE_INVALID", id="order-id-exhausted"),
    pytest.param("order-id.json", b'{"last_reserved_order_id":"2147483648"}',
                 "PAPER_RELEASE_ORDER_ID_STATE_INVALID", id="order-id-out-of-range"),
    ("submission-guard.json", b"{}", "PAPER_RELEASE_SUBMISSION_GUARD_STATE_INVALID"),
    ("submission-guard.json", b'{"client_order_ids":[null]}', "PAPER_RELEASE_SUBMISSION_GUARD_STATE_INVALID"),
    ("submission-guard.json", b'{"submitted_count":1,"submitted_count":0}',
     "PAPER_RELEASE_SUBMISSION_GUARD_STATE_INVALID"),
])
def test_invalid_private_state_blocks_checks_and_runtime_before_broker_import(
        tmp_path, monkeypatch, capsys, filename, contents, reason):
    from hashlib import sha256
    import socket

    state = tmp_path / "private-state"
    _create_private_state(state)
    if callable(contents):
        contents = contents((state / filename).read_bytes())
    (state / filename).write_bytes(contents)
    before = {path.name: path.read_bytes() for path in state.iterdir()}
    calendar = tmp_path / "calendar.json"
    calendar.write_text('{"coverage":{},"holidays":"","half_days":"","early_close":"13:00"}', encoding="utf-8")
    checksum = sha256(calendar.read_bytes()).hexdigest()

    def forbidden(*args, **kwargs):
        pytest.fail("Paper input validation tried to connect")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(release_operator, "runtime_inventory", lambda **_: {"completed": True, "runtimes": []})
    monkeypatch.setattr(release_operator, "_verified_sdk", lambda: "10.50.2")
    monkeypatch.setitem(sys.modules, "src.main", None)
    monkeypatch.setattr(sys, "argv", ["operator", "--check-only", "--state", str(state)])
    assert release_operator.cli() == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["checks"]["state_files"] == reason
    assert output.err == "" and str(state) not in output.out
    assert release_operator.run(state, tmp_path, calendar, checksum) == (reason, 2)
    assert {path.name: path.read_bytes() for path in state.iterdir()} == before


@pytest.mark.parametrize("change", ["verified", "arguments", "exe", "image", "reused", "exited", "unavailable"])
def test_windows_venv_redirector_requires_its_own_live_process(monkeypatch, change):
    venv = r"C:\sdk\venv\Scripts\python.exe"
    base = r"C:\Python\python.exe"
    args = ["-I", "-B", "ross_paper_release_operator.py", "--check-only"]
    child = {"pid": 42, "parent_pid": 41, "creation_token": "windows-filetime:20", "argv": [base, *args]}
    parent = {"pid": 41, "creation_token": "windows-filetime:10", "argv": [venv, *args]}
    if change == "arguments":
        parent["argv"] = [venv, *args[:-1]]
    if change == "exe":
        parent["argv"][0] = base
    if change == "reused":
        parent["creation_token"] = "windows-filetime:21"

    def read_identity(pid):
        if change == "unavailable":
            raise OSError
        return {41: parent, 42: child}[pid]

    closed = []
    handle = SimpleNamespace(pid=41, image_path=lambda: base if change == "image" else venv,
                             poll=lambda: 1 if change == "exited" else None,
                             close=lambda: closed.append(41))

    def open_handle(pid, token):
        assert pid == 41 and token == parent["creation_token"]
        return handle

    monkeypatch.setattr(release_operator, "read_process_identity", read_identity)
    monkeypatch.setattr(release_operator, "WindowsProcessHandle", open_handle)
    with ExitStack() as stack:
        result = release_operator._verified_windows_venv_redirector(stack, 42, venv, base)
        assert result is (handle if change == "verified" else None)
        assert not closed
    assert closed == ([41] if change in {"verified", "image", "exited"} else [])


class Client:
    client_id = 7
    _position_connection_epoch = 1
    _managed_accounts = ["DU100"]

    def __init__(self):
        self.rows = ()
        self.orders = []
        self.callback = None

    def is_connected(self):
        return True

    def register_reconciliation_callback(self, callback):
        self.callback = callback

    def position_snapshot(self):
        scope = (self.client_id, self._position_connection_epoch,
                 getattr(self, "_managed_accounts_generation", 0))
        return BrokerPositionResult(self.rows, "COMPLETE", "DU100", datetime.now(timezone.utc), scope)

    def openOrders(self, *, require_complete):
        assert require_complete
        return self.orders


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setattr(paper_release, "covered_opening_window",
                        lambda now: SimpleNamespace(phase="RTH_OPEN"))
    return SimpleNamespace(startup_recovery_complete=lambda: True,
                           _failsafe_block_new_entries=False, _native_quarantined=False)


@pytest.fixture
def clean_account_observer(monkeypatch):
    def observe(gate, client):
        return SimpleNamespace(rows=(), completed_at=datetime.now(timezone.utc))

    monkeypatch.setattr(paper_release.PaperRelease, "observe_account_orders", observe)


def test_release_default_and_attestation(monkeypatch):
    monkeypatch.delenv("ROSS_PAPER_RELEASE_ENABLED", raising=False)
    assert paper_release.PaperRelease.from_environment(RunMode.READ_ONLY, False, []) is None
    monkeypatch.setenv("ROSS_PAPER_RELEASE_ENABLED", "1")
    monkeypatch.delenv("ROSS_PAPER_EXCLUSIVE_START_ATTESTED", raising=False)
    monkeypatch.setattr(paper_release, "get_config", lambda key: "MICRO")
    monkeypatch.setattr(paper_release, "get_force_clean_start", lambda: False)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_OPERATOR_ATTESTATION_REQUIRED"):
        paper_release.PaperRelease.from_environment(RunMode.PAPER, True, ["ross_momentum"])
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_REQUIRES_PAPER_MICRO_ROSS"):
        paper_release.PaperRelease.from_environment(RunMode.READ_ONLY, False, ["ross_momentum"])


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_release_fee_ceiling_requires_applicable_private_broker_receipt(tmp_path, encoding):
    from hashlib import sha256
    import json
    from decimal import Decimal

    from src.core.capital_management_authority import PaperEntryFeeCeiling

    stamp = datetime.fromisoformat("2026-11-23T14:35:00+00:00")
    path = tmp_path / "entry-fee-ceiling.json"
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED"):
        PaperEntryFeeCeiling.load(path, expected_account="DU123", now=stamp)
    receipt = {
        "schema": "IBKR_CONFIRMED_USD_ENTRY_FEE_CEILING_V1",
        "account": "DU123", "currency": "USD", "security_type": "STK", "exchange": "SMART",
        "side": "BUY", "quantity": 1, "max_limit_price": "20", "max_fee": "0",
        "valid_until_utc": "2026-11-23T15:00:00Z", "broker_reference": "inert receipt",
    }
    path.write_text(json.dumps(receipt) + "\r\n", encoding=encoding, newline="")
    ceiling = PaperEntryFeeCeiling.load(path, expected_account="DU123", now=stamp)
    assert ceiling.max_fee == Decimal("0")
    assert ceiling.receipt_sha256 == sha256(path.read_bytes()).hexdigest()
    ceiling.require_rth_close(ceiling.valid_until_utc - timedelta(seconds=1))
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_BEFORE_SESSION_CLOSE"):
        ceiling.require_rth_close(ceiling.valid_until_utc)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_WRONG_ACCOUNT"):
        PaperEntryFeeCeiling.load(path, expected_account="DU456", now=stamp)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_EXPIRED"):
        PaperEntryFeeCeiling.load(path, expected_account="DU123",
                                  now=datetime.fromisoformat("2026-11-23T15:00:00+00:00"))
    receipt.pop("max_fee")
    path.write_text(json.dumps(receipt), encoding=encoding)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_INVALID"):
        PaperEntryFeeCeiling.load(path, expected_account="DU123", now=stamp)


@pytest.mark.parametrize("account", [None, "", "U123", "DUK"])
def test_release_fee_receipt_refuses_a_matching_non_paper_account(tmp_path, account):
    from src.core.capital_management_authority import PaperEntryFeeCeiling

    path = tmp_path / "entry-fee-ceiling.json"
    path.write_text(json.dumps(_fee_ceiling_record(account)), encoding="utf-8")

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_INVALID"):
        PaperEntryFeeCeiling.load(path, expected_account=account,
                                  now=datetime.fromisoformat("2026-11-25T11:00:00+00:00"))


def _fee_ceiling_record(account, *, valid_until="2026-11-30T22:00:00Z"):
    return {
        "schema": "IBKR_CONFIRMED_USD_ENTRY_FEE_CEILING_V1", "account": account,
        "currency": "USD", "security_type": "STK", "exchange": "SMART", "side": "BUY",
        "quantity": 1, "max_limit_price": "20", "max_fee": "0.35",
        "valid_until_utc": valid_until, "broker_reference": "private test fixture",
    }


@pytest.mark.parametrize("quantity", [1, 0.125])
def test_legacy_positions_latch_refusal(engine, quantity):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    client.rows = (SimpleNamespace(account="DU100", symbol="XYZ", position=quantity),)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_START_NOT_FLAT"):
        gate.check_start(client, engine, datetime.now(timezone.utc))
    client.rows = ()
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_START_NOT_FLAT"):
        gate.check_start(client, engine, datetime.now(timezone.utc))


@pytest.mark.parametrize("boundary", ["startup", "entry"])
def test_flat_paper_refuses_an_order_from_another_client(engine, monkeypatch, boundary):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    foreign_order = SimpleNamespace(client_id=18)
    monkeypatch.setattr(gate, "observe_account_orders", lambda _: SimpleNamespace(
        rows=(foreign_order,), completed_at=datetime.now(timezone.utc)))

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ACCOUNT_ORDERS_PRESENT"):
        if boundary == "startup":
            gate.check_start(client, engine, datetime.now(timezone.utc), require_recovery=False)
        else:
            request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None, quantity=1,
                                      limit_price=10.25, stop_loss_price=10, take_profit_price=None)
            order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
            gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                           datetime.now(timezone.utc), engine)

    assert not client.orders and not gate.attempted


@pytest.mark.parametrize("scope_identity", [None, (8, 1, 0), (7, 2, 0), (7, 1, 1)], ids=[
    "missing", "foreign-client", "foreign-connection", "foreign-account-generation",
])
def test_flat_paper_requires_position_receipt_from_current_scope(
        engine, clean_account_observer, monkeypatch, scope_identity):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    monkeypatch.setattr(client, "position_snapshot", lambda: BrokerPositionResult(
        (), "COMPLETE", "DU100", datetime.now(timezone.utc), scope_identity))
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None, quantity=1,
                              limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE"):
        gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                       datetime.now(timezone.utc), engine)
    assert not gate.attempted


def test_flat_paper_position_receipt_can_expire_during_current_client_orders(engine, monkeypatch):
    from src.execution import position_truth

    gate = paper_release.PaperRelease("DU100")
    client = Client()
    now = datetime.now(timezone.utc)
    clock = SimpleNamespace(now=lambda _: now)
    monkeypatch.setattr(paper_release, "datetime", clock)
    monkeypatch.setattr(position_truth, "datetime", clock)
    monkeypatch.setattr(client, "position_snapshot", lambda: BrokerPositionResult(
        (), "COMPLETE", "DU100", now, (7, 1, 0)))

    def slow_open_orders(*, require_complete):
        nonlocal now
        assert require_complete
        now += timedelta(seconds=paper_release.get_ibkr_snapshot_max_age_seconds() + 1)
        return []

    monkeypatch.setattr(client, "openOrders", slow_open_orders)

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE"):
        gate.check_start(client, engine, now)
    assert not gate.attempted


@pytest.fixture
def external_release(tmp_path, monkeypatch):
    path = tmp_path / "external-positions.json"
    path.write_text(json.dumps({"schema": "ROSS_PAPER_EXTERNAL_FRACTIONS_V1", "account": "DU100",
        "positions": [{"con_id": 11, "quantity": "-0.9"}, {"con_id": 12, "quantity": "-0.1111"}]}),
        encoding="utf-8")
    baseline = paper_release.ExternalPaperInventory.load(path, expected_account="DU100")
    gate = paper_release.PaperRelease("DU100", external_inventory=baseline)
    client = Client()
    client.rows = tuple(SimpleNamespace(account="DU100", symbol=symbol, position=quantity,
        contract=SimpleNamespace(conId=con_id)) for symbol, (con_id, quantity) in
        zip(("ONE", "TWO"), baseline.quantities))
    monkeypatch.setattr(client, "position_snapshot", lambda: BrokerPositionResult(
        client.rows, "COMPLETE", "DU100", datetime.now(timezone.utc), (7, 1, 0)))
    order_queries = []

    def account_orders(client):
        order_queries.append(client)
        return SimpleNamespace(rows=tuple(client.orders), completed_at=datetime.now(timezone.utc))

    monkeypatch.setattr(gate, "observe_account_orders", account_orders)
    return gate, client, order_queries, path


@pytest.mark.parametrize("change, reason", [
    ("missing", "EXTERNAL_INVENTORY_MISMATCH"),
    ("quantity", "EXTERNAL_INVENTORY_MISMATCH"),
    ("extra", "EXTERNAL_INVENTORY_MISMATCH"),
    ("orders", "ACCOUNT_ORDERS_PRESENT"),
])
def test_external_paper_start_requires_exact_inventory_and_all_orders_empty(engine, external_release, change, reason):
    gate, client, queries, _ = external_release
    if change == "missing":
        client.rows = client.rows[1:]
    elif change == "quantity":
        client.rows[0].position = Decimal("-0.9000001")
    elif change == "extra":
        client.rows += (SimpleNamespace(account="DU100", symbol="NEW", position=1,
            contract=SimpleNamespace(conId=42)),)
    else:
        client.orders.append(object())
    with pytest.raises(RuntimeError, match=f"PAPER_RELEASE_{reason}"):
        gate.check_start(client, engine, datetime.now(timezone.utc), require_recovery=False)
    assert queries == [client] and not gate.attempted


def test_external_paper_uses_native_contract_id_and_rechecks_callbacks(engine, external_release):
    gate, client, queries, _ = external_release
    positions = gate.check_start(client, engine, datetime.now(timezone.utc), require_recovery=False)
    assert set(positions) == {"ONE", "TWO"}
    managed, matches = gate.external_inventory.partition(positions)
    assert matches and not managed
    assert tuple(Decimal(str(row.quantity)) for row in positions.values()) == (Decimal("-0.9"), Decimal("-0.1111"))
    event = dict(event_type="position", account="DU100", contract=SimpleNamespace(conId=11))
    client.callback({**event, "position": Decimal("-0.900")})
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_CONTRACT_OCCUPIED"):
        gate.authorize(request, client, SimpleNamespace(secType="STK", conId=11, symbol="RENAMED"),
                       order, datetime.now(timezone.utc), engine)
    consume = gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"),
                             order, datetime.now(timezone.utc), engine)
    client.callback({**event, "position": Decimal("0")})
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_UNEXPECTED_ACTIVITY"):
        consume()
    assert queries == [client, client, client] and not gate.attempted


def test_external_paper_inventory_is_private_and_exact_account_only(external_release):
    _, _, _, path = external_release
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_EXTERNAL_INVENTORY_WRONG_ACCOUNT"):
        paper_release.ExternalPaperInventory.load(path, expected_account="DU101")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    for quantity in (0.9, "1", "-1.9", "-0.0", "nan"):
        receipt["positions"][0]["quantity"] = quantity
        path.write_text(json.dumps(receipt), encoding="utf-8")
        with pytest.raises(RuntimeError, match="PAPER_RELEASE_EXTERNAL_INVENTORY_INVALID"):
            paper_release.ExternalPaperInventory.load(path, expected_account="DU100")


@pytest.mark.parametrize("boundary", ["terminal-approval", "disconnect"])
def test_flat_paper_shutdown_requires_fresh_positions(engine, monkeypatch, boundary):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    positions = gate.check_start(client, engine, datetime.now(timezone.utc))
    gate.attempted = True
    fresh = positions.completed_at
    expired = fresh + timedelta(seconds=paper_release.get_ibkr_snapshot_max_age_seconds() + 1)
    now = fresh if boundary == "disconnect" else expired
    monkeypatch.setattr(paper_release, "datetime", SimpleNamespace(now=lambda _: now))

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE"):
        finalize = gate.shutdown_inventory_guard(client, positions, matches=True, revision=gate.position_revision)
        now = expired
        if finalize is not None:
            finalize()


@pytest.mark.parametrize("con_id,quantity,expected", [
    (72, 1, False), (72, Decimal("-0.4"), False), (71, 2, False),
    (71, 1, False), (71, 0, True), (72, 0, True),
])
def test_exclusive_shutdown_rechecks_position_callbacks_before_disconnect(engine, con_id, quantity, expected):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    positions = gate.check_start(client, engine, datetime.now(timezone.utc))
    gate._entry_con_id = 71
    gate.attempted = True
    revision = gate.position_revision
    finalize = gate.shutdown_inventory_guard(client, positions, matches=True, revision=revision)
    client.callback(dict(event_type="position", account="DU100", contract=SimpleNamespace(conId=con_id),
                         position=quantity))
    if expected:
        finalize()
    else:
        with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE"):
            finalize()
        with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE"):
            gate.shutdown_inventory_guard(client, positions, matches=True, revision=revision)


def test_exclusive_protected_share_requires_new_snapshot_after_flat_callback(engine):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    positions = gate.check_start(client, engine, datetime.now(timezone.utc))
    positions["OWNED"] = SimpleNamespace(con_id=71, quantity=1)
    gate._entry_con_id = 71
    gate.attempted = True
    event = dict(event_type="position", account="DU100", contract=SimpleNamespace(conId=71))
    finalize = gate.shutdown_inventory_guard(client, positions, matches=True, revision=gate.position_revision)
    client.callback({**event, "position": 1})
    finalize()
    client.callback({**event, "position": 0})
    client.callback({**event, "position": 1})
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE"):
        finalize()
    revision = gate.position_revision
    from src.execution.position_truth import collect_broker_position_snapshot, PositionTruthConfig
    fresh = collect_broker_position_snapshot(client, as_of=datetime.now(timezone.utc),
        config=PositionTruthConfig(broker_required=True, run_mode=RunMode.PAPER))
    assert not fresh and fresh.status == "COMPLETE"
    gate.shutdown_inventory_guard(client, fresh, matches=True, revision=revision)()


def test_external_paper_shutdown_refuses_residual_drift_or_foreign_order(engine, external_release):
    gate, client, _, _ = external_release
    original = gate.check_start(client, engine, datetime.now(timezone.utc))
    positions, matches = gate.external_inventory.partition(original)
    gate.attempted = True
    finalize = gate.shutdown_inventory_guard(client, positions, matches, gate.position_revision)
    finalize()
    client.orders.append(object())
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_ACCOUNT_ORDERS_CONFLICT"):
        gate.shutdown_inventory_guard(client, positions, matches, gate.position_revision)
    client.callback(dict(event_type="position", account="DU100", contract=SimpleNamespace(conId=11), position=0))
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_EXTERNAL_INVENTORY_UNCERTAIN"):
        finalize()
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_EXTERNAL_INVENTORY_MISMATCH"):
        gate.shutdown_inventory_guard(client, positions, matches, gate.position_revision)


@pytest.mark.parametrize(("owned_perm_id", "observed_perm_id", "filled", "remaining", "ready"), [
    (770001, 770001, None, None, True),
    (770001, 770002, None, None, False),
    (770001, 0, None, None, False),
    (None, 770001, None, None, False),
    (0, 0, None, None, False),
    (770001, 770001, Decimal(0), Decimal(1), True),
    (770001, 770001, Decimal(1), Decimal(0), False),
    (770001, 770001, Decimal("0.25"), Decimal("0.75"), False),
    (770001, 770001, Decimal(0), None, False),
    (770001, 770001, None, Decimal(1), False),
    (770001, 770001, False, True, False),
    (770001, 770001, Decimal("sNaN"), Decimal(1), False),
    (770001, 770001, Decimal(0), Decimal("Infinity"), False),
])
def test_external_paper_shutdown_binds_observed_stop_permanent_id(
        engine, external_release, monkeypatch, owned_perm_id, observed_perm_id, filled, remaining, ready):
    from src.ibkr.open_order_snapshot import BrokerOpenOrderRow

    gate, client, _, _ = external_release
    positions, matches = gate.external_inventory.partition(
        gate.check_start(client, engine, datetime.now(timezone.utc)))
    gate.attempted = True
    observed_stop = BrokerOpenOrderRow(
        account="DU100", con_id=99, symbol="CLEAN", order_id=81, client_id=client.client_id,
        perm_id=observed_perm_id, parent_id=80, order_ref="ross-one-share", action="SELL",
        order_type="STP", status="Submitted", total_quantity=Decimal(1), stop_price=Decimal("9.75"),
        filled_quantity=filled, remaining_quantity=remaining,
    )
    metadata = dict(client_id=client.client_id, con_id=99, order_ref="ross-one-share",
                    native_quantity=Decimal(1), stop_price=Decimal("9.75"))
    if owned_perm_id is not None:
        metadata["perm_id"] = owned_perm_id
    owned_stop = SimpleNamespace(order_id=81, parent_order_id=80, status="Submitted", metadata=metadata)
    monkeypatch.setattr(gate, "observe_account_orders", lambda _: SimpleNamespace(
        rows=(observed_stop,), completed_at=datetime.now(timezone.utc)))

    if ready:
        finalize = gate.shutdown_inventory_guard(client, positions, matches, gate.position_revision,
                                                 owned_stop=owned_stop)
        finalize()
    else:
        with pytest.raises(RuntimeError, match="PAPER_RELEASE_SHUTDOWN_ACCOUNT_ORDERS_CONFLICT"):
            gate.shutdown_inventory_guard(client, positions, matches, gate.position_revision, owned_stop=owned_stop)


@pytest.mark.parametrize(("change", "reason"), [
    (lambda client: setattr(client, "_position_connection_epoch", 2), "NATIVE_SCOPE_CHANGED"),
    (lambda client: client.callback({"event_type": "openOrder"}), "UNEXPECTED_ACTIVITY"),
    (lambda client: client.orders.append(object()), "CURRENT_CLIENT_ORDERS_PRESENT"),
])
def test_final_check_refuses_observed_change(engine, change, reason):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    gate.check_start(client, engine, datetime.now(timezone.utc))
    change(client)
    with pytest.raises(RuntimeError, match=f"PAPER_RELEASE_{reason}"):
        gate.check_start(client, engine, datetime.now(timezone.utc))


def test_final_boundary_consumes_only_one_attempt(engine, clean_account_observer):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    contract = SimpleNamespace(secType="STK", conId=99, symbol="CLEAN")
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    consume = gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)
    assert not gate.attempted
    consume()
    assert gate.attempted
    client.callback({"event_type": "position", "position": 1})
    assert gate.rejection is None
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_ATTEMPT_USED"):
        gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)


def test_unexpected_activity_between_prepare_and_wire_blocks_entry(engine, clean_account_observer):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    consume = gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                             datetime.now(timezone.utc), engine)
    client.callback({"event_type": "openOrder"})
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_UNEXPECTED_ACTIVITY"):
        consume()
    assert not gate.attempted


def test_flat_paper_requires_fresh_account_orders_at_dispatch(engine, clean_account_observer, monkeypatch):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    consume = gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order,
                             datetime.now(timezone.utc), engine)
    future = datetime.now(timezone.utc) + timedelta(
        seconds=paper_release.get_ibkr_snapshot_max_age_seconds() + 1)
    monkeypatch.setattr(paper_release, "datetime", SimpleNamespace(now=lambda _: future))
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ALL_ORDERS_UNAVAILABLE"):
        consume()
    assert not gate.attempted


def test_flat_paper_requires_fresh_position_receipt_at_dispatch(engine, monkeypatch):
    from src.execution import position_truth

    gate = paper_release.PaperRelease("DU100")
    client = Client()
    now = datetime.now(timezone.utc)
    clock = SimpleNamespace(now=lambda _: now)
    monkeypatch.setattr(paper_release, "datetime", clock)
    monkeypatch.setattr(position_truth, "datetime", clock)
    max_age = paper_release.get_ibkr_snapshot_max_age_seconds()
    monkeypatch.setattr(gate, "observe_account_orders",
                        lambda _: SimpleNamespace(rows=(), completed_at=now))
    # The position source remains admissible at preparation and expires first.
    monkeypatch.setattr(client, "position_snapshot", lambda: BrokerPositionResult(
        (), "COMPLETE", "DU100", now - timedelta(seconds=max_age), (7, 1, 0)))
    request = SimpleNamespace(setup_family_id="ABCD", relationship_context=None,
                              quantity=1, limit_price=10.25, stop_loss_price=10, take_profit_price=None)
    order = SimpleNamespace(totalQuantity=1, action="BUY", account="DU100",
                            orderType="LMT", lmtPrice=10.25)
    consume = gate.authorize(request, client, SimpleNamespace(secType="STK", conId=99, symbol="CLEAN"), order, now, engine)
    now += timedelta(seconds=1)

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE"):
        consume()
    assert not gate.attempted


def test_exclusive_start_does_not_enter_generic_adoption_or_repair(engine, clean_account_observer):
    from src.core.active_trade_registry import ActiveTradeRegistry
    from src.execution.startup_recovery_authority import StartupRecoveryAuthority

    def forbidden(*args, **kwargs):
        pytest.fail("clean profile called generic startup adoption or repair")

    client = Client()
    client.rows = (SimpleNamespace(account="DU100", symbol="XYZ", position=0.125),)
    gate = paper_release.PaperRelease("DU100")
    authority = StartupRecoveryAuthority(
        run_mode="PAPER", provider=SimpleNamespace(
            get_positions=forbidden, get_open_orders=forbidden),
        post_fill_lifecycle=SimpleNamespace(startup_safe_state=forbidden, reconcile_orders=forbidden),
        trade_registry=ActiveTradeRegistry(),
        clean_start_check=lambda: gate.check_start(
            client, engine, datetime.now(timezone.utc), require_recovery=False))
    result = authority.run()
    assert not result.complete and result.reason == "PAPER_RELEASE_START_NOT_FLAT"


@pytest.mark.parametrize("absent,expected", [
    ("volume", "PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED"),
    ("fees", "PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED"),
])
def test_laptop_preflight_refuses_missing_private_evidence(tmp_path, monkeypatch, absent, expected):
    from hashlib import sha256
    import json

    from scripts.certification import ross_paper_release_operator as operator

    monkeypatch.setattr(operator, "runtime_inventory", lambda **_: {"completed": True, "runtimes": []})
    state = tmp_path / "state"
    _create_private_state(state)
    calendar = tmp_path / "calendar.json"
    calendar.write_text(json.dumps({
        "coverage": {}, "holidays": "", "half_days": "", "early_close": "13:00",
    }), encoding="utf-8")
    witness = tmp_path / "calibration-for-this-session.json"
    if absent != "volume":
        witness.touch()
    if absent != "fees":
        (state / "entry-fee-ceiling.json").touch()

    assert operator.run(state, tmp_path, calendar, sha256(calendar.read_bytes()).hexdigest(),
                        witness) == (expected, 2)


@pytest.mark.parametrize("payload", [
    b'{"coverage":{},"holidays":"","holidays":"2026-11-26","half_days":"","early_close":"13:00"}',
    b'{"coverage":{"schema":"old","schema":"new"},"holidays":"","half_days":"","early_close":"13:00"}',
    b'{"coverage":[],"holidays":"","half_days":"","early_close":"13:00"}',
    b'{"coverage":{},"holidays":["2026-11-26"],"half_days":"","early_close":"13:00"}',
    b'{"coverage":{},"holidays":"","half_days":null,"early_close":"13:00"}',
    b'{"coverage":{},"holidays":"","half_days":"","early_close":1300}',
    b'{"coverage":{},"holidays":"2026-11-31","half_days":"","early_close":"13:00"}',
    b'{"coverage":{},"holidays":"","half_days":"2026-11-00","early_close":"13:00"}',
    b'{"coverage":{},"holidays":"","half_days":"","early_close":"24:00"}',
    b'{"coverage":{},"holidays":"","half_days":"","early_close":""}',
])
def test_reviewed_calendar_refuses_invalid_members_before_runtime(tmp_path, monkeypatch, payload):
    from hashlib import sha256

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid calendar reached the next preflight stage")

    calendar = tmp_path / "calendar.json"
    calendar.write_bytes(payload)
    digest = sha256(payload).hexdigest()
    monkeypatch.setattr(release_operator, "runtime_inventory",
                        lambda **_: {"completed": True, "runtimes": []})
    monkeypatch.setattr(release_operator, "_require_state_files", unexpected)

    assert release_operator.run(None, tmp_path, calendar, digest) == (
        "PAPER_RELEASE_CALENDAR_FORMAT_INVALID", 2)
    assert calendar.read_bytes() == payload

    # Check-only may diagnose other inputs but must not pass this calendar to
    # the planner or include a private value in its fixed status.
    monkeypatch.setattr(release_operator, "_require_state_files", lambda _: None)
    monkeypatch.setattr(release_operator, "_verified_sdk", lambda: "10.50.2")
    current_time = datetime(2026, 11, 25, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(release_operator, "datetime", SimpleNamespace(
        now=lambda _: current_time, fromisoformat=datetime.fromisoformat))
    monkeypatch.setattr(release_operator, "_plan_opening_envelope", unexpected)
    report = release_operator._check_only(None, calendar, digest, None, "2026-11-25T14:38:00+00:00")
    assert report["checks"]["calendar"] == "PAPER_RELEASE_CALENDAR_FORMAT_INVALID"
    assert report["checks"]["opening_envelope"] == "PAPER_RELEASE_REVIEWED_CALENDAR_REQUIRED"
    assert report["blocked_checks"] and report["paper_ready"] is False


@pytest.mark.parametrize("installed,captured,accepted", [
    ("10.50.2", "10.50.2", True),
    ("9.81.1.post1", "9.81.1.post1", True),
    ("9.81.1.post1", "10.50.2", False),
    ("10.50.2", "9.81.1.post1", False),
    ("10.50.2", None, False),
])
def test_laptop_preflight_binds_execution_sdk_to_volume_witness(monkeypatch, installed, captured, accepted):
    from scripts.certification import ross_paper_release_operator as operator
    from src.ibkr import sdk_profile

    monkeypatch.setattr(sdk_profile, "require_supported_sdk", lambda: installed)
    calibration = {"sdk_distribution": captured}
    if accepted:
        operator.require_calibrated_sdk(calibration)
    else:
        with pytest.raises(RuntimeError, match="PAPER_RELEASE_VOLUME_SDK_MISMATCH"):
            operator.require_calibrated_sdk(calibration)


def test_laptop_preflight_rejects_unattested_sdk_before_broker_import(monkeypatch):
    from scripts.certification import ross_paper_release_operator as operator
    from src.ibkr import sdk_profile

    def unverified():
        raise RuntimeError("IBKR_SDK_PROFILE_UNVERIFIED")

    monkeypatch.setattr(sdk_profile, "require_supported_sdk", unverified)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_SDK_PROFILE_UNVERIFIED"):
        operator.require_calibrated_sdk({"sdk_distribution": "10.50.2"})


def _volume_witness_record():
    captured_at = "2026-11-25T10:59:59+00:00"
    native_scope = {"con_id": 123, "client_id": 71, "connection_epoch": 1, "server_version": 226}
    return {
        "schema": "ROSS_IBKR_EXACT_CONTRACT_VOLUME_V2",
        "probe": {
            "watchlist": dict(native_scope, source="IBKR_NATIVE_TICK_SIZE", sdk_distribution="10.50.2",
                              session_basis="IBKR_CURRENT_TRADING_DAY_CUMULATIVE", security_type="STK",
                              currency="USD", primary_exchange="NASDAQ", market_data_status="LIVE",
                              tick_type=8, request_id=1000, symbol="TEST", raw_value=1200000,
                              market_timestamp_utc=captured_at, received_at_utc=captured_at),
            "history": dict(native_scope, basis="IBKR_RTH_TRADES_DAILY", request_id=1001,
                            end_received=True, completed_at_utc=captured_at,
                            bars=[["20261124", 400000]]),
        },
        "comparison": {"tws_build": "10.50.2", "con_id": 123, "watchlist_observed_at": captured_at,
                       "watchlist_shares": 1200000, "historical_bar_date": "20261124",
                       "historical_bar_shares": 400000, "watchlist_shares_setting": True,
                       "historical_shares_setting": True},
    }


@pytest.mark.parametrize("extra", [
    ["20261124"],
    ["20261124", 1, "conflict"],
    [20261124, 1],
    {"date": "20261124", "volume": 1},
    ["20261124", 400000],
])
def test_volume_witness_rejects_malformed_or_duplicate_history_rows(extra):
    from src.ibkr.volume_calibration import validate_paper_volume_calibration

    record = _volume_witness_record()
    record["probe"]["history"]["bars"].append(extra)
    now = datetime.fromisoformat("2026-11-25T11:00:00+00:00")
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_VOLUME_HISTORICAL_COMPARISON_MISMATCH"):
        validate_paper_volume_calibration(record, now=now)


@pytest.mark.parametrize("old_clocks", [
    ("market_timestamp_utc",),
    ("market_timestamp_utc", "received_at_utc"),
    ("watchlist_observed_at",),
])
def test_volume_witness_cannot_move_previous_day_evidence_across_new_york_midnight(old_clocks):
    from src.ibkr.volume_calibration import validate_paper_volume_calibration

    record = _volume_witness_record()
    now = datetime.fromisoformat("2026-11-26T05:00:01+00:00")
    watch = record["probe"]["watchlist"]
    comparison = record["comparison"]
    for field in ("market_timestamp_utc", "received_at_utc", "watchlist_observed_at"):
        source = comparison if field == "watchlist_observed_at" else watch
        source[field] = "2026-11-26T04:59:59+00:00" if field in old_clocks else now.isoformat()
    record["probe"]["history"]["completed_at_utc"] = now.isoformat()
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_VOLUME_CALIBRATION_TRADING_DATE_CHANGED"):
        validate_paper_volume_calibration(record, now=now)


def test_volume_witness_can_cross_utc_midnight_within_one_new_york_day():
    from src.ibkr.volume_calibration import validate_paper_volume_calibration

    record = _volume_witness_record()
    now = datetime.fromisoformat("2026-11-26T00:00:01+00:00")
    watch = record["probe"]["watchlist"]
    watch["market_timestamp_utc"] = "2026-11-25T23:59:59+00:00"
    watch["received_at_utc"] = now.isoformat()
    record["comparison"]["watchlist_observed_at"] = now.isoformat()
    record["probe"]["history"]["completed_at_utc"] = now.isoformat()
    assert validate_paper_volume_calibration(record, now=now)["trading_date"].isoformat() == "2026-11-25"


def test_runtime_rejects_unscoped_fee_terms_before_applying_paper_profile(tmp_path, monkeypatch):
    from hashlib import sha256
    import socket

    now = datetime.fromisoformat("2026-11-25T11:00:00+00:00")
    monkeypatch.setattr(release_operator, "datetime", SimpleNamespace(now=lambda _: now))
    monkeypatch.setattr(release_operator, "_verified_sdk", lambda: "10.50.2")
    monkeypatch.setattr(release_operator, "runtime_inventory", lambda **_: {"completed": True, "runtimes": []})
    monkeypatch.setattr(release_operator.os, "environ", release_operator.os.environ.copy())
    monkeypatch.delenv("ROSS_PAPER_EXPECTED_ACCOUNT", raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("Unscoped fee terms reached broker or opening-window admission")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(release_operator, "_opening_envelope", forbidden)
    monkeypatch.setitem(sys.modules, "src.main", None)
    state = tmp_path / "private-state"
    _create_private_state(state)
    (state / "volume-witness.json").write_text(json.dumps(_volume_witness_record()), encoding="utf-8")
    (state / "entry-fee-ceiling.json").write_text(json.dumps(_fee_ceiling_record(None)), encoding="utf-8")
    calendar = tmp_path / "calendar.json"
    calendar.write_text('{"coverage":{},"holidays":"","half_days":"","early_close":"13:00"}', encoding="utf-8")
    previous_environment = dict(os.environ)

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_COST_AUTHORITY_INVALID"):
        release_operator.run(state, tmp_path, calendar, sha256(calendar.read_bytes()).hexdigest())

    assert dict(os.environ) == previous_environment


@pytest.mark.parametrize(("case", "expected"), [
    ("no_trade", ("PAPER_RELEASE_NO_TRADE", 0)),
    ("attempted", ("PAPER_RELEASE_ENTRY_ATTEMPT_REQUIRES_LOCAL_REVIEW", 0)),
    ("cash_blocker", ("PAPER_RELEASE_NO_TRADE__PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT", 2)),
    ("fee_changed", ("PAPER_RELEASE_ENTRY_COST_AUTHORITY_CHANGED", 2)),
    ("external_inventory_preserved", ("PAPER_RELEASE_NO_TRADE", 0)),
    ("external_inventory_changed", ("PAPER_RELEASE_EXTERNAL_INVENTORY_CHANGED", 2)),
    ("first_flush", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("missing", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("malformed", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("foreign_pid", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("missing_owner", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("panic", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("completion_alias", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("hook_alias", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("duplicate_completion", ("PAPER_RELEASE_SHUTDOWN_INCOMPLETE", 2)),
    ("quarantined", ("PAPER_RELEASE_NATIVE_STATE_REQUIRES_LOCAL_REVIEW", 2)),
])
def test_paper_launcher_reports_only_current_durable_shutdown(tmp_path, monkeypatch, case, expected):
    from hashlib import sha256
    import socket

    from src.ibkr.shutdown_evidence import ShutdownEvidence

    now = datetime.fromisoformat("2026-11-25T11:00:00+00:00")
    monkeypatch.setattr(release_operator, "datetime", SimpleNamespace(now=lambda _: now))
    monkeypatch.setattr(release_operator, "_verified_sdk", lambda: "10.50.2")
    monkeypatch.setattr(release_operator, "runtime_inventory", lambda **_: {"completed": True, "runtimes": []})
    monkeypatch.setattr(release_operator, "_opening_envelope",
                        lambda *_: SimpleNamespace(current_close=now + timedelta(hours=8)))
    monkeypatch.setattr(release_operator.os, "environ", release_operator.os.environ.copy())
    monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", "DU123")
    monkeypatch.setenv("ROSS_PAPER_EXCLUSIVE_START_ATTESTED", "1")

    def forbidden(*args, **kwargs):
        pytest.fail("Paper launcher report attempted to connect")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    state = tmp_path / "private-state"
    _create_private_state(state)
    (state / "volume-witness.json").write_text(json.dumps(_volume_witness_record()), encoding="utf-8")
    fee_path = state / "entry-fee-ceiling.json"
    fee_record = _fee_ceiling_record("DU123")
    fee_path.write_text(json.dumps(fee_record), encoding="utf-8")
    inventory_case = case in {"external_inventory_preserved", "external_inventory_changed"}
    inventory_path = state / "external-positions.json"
    inventory_record = {"schema": "ROSS_PAPER_EXTERNAL_FRACTIONS_V1", "account": "DU123",
                        "positions": [{"con_id": 11, "quantity": "0.25"}]}
    if inventory_case:
        inventory_bytes = json.dumps(inventory_record, indent=2).replace("\n", "\r\n").encode("utf-8-sig")
        inventory_path.write_bytes(inventory_bytes)
    calendar = tmp_path / "calendar.json"
    calendar.write_text('{"coverage":{},"holidays":"","half_days":"","early_close":"13:00"}', encoding="utf-8")
    shutdown_path = tmp_path / "shutdown_evidence.json"

    def core_main():
        if case in {"no_trade", "fee_changed"} or inventory_case:
            if case == "fee_changed":
                fee_record["max_fee"] = "4"
                fee_path.write_text(json.dumps(fee_record), encoding="utf-8")
            if case == "external_inventory_changed":
                inventory_record["positions"] = [{"con_id": 12, "quantity": "0.5"}]
                replacement = state / "replacement.json"
                replacement.write_text(json.dumps(inventory_record), encoding="utf-8")
                replacement.replace(inventory_path)
            monkeypatch.setattr(paper_release, "datetime", SimpleNamespace(now=lambda _: now))
            monkeypatch.setattr(paper_release, "get_config",
                                lambda key: {"RISK_PROFILE": "MICRO", "SCANNER_DATA_SOURCE": "IBKR"}.get(key))
            release = paper_release.PaperRelease.from_environment(RunMode.PAPER, True, ["ross_momentum"])
            assert release.entry_fee_ceiling.max_fee == Decimal(fee_record["max_fee"])
            if inventory_case:
                row, = inventory_record["positions"]
                assert release.external_inventory.quantities == ((row["con_id"], Decimal(row["quantity"])),)
                assert release.external_inventory.receipt_sha256 == sha256(inventory_bytes).hexdigest()
            else:
                assert release.external_inventory is None
        proof = ShutdownEvidence()
        proof.record("SHUTDOWN_STARTED", completed=True, **({"mode": "PANIC"} if case == "panic" else {}))
        proof.attempt("storage_engine.shutdown", lambda: True)
        proof.record("SHUTDOWN_COMPLETE", completed=True)
        if case == "first_flush":
            proof.flush(tmp_path)
        if case == "duplicate_completion":
            proof.record("SHUTDOWN_COMPLETE", completed=False)
        proof.record("TERMINAL_FLUSHED", completed=True)
        if case not in {"first_flush", "missing", "quarantined"}:
            proof.flush(tmp_path)
        if case == "malformed":
            shutdown_path.write_text('{"events":[null]}', encoding="utf-8")
        elif case in {"foreign_pid", "completion_alias", "hook_alias"}:
            copied = json.loads(shutdown_path.read_text(encoding="utf-8"))
            if case == "foreign_pid":
                copied["pid"] += 1
            elif case == "completion_alias":
                copied["events"][-1]["completed"] = 1
            else:
                copied["hooks"][0]["attempted"] = 1
            shutdown_path.write_text(json.dumps(copied), encoding="utf-8")
        release = SimpleNamespace(attempted=case == "attempted", last_gate=(
            "PAPER_CAPITAL_SETTLED_CASH_INSUFFICIENT" if case == "cash_blocker" else None))
        engine = SimpleNamespace(_native_quarantined=case == "quarantined", _native_orders={})
        return SimpleNamespace(_paper_release=release, execution_engine=engine,
                               shutdown_evidence=None if case == "missing_owner" else proof)

    monkeypatch.setitem(sys.modules, "src.main", SimpleNamespace(main=core_main))
    monkeypatch.setattr(sys, "argv", ["operator", str(state), str(tmp_path), str(calendar),
                                     sha256(calendar.read_bytes()).hexdigest()])

    reason, code = expected
    if case in {"fee_changed", "external_inventory_changed"}:
        with pytest.raises(RuntimeError, match=reason):
            release_operator.cli()
    else:
        assert release_operator.cli() == code
    receipt = json.loads((tmp_path / "sanitized-result.json").read_text(encoding="utf-8"))
    assert receipt == {"status": reason, "paper_ready": False}


@pytest.mark.parametrize(("fault", "gate"), [
    ("boolean_epoch", "HISTORICAL_PROBE_UNVERIFIED"),
    ("float_contract", "HISTORICAL_PROBE_UNVERIFIED"),
    ("impossible_date", "HISTORICAL_COMPARISON_DATE"),
    ("trade_after_volume_receipt", "WATCHLIST_COMPARISON_MISMATCH"),
    ("duplicate_contract", "CALIBRATION_FORMAT"),
    ("nested_json", "CALIBRATION_FORMAT"),
    ("missing_symbol", "WATCHLIST_COMPARISON_MISMATCH"),
    ("blank_symbol", "WATCHLIST_COMPARISON_MISMATCH"),
    ("untyped_sdk", "WATCHLIST_COMPARISON_MISMATCH"),
    ("untyped_primary_exchange", "WATCHLIST_COMPARISON_MISMATCH"),
])
def test_offline_preflight_refuses_ambiguous_volume_witness(tmp_path, monkeypatch, fault, gate):
    now = datetime(2026, 11, 25, 11, tzinfo=timezone.utc)
    monkeypatch.setattr(release_operator, "datetime", SimpleNamespace(now=lambda tz: now))
    monkeypatch.setattr(release_operator, "_verified_sdk", lambda: "10.50.2")
    monkeypatch.setattr(release_operator, "runtime_inventory", lambda **_: {"completed": True, "runtimes": []})

    record = _volume_witness_record()
    history = record["probe"]["history"]
    watchlist = record["probe"]["watchlist"]
    if fault == "boolean_epoch":
        history["connection_epoch"] = True
    elif fault == "float_contract":
        history["con_id"] = 123.0
    elif fault == "impossible_date":
        record["comparison"]["historical_bar_date"] = "20261100"
        history["bars"][0][0] = "20261100"
    elif fault == "trade_after_volume_receipt":
        watchlist["market_timestamp_utc"] = "2026-11-25T11:00:00+00:00"
    elif fault == "missing_symbol":
        del watchlist["symbol"]
    elif fault == "blank_symbol":
        watchlist["symbol"] = " "
    elif fault == "untyped_sdk":
        watchlist["sdk_distribution"] = ["10.50.2"]
    elif fault == "untyped_primary_exchange":
        watchlist["primary_exchange"] = ["NASDAQ"]
    payload = json.dumps(record)
    if fault == "duplicate_contract":
        payload = payload.replace('"con_id": 123', '"con_id": 999, "con_id": 123', 1)
    elif fault == "nested_json":
        payload = "[" * 2000 + payload + "]" * 2000
    witness = tmp_path / "volume-witness.json"
    witness.write_text(payload, encoding="utf-8")

    report = release_operator._check_only(tmp_path, None, None, witness, None)

    assert report["checks"]["current_volume_witness"] == f"PAPER_RELEASE_VOLUME_{gate}"
    assert report["paper_ready"] is False
    assert witness.read_text(encoding="utf-8") == payload


@pytest.mark.parametrize(("planned_start", "opening_status", "private_evidence"), [
    ("2026-11-27T15:08:59+00:00", "VERIFIED_FOR_PLAN", False),
    ("2026-11-27T15:09:00+00:00", "PAPER_RELEASE_REVIEWED_OPENING_ENVELOPE_REQUIRED", False),
    ("2026-11-26T14:38:00+00:00", "PAPER_RELEASE_REVIEWED_OPENING_ENVELOPE_REQUIRED", False),
    ("private-value-that-must-not-print", "PAPER_RELEASE_PLANNED_START_INVALID", False),
    ("2026-11-25T14:38:00+00:00", "VERIFIED_FOR_PLAN", True),
    ("2026-11-27T14:38:00+00:00", "VERIFIED_FOR_PLAN", True),
])
def test_offline_preflight_checks_inputs_before_opening_without_mutation(
        tmp_path, monkeypatch, capsys, planned_start, opening_status, private_evidence):
    import hashlib
    import json
    import os
    import socket
    import sys

    from scripts.certification import ross_paper_release_operator as operator

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 11, 25, 11, tzinfo=timezone.utc).astimezone(tz)

    def forbidden(*args, **kwargs):
        pytest.fail("Offline preflight attempted runtime, broker, or filesystem mutation")

    monkeypatch.setattr(operator, "datetime", Clock)
    monkeypatch.setattr(operator, "runtime_inventory", lambda **_: {"completed": True, "runtimes": []})
    monkeypatch.setattr(operator, "_verified_sdk", lambda: "10.50.2")
    monkeypatch.setattr(operator, "run", forbidden)
    monkeypatch.setattr(operator, "write_json", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setitem(sys.modules, "src.main", None)
    monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", "DU987654321")
    monkeypatch.setenv("FORCE_SESSION", "CLOSED")

    source = operator.ROOT / "docs/ross/PR1226_OFFICIAL_CALENDAR_REVIEW_20261114.json"
    bundle = json.loads(source.read_bytes())
    calendar = tmp_path / "private-calendar.json"
    calendar.write_text(json.dumps({
        "coverage": json.loads(bundle["files"]["calendar_receipt.json"]["utf8"]),
        "holidays": "2026-11-26", "half_days": "2026-11-27", "early_close": "13:00",
    }), encoding="utf-8")
    state = tmp_path / "private-state"
    _create_private_state(state)
    if private_evidence:
        (state / "entry-fee-ceiling.json").write_text(
            json.dumps(_fee_ceiling_record("DU987654321")), encoding="utf-8")
        (state / "volume-witness.json").write_text(json.dumps(_volume_witness_record()), encoding="utf-8")
    original_files = sorted(tmp_path.rglob("*"))
    before = dict(os.environ)
    monkeypatch.setattr(sys, "argv", ["operator", "--check-only", "--state", str(state),
        "--calendar", str(calendar), "--calendar-sha256", hashlib.sha256(calendar.read_bytes()).hexdigest(),
        "--planned-start", planned_start])

    complete = private_evidence and planned_start.startswith("2026-11-25")
    assert operator.cli() == (0 if complete else 2)
    captured = capsys.readouterr()
    assert captured.err == ""
    result = json.loads(captured.out)
    assert result["paper_ready"] is False and result["native_acceptance"] == "PENDING"
    assert result["checks"]["opening_envelope"] == opening_status
    if complete:
        assert result["checks"]["current_volume_witness"] == "VERIFIED_FOR_PLAN"
        assert result["blocked_checks"] == []
    elif private_evidence:
        assert result["checks"]["current_volume_witness"] == "PAPER_RELEASE_VOLUME_PLANNED_DATE_MISMATCH"
    else:
        assert result["checks"]["current_volume_witness"] == "PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED"
    assert result["checks"]["entry_fee"] == ("VALID_THROUGH_PLANNED_CLOSE" if private_evidence
                                            else "PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED")
    assert result["checks"]["state_files"] == "LOCAL_FORMAT_VERIFIED"
    assert result["checks"]["sdk"] == "VERIFIED"
    assert "DU987654321" not in captured.out and str(tmp_path) not in captured.out
    assert "private-value-that-must-not-print" not in captured.out
    assert dict(os.environ) == before
    assert sorted(tmp_path.rglob("*")) == original_files


def test_cold_offline_preflight_cli_emits_only_sanitized_receipt(tmp_path):
    import json
    import subprocess
    import sys

    from scripts.certification import ross_paper_release_operator as operator

    result = subprocess.run([sys.executable, "-I", "-B", operator.__file__, "--check-only"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert result.stderr == ""
    receipt = json.loads(result.stdout)
    assert receipt["status"] == "PAPER_RELEASE_OFFLINE_PREFLIGHT_BLOCKED"
    assert receipt["paper_ready"] is False
    assert receipt["checks"]["state_files"] == "PAPER_RELEASE_EXISTING_STATE_FILES_REQUIRED"
    assert receipt["checks"]["current_volume_witness"] == "PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED"
    assert receipt["checks"]["entry_fee"] == "PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED"
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell 5.1 native argument handling")
@pytest.mark.parametrize("state_provided", [False, True])
def test_windows_paper_offline_handoff_is_readonly(tmp_path, state_provided):
    import hashlib
    import json
    import os
    from pathlib import Path
    import subprocess

    repo = tmp_path / "source checkout"
    state = tmp_path / "private state"
    state.mkdir()
    planned = "2026-11-27T14:55:00+00:00"
    expected_args = ["--check-only"]
    if state_provided:
        expected_args.extend(["--state", str(state)])
    expected_args.append("--planned-start=" + planned)
    receipt = {
        "status": "PAPER_RELEASE_OFFLINE_PREFLIGHT_BLOCKED",
        "checks": {
            "state_files": "PAPER_RELEASE_EXISTING_STATE_FILES_REQUIRED",
            "entry_fee": "PAPER_RELEASE_ENTRY_COST_AUTHORITY_REQUIRED",
            "current_volume_witness": "PAPER_RELEASE_VOLUME_CALIBRATION_REQUIRED",
        },
        "blocked_checks": ["state_files", "entry_fee", "current_volume_witness"],
        "native_acceptance": "PENDING",
        "paper_ready": False,
    }
    stub = repo / "scripts" / "certification" / "ross_paper_release_operator.py"
    stub.parent.mkdir(parents=True)
    stub.write_bytes(
        (
            "import os, sys\n"
            f"assert sys.argv[1:] == {expected_args!r}\n"
            f"assert os.environ.get('ROSS_PAPER_EXPECTED_ACCOUNT', '') == {'DU101' if state_provided else ''!r}\n"
            "assert os.environ['ROSS_PAPER_EXCLUSIVE_START_ATTESTED'] == '0'\n"
            f"print({json.dumps(receipt)!r})\n"
            "raise SystemExit(2)\n"
        ).encode("utf-8")
    )
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(ROSS_PAPER_EXPECTED_ACCOUNT="DU102", ROSS_PAPER_EXCLUSIVE_START_ATTESTED="0")

    def git(*args):
        return subprocess.check_output(
            ["git.exe", "-C", str(repo), *args], env=env, text=True, timeout=20
        ).strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=.git/no-hooks", "commit", "-qm", "Offline test")
    template = Path(__file__).resolve().parents[1] / "docs" / "ross" / "ORDINARY_RTH_PAPER_LOCAL_EXECUTION.ps1.in"
    script = template.read_text(encoding="utf-8")
    values = {
        "repo": str(repo),
        "python": sys.executable,
        "plannedStart": planned,
        "pin": git("rev-parse", "HEAD"),
        "tree": git("rev-parse", "HEAD^{tree}"),
        "launcherShaLF": hashlib.sha256(stub.read_bytes()).hexdigest(),
        "launcherShaCRLF": hashlib.sha256(stub.read_bytes().replace(b"\n", b"\r\n")).hexdigest(),
    }
    if state_provided:
        values.update(state=str(state), account="DU101")
    for name, value in values.items():
        old = next(line for line in script.splitlines() if line.startswith(f"${name} = "))
        quoted = value.replace("'", "''")
        script = script.replace(old, f"${name} = '{quoted}'", 1)
    script = script.replace("$offlineCheckOnly = $false", "$offlineCheckOnly = $true", 1)
    caller = tmp_path / "check.ps1"
    caller.write_text(script + """
$code = $LASTEXITCODE
if ($env:ROSS_PAPER_EXPECTED_ACCOUNT -cne 'DU102') { exit 190 }
if ($env:ROSS_PAPER_EXCLUSIVE_START_ATTESTED -cne '0') { exit 191 }
exit $code
""", encoding="utf-8-sig")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(caller)],
        env=env, cwd=repo, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 2, result.stderr
    assert result.stderr == ""
    assert json.loads(result.stdout) == receipt
    assert not list(state.iterdir())
    assert git("status", "--porcelain=v1", "--untracked-files=all") == ""


@pytest.mark.parametrize("failure", ["concurrent-candidate", "publication-error"])
def test_inventory_capture_publication_failure_keeps_candidate_consistent(
    tmp_path, monkeypatch, capsys, failure,
):
    target = tmp_path / inventory_capture.CANDIDATE_NAME
    account = "DU90001"
    receipt = {"schema": paper_release.EXTERNAL_PAPER_INVENTORY_SCHEMA, "account": account,
               "positions": [{"con_id": 11, "quantity": "-0.9"}]}
    monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", account)
    monkeypatch.setattr(inventory_capture, "_capture", lambda _: (
        {"status": "PAPER_EXTERNAL_CANDIDATE_SAVED"}, receipt,
    ))
    operation = "rename" if os.name == "nt" else "link"
    publish = getattr(os, operation)

    def fail_publication(staged, destination):
        assert destination == target
        assert json.loads(staged.read_text(encoding="utf-8")) == receipt
        if failure == "concurrent-candidate":
            destination.write_text("existing candidate", encoding="utf-8")
            return publish(staged, destination)
        raise OSError("simulated filesystem publication failure")

    monkeypatch.setattr(inventory_capture.os, operation, fail_publication)
    assert inventory_capture.main(["--private-dir", str(tmp_path)]) == 2
    status = json.loads(capsys.readouterr().out)["status"]
    if failure == "concurrent-candidate":
        assert status == "PAPER_EXTERNAL_CANDIDATE_EXISTS"
        assert target.read_text(encoding="utf-8") == "existing candidate"
        assert list(tmp_path.iterdir()) == [target]
    else:
        assert status == "PAPER_EXTERNAL_CANDIDATE_WRITE_FAILED"
        assert not list(tmp_path.iterdir())
        monkeypatch.setattr(inventory_capture.os, operation, publish)
        assert inventory_capture.main(["--private-dir", str(tmp_path)]) == 0
        assert json.loads(target.read_text(encoding="utf-8")) == receipt


@pytest.mark.parametrize("publication", [
    pytest.param("published", marks=pytest.mark.skipif(os.name != "posix", reason="POSIX hard-link publication")),
    "write-failed",
    "concurrent-candidate",
])
def test_inventory_capture_reports_failed_staging_cleanup(tmp_path, monkeypatch, capsys, publication):
    target = tmp_path / inventory_capture.CANDIDATE_NAME
    account = "DU90001"
    receipt = {"schema": paper_release.EXTERNAL_PAPER_INVENTORY_SCHEMA, "account": account,
               "positions": [{"con_id": 11, "quantity": "-0.9"}]}
    monkeypatch.setenv("ROSS_PAPER_EXPECTED_ACCOUNT", account)
    monkeypatch.setattr(inventory_capture, "_capture", lambda _: (
        {"status": "PAPER_EXTERNAL_CANDIDATE_SAVED"}, receipt,
    ))
    operation = "rename" if os.name == "nt" else "link"
    publish = getattr(os, operation)
    unlink = Path.unlink

    def publish_candidate(staged, destination):
        if publication == "write-failed":
            raise OSError("simulated publication failure")
        if publication == "concurrent-candidate":
            destination.write_bytes(b"candidate from another observer\n")
        return publish(staged, destination)

    def fail_staging_cleanup(path, *args, **kwargs):
        if path.parent == tmp_path and path.name.startswith(".ross-paper-inventory-"):
            raise PermissionError(f"cannot remove {path}")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(inventory_capture.os, operation, publish_candidate)
    monkeypatch.setattr(Path, "unlink", fail_staging_cleanup)

    assert inventory_capture.main(["--private-dir", str(tmp_path)]) == 2
    output = capsys.readouterr()
    expected = ("PAPER_EXTERNAL_CANDIDATE_PUBLISHED_CLEANUP_FAILED" if publication == "published"
                else "PAPER_EXTERNAL_CANDIDATE_CLEANUP_FAILED")
    assert json.loads(output.out) == {"status": expected}
    assert output.err == ""
    staged, = tmp_path.glob(".ross-paper-inventory-*")
    if os.name == "posix":
        assert stat.S_IMODE(staged.stat().st_mode) == 0o600
    if publication == "published":
        assert target.samefile(staged)
        assert json.loads(target.read_text(encoding="utf-8")) == receipt
    elif publication == "concurrent-candidate":
        assert target.read_bytes() == b"candidate from another observer\n"
    else:
        assert not target.exists()



def _valid_prepared_entry():
    request = SimpleNamespace(
        setup_family_id="ABCD", relationship_context=None, quantity=1,
        limit_price=10.25, stop_loss_price=10.0, take_profit_price=None,
    )
    contract = SimpleNamespace(secType="STK", conId=99, symbol="CLEAN")
    order = SimpleNamespace(
        totalQuantity=1, action="BUY", account="DU100",
        orderType="LMT", lmtPrice=10.25,
    )
    return request, contract, order


@pytest.mark.parametrize(("owner", "field", "value"), [
    ("request", "setup_family_id", "ORB"),
    ("request", "relationship_context", {}),
    ("request", "relationship_context", False),
    ("request", "quantity", True),
    ("request", "quantity", 1.0),
    ("request", "quantity", "1"),
    ("request", "quantity", 2),
    ("request", "stop_loss_price", True),
    ("request", "stop_loss_price", None),
    ("request", "stop_loss_price", 0),
    ("request", "stop_loss_price", -1),
    ("request", "stop_loss_price", float("inf")),
    ("request", "stop_loss_price", float("nan")),
    ("request", "stop_loss_price", 10 ** 400),
    ("request", "stop_loss_price", "10"),
    ("request", "limit_price", True),
    ("request", "limit_price", None),
    ("request", "limit_price", 0),
    ("request", "limit_price", 10.0),
    ("request", "limit_price", float("inf")),
    ("request", "limit_price", float("nan")),
    ("request", "limit_price", 10 ** 400),
    ("request", "limit_price", "10.25"),
    ("request", "take_profit_price", 11.0),
    ("contract", "secType", "OPT"),
    ("contract", "conId", True),
    ("contract", "conId", 0),
    ("contract", "conId", -1),
    ("contract", "conId", 99.0),
    ("contract", "conId", "99"),
    ("contract", "symbol", True),
    ("contract", "symbol", ""),
    ("contract", "symbol", "   "),
    ("contract", "symbol", " CLEAN "),
    ("order", "action", "SELL"),
    ("order", "account", "DU101"),
    ("order", "orderType", "MKT"),
    ("order", "totalQuantity", True),
    ("order", "totalQuantity", 1.0),
    ("order", "totalQuantity", "1"),
    ("order", "totalQuantity", 2),
    ("order", "lmtPrice", True),
    ("order", "lmtPrice", None),
    ("order", "lmtPrice", 0),
    ("order", "lmtPrice", float("inf")),
    ("order", "lmtPrice", float("nan")),
    ("order", "lmtPrice", 10 ** 400),
    ("order", "lmtPrice", "10.25"),
    ("order", "lmtPrice", 10.26),
])
def test_prepared_entry_requires_exact_typed_request_contract_and_order_terms(
        engine, owner, field, value):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request, contract, order = _valid_prepared_entry()
    setattr({"request": request, "contract": contract, "order": order}[owner], field, value)

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_REQUIRES_STANDALONE_ABCD_ONE_SHARE"):
        gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)
    assert not gate.attempted


_ENTRY_TERM_MUTATIONS = [
    ("request", "setup_family_id", "ORB"),
    ("request", "relationship_context", {}),
    ("request", "quantity", 2),
    ("request", "stop_loss_price", 9.9),
    ("request", "limit_price", 10.5),
    ("request", "take_profit_price", 11.0),
    ("contract", "secType", "OPT"),
    ("contract", "conId", 100),
    ("contract", "symbol", "OTHER"),
    ("order", "action", "SELL"),
    ("order", "account", "DU101"),
    ("order", "orderType", "MKT"),
    ("order", "totalQuantity", 2),
    ("order", "lmtPrice", 10.5),
]


@pytest.mark.parametrize(("owner", "field", "value"), _ENTRY_TERM_MUTATIONS)
def test_prepared_entry_terms_cannot_mutate_during_account_reads(
        engine, clean_account_observer, monkeypatch, owner, field, value):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request, contract, order = _valid_prepared_entry()
    original = gate.check_start

    def mutate_after_account_reads(*args, **kwargs):
        positions = original(*args, **kwargs)
        setattr({"request": request, "contract": contract, "order": order}[owner], field, value)
        return positions

    monkeypatch.setattr(gate, "check_start", mutate_after_account_reads)
    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_TERMS_CHANGED"):
        gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)
    assert not gate.attempted


@pytest.mark.parametrize(("owner", "field", "value"), _ENTRY_TERM_MUTATIONS)
def test_prepared_entry_terms_cannot_mutate_before_attempt(
        engine, clean_account_observer, owner, field, value):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request, contract, order = _valid_prepared_entry()
    consume = gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)
    setattr({"request": request, "contract": contract, "order": order}[owner], field, value)

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_TERMS_CHANGED"):
        consume()
    assert not gate.attempted



class _SequencedEntryContract:
    secType = "STK"

    def __init__(self, *, con_ids, symbols):
        self._con_ids = list(con_ids)
        self._symbols = list(symbols)
        self.con_id_reads = 0
        self.symbol_reads = 0

    @staticmethod
    def _read(values, index):
        return values[min(index, len(values) - 1)]

    @property
    def conId(self):
        value = self._read(self._con_ids, self.con_id_reads)
        self.con_id_reads += 1
        return value

    @property
    def symbol(self):
        value = self._read(self._symbols, self.symbol_reads)
        self.symbol_reads += 1
        return value


def test_transient_contract_id_change_cannot_replace_validated_entry_identity(
        engine, clean_account_observer):
    gate = paper_release.PaperRelease("DU100")
    client = Client()
    request, _, order = _valid_prepared_entry()
    # Old behavior read the third value outside the fingerprint, then let the
    # fourth value make the final fingerprint appear unchanged.
    contract = _SequencedEntryContract(
        con_ids=[99, 99, 100, 99], symbols=["CLEAN", "CLEAN", "CLEAN", "CLEAN"])
    consume = gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_TERMS_CHANGED"):
        consume()
    assert contract.con_id_reads == 3
    assert gate._entry_con_id is None and not gate.attempted


def test_transient_symbol_cannot_bypass_external_inventory_occupancy(engine, external_release):
    gate, client, _, _ = external_release
    request, _, order = _valid_prepared_entry()
    # The reviewed symbol is occupied. A transient third read must not replace
    # the immutable snapshot used for the occupancy decision.
    contract = _SequencedEntryContract(
        con_ids=[99, 99, 99, 99], symbols=["ONE", "ONE", "CLEAN", "ONE"])

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_ENTRY_CONTRACT_OCCUPIED"):
        gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)
    assert contract.symbol_reads == 2
    assert not gate.attempted


def test_padded_symbol_cannot_bypass_external_inventory_occupancy(engine, external_release):
    gate, client, _, _ = external_release
    request, _, order = _valid_prepared_entry()
    contract = SimpleNamespace(secType="STK", conId=99, symbol=" ONE ")

    with pytest.raises(RuntimeError, match="PAPER_RELEASE_REQUIRES_STANDALONE_ABCD_ONE_SHARE"):
        gate.authorize(request, client, contract, order, datetime.now(timezone.utc), engine)
    assert not gate.attempted
