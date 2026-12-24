"""Bounded, operator-attested PAPER entry for the standalone ABCD setup."""

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from datetime import datetime as _Timestamp
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path
from threading import Lock

from src.config.config_resolver import get_config
from src.config.runtime_config import RunMode, get_force_clean_start, get_ibkr_snapshot_max_age_seconds
from src.execution.position_truth import BrokerPositionCollection, PositionTruthConfig, collect_broker_position_snapshot
from src.core.acquisition import AcquisitionCancelled, AcquisitionDeadlineExceeded, checkpoint, wait_event
from src.core.capital_management_authority import PaperEntryFeeCeiling
from src.market_data.session_pct_change import covered_opening_window


EXTERNAL_PAPER_INVENTORY_SCHEMA = "ROSS_PAPER_EXTERNAL_FRACTIONS_V1"
EXTERNAL_PAPER_INVENTORY_MAX_CHARS = 16_384


def _fresh(completed_at):
    return (isinstance(completed_at, _Timestamp) and completed_at.utcoffset() is not None
            and 0 <= (datetime.now(timezone.utc) - completed_at).total_seconds()
            <= get_ibkr_snapshot_max_age_seconds())


def _consistent_stop_quantities(row):
    """Optional account-wide status must agree with the unfilled one-share stop."""
    filled, remaining = row.filled_quantity, row.remaining_quantity
    if filled is None and remaining is None:
        return True
    return (type(filled) is Decimal and type(remaining) is Decimal
            and filled.is_finite() and remaining.is_finite()
            and filled == 0 and remaining == 1)


@dataclass(frozen=True)
class ExternalPaperInventory:
    """Operator-reviewed, strictly fractional residuals on one Paper account."""

    account: str
    quantities: tuple[tuple[int, Decimal], ...]
    receipt_sha256: str | None = None

    @classmethod
    def load(cls, path, *, expected_account, optional=False):
        if path is None or path == "":
            return None

        def unique_object(pairs):
            result = dict(pairs)
            if len(result) != len(pairs):
                raise ValueError
            return result

        try:
            source_path = Path(path)
            if not stat.S_ISREG(source_path.lstat().st_mode):
                raise ValueError
            with source_path.open("rb") as source:
                # Bind the original bytes while keeping the existing decoded character limit.
                receipt_bytes = source.read((EXTERNAL_PAPER_INVENTORY_MAX_CHARS + 1) * 4)
            raw = receipt_bytes.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            if len(raw) > EXTERNAL_PAPER_INVENTORY_MAX_CHARS:
                raise ValueError
            receipt = json.loads(raw, object_pairs_hook=unique_object)
        except FileNotFoundError:
            if optional:
                return None
            raise RuntimeError("PAPER_RELEASE_EXTERNAL_INVENTORY_REQUIRED") from None
        except (OSError, TypeError, ValueError, InvalidOperation):
            raise RuntimeError("PAPER_RELEASE_EXTERNAL_INVENTORY_INVALID") from None
        inventory = cls.from_receipt(receipt, expected_account=expected_account)
        return replace(inventory, receipt_sha256=hashlib.sha256(receipt_bytes).hexdigest())

    @classmethod
    def from_receipt(cls, receipt, *, expected_account):
        error = "PAPER_RELEASE_EXTERNAL_INVENTORY_INVALID"
        if (type(receipt) is not dict or set(receipt) != {"schema", "account", "positions"}
                or receipt["schema"] != EXTERNAL_PAPER_INVENTORY_SCHEMA
                or type(receipt["account"]) is not str or not re.fullmatch(r"DUK?[0-9]+", receipt["account"])
                or type(receipt["positions"]) is not list or not receipt["positions"]):
            raise RuntimeError(error)
        if receipt["account"] != expected_account:
            raise RuntimeError("PAPER_RELEASE_EXTERNAL_INVENTORY_WRONG_ACCOUNT")
        quantities = {}
        for row in receipt["positions"]:
            if type(row) is not dict or set(row) != {"con_id", "quantity"}:
                raise RuntimeError(error)
            con_id, raw_quantity = row["con_id"], row["quantity"]
            if (type(con_id) is not int or not 0 < con_id < 2**31 - 1 or con_id in quantities
                    or type(raw_quantity) is not str or not re.fullmatch(r"-?0\.[0-9]{1,16}", raw_quantity)):
                raise RuntimeError(error)
            quantity = Decimal(raw_quantity)
            if quantity == 0:
                raise RuntimeError(error)
            quantities[con_id] = quantity
        return cls(expected_account, tuple(sorted(quantities.items())))

    def partition(self, positions):
        """Keep broker truth intact and give reconciliation its owned projection."""
        expected = dict(self.quantities)
        if (positions.status != "COMPLETE" or positions.account != self.account
                or positions.scope_identity is None or not _fresh(positions.completed_at)
                or any(type(row.con_id) is not int or not 0 < row.con_id < 2**31 - 1
                       for row in positions.values())):
            return BrokerPositionCollection(), False
        managed = BrokerPositionCollection(status=positions.status, completed_at=positions.completed_at)
        managed.account, managed.scope_identity = positions.account, positions.scope_identity
        external = {}
        for symbol, row in positions.items():
            if row.con_id in expected:
                # Position truth already rejects any conversion that changes the
                # broker's decimal quantity. Reconstruct only that exact value.
                external[row.con_id] = Decimal(str(row.quantity))
            else:
                managed[symbol] = row
        return managed, external == expected


@dataclass(frozen=True)
class PreparedPaperEntryTerms:
    fingerprint: tuple
    con_id: int
    symbol: str
    stop: float
    limit: float


def _paper_entry_terms(request, contract, order, expected_account):
    """Return the immutable typed terms of one reviewed standalone entry."""
    missing = object()
    setup = getattr(request, "setup_family_id", missing)
    relationship = getattr(request, "relationship_context", missing)
    quantity = getattr(request, "quantity", missing)
    stop = getattr(request, "stop_loss_price", missing)
    limit = getattr(request, "limit_price", missing)
    target = getattr(request, "take_profit_price", missing)
    security_type = getattr(contract, "secType", missing)
    con_id = getattr(contract, "conId", missing)
    symbol = getattr(contract, "symbol", missing)
    action = getattr(order, "action", missing)
    account = getattr(order, "account", missing)
    order_type = getattr(order, "orderType", missing)
    order_quantity = getattr(order, "totalQuantity", missing)
    order_limit = getattr(order, "lmtPrice", missing)
    numeric = lambda value: type(value) in (int, float) and isfinite(value)
    try:
        valid = (
            type(setup) is str and setup == "ABCD"
            and relationship is None
            and type(quantity) is int and quantity == 1
            and numeric(stop) and numeric(limit) and 0 < stop < limit
            and target is None
            and type(security_type) is str and security_type == "STK"
            and type(con_id) is int and 0 < con_id < 2**31 - 1
            and type(symbol) is str and bool(symbol.strip()) and symbol == symbol.strip()
            and type(action) is str and action == "BUY"
            and type(account) is str and account == expected_account
            and type(order_type) is str and order_type == "LMT"
            and type(order_quantity) is int and order_quantity == 1
            and numeric(order_limit) and order_limit == limit
        )
    except OverflowError:
        valid = False
    if not valid:
        return None
    values = (setup, relationship, quantity, stop, limit, target,
              security_type, con_id, symbol, action, account, order_type,
              order_quantity, order_limit)
    return PreparedPaperEntryTerms(
        fingerprint=tuple((type(value), value) for value in values),
        con_id=con_id,
        symbol=symbol, stop=stop, limit=limit,
    )


# The supervised recording operator owns this one-share experiment.
# Price risk only. Fills through a stop and fees can exceed this.
PAPER_MAX_INITIAL_RISK_USD = Decimal("0.25")


class PaperRelease:
    def __init__(self, expected_account, *, entry_fee_ceiling=None, external_inventory=None):
        self.expected_account = expected_account
        self.entry_fee_ceiling = entry_fee_ceiling
        self.scope = None
        self.attempted = False
        self.rejection = None
        self.last_gate = None
        self.lock = Lock()
        self._refreshing = False
        self._failed_refreshes = 0
        self.external_inventory = external_inventory
        self.position_revision = 0
        self._exclusive_position_revisions = {}
        self.external_activity = False
        self._account_orders_observed_at = None
        self.journal = None
        self.focus_streams = None
        self._entry_con_id = None

    @classmethod
    def from_environment(cls, mode, allow_orders, strategy_keys):
        enabled = os.environ.get("ROSS_PAPER_RELEASE_ENABLED", "0")
        if enabled == "0":
            return None
        if (enabled != "1" or mode != RunMode.PAPER or not allow_orders
                or get_config("RISK_PROFILE") != "MICRO" or strategy_keys != ["ross_momentum"]):
            raise RuntimeError("PAPER_RELEASE_REQUIRES_PAPER_MICRO_ROSS")
        if (get_force_clean_start()
                or os.environ.get("FLATTEN_ON_STARTUP", "").strip().lower() == "true"):
            raise RuntimeError("PAPER_RELEASE_STARTUP_MUTATION_CONFIGURED")
        if (get_config("SCANNER_DATA_SOURCE") == "MOCK"
                or get_config("FORCE_EXECUTION_ON_TRADE_READY") is True
                or get_config("FORCE_RISK_APPROVAL_FOR_TRADE_READY") is True):
            raise RuntimeError("PAPER_RELEASE_VALIDATION_OVERRIDE_ACTIVE")
        if os.environ.get("ROSS_PAPER_EXCLUSIVE_START_ATTESTED") != "1":
            raise RuntimeError("PAPER_RELEASE_OPERATOR_ATTESTATION_REQUIRED")
        account = os.environ.get("ROSS_PAPER_EXPECTED_ACCOUNT", "")
        if re.fullmatch(r"DUK?[0-9]+", account) is None:
            raise RuntimeError("PAPER_RELEASE_EXPECTED_ACCOUNT_REQUIRED")
        fee_ceiling = PaperEntryFeeCeiling.load(
            os.environ.get("ROSS_PAPER_ENTRY_FEE_CEILING_PATH"), expected_account=account, now=datetime.now(timezone.utc))
        if fee_ceiling.receipt_sha256 != os.environ.get("ROSS_PAPER_ENTRY_FEE_CEILING_SHA256"):
            raise RuntimeError("PAPER_RELEASE_ENTRY_COST_AUTHORITY_CHANGED")
        external_inventory = ExternalPaperInventory.load(
            os.environ.get("ROSS_PAPER_EXTERNAL_INVENTORY_PATH"), expected_account=account)
        inventory_digest = None if external_inventory is None else external_inventory.receipt_sha256
        if inventory_digest != os.environ.get("ROSS_PAPER_EXTERNAL_INVENTORY_SHA256"):
            raise RuntimeError("PAPER_RELEASE_EXTERNAL_INVENTORY_CHANGED")
        release = cls(account, entry_fee_ceiling=fee_ceiling, external_inventory=external_inventory)
        from src.core.ross_paper_journal import current_journal
        release.journal = current_journal.get()
        if os.environ.get("ROSS_PAPER_RECORD_DIR") and release.journal is None:
            raise RuntimeError("PAPER_RELEASE_RECORDING_SCOPE_REQUIRED")
        return release

    def _observe(self, event):
        if self.journal is not None:
            self.journal.observe(event, self.expected_account, self._entry_con_id)
        event_type = event.get("event_type")
        if event_type not in {"openOrder", "orderStatus", "execDetails", "position"}:
            return
        with self.lock:
            if event_type == "position" and (self.external_inventory is not None or self.attempted):
                expected = dict(self.external_inventory.quantities) if self.external_inventory is not None else {}
                con_id = getattr(event.get("contract"), "conId", None)
                try:
                    quantity = Decimal(str(event.get("position")))
                except InvalidOperation:
                    quantity = None
                valid_quantity = quantity is not None and quantity.is_finite()
                known_contract = type(con_id) is int and 0 < con_id < 2**31 - 1
                is_external = known_contract and con_id in expected
                correct_account = event.get("account") == self.expected_account
                if self.external_inventory is None:
                    # Only three observations matter for an exclusive one-share release:
                    # the owned contract is flat, owns one share, or the inventory conflicts.
                    if correct_account and known_contract and valid_quantity:
                        if con_id != self._entry_con_id and quantity == 0:
                            return
                        owned = con_id == self._entry_con_id and quantity in (0, 1)
                    else:
                        owned = False
                    self.position_revision += 1
                    self._exclusive_position_revisions[int(quantity) if owned else "conflict"] = self.position_revision
                    return
                if (correct_account and known_contract and valid_quantity
                        and (is_external or not self.attempted) and quantity == expected.get(con_id, 0)):
                    return
                self.position_revision += 1
                if (is_external or not known_contract or not correct_account or not valid_quantity
                        or (self.attempted and con_id != self._entry_con_id and quantity != 0)):
                    self.external_activity = True
            if not self.attempted and (event_type in {"openOrder", "orderStatus", "execDetails"}
                    or (event_type == "position" and (self.external_inventory is not None
                                                       or event.get("position") != 0))):
                self.rejection = "PAPER_RELEASE_UNEXPECTED_ACTIVITY"

    def observe_account_orders(self, client):
        """Use a dedicated nonbinding observer, independent of the execution client."""
        from src.adapters.brokers.ibkr.open_order_observer import AccountOpenOrderObserver

        if (client.host, client.port) != ("127.0.0.1", 7497) or client.client_id == 72:
            raise RuntimeError("PAPER_RELEASE_ALL_ORDERS_SCOPE_UNAVAILABLE")
        observer = AccountOpenOrderObserver(client.host, client.port, 72, client.snapshot_timeout_seconds)
        try:
            observer.connect()
            if not wait_event(observer._managed_accounts_event, observer.snapshot_timeout_seconds):
                raise RuntimeError("PAPER_RELEASE_ALL_ORDERS_SCOPE_UNAVAILABLE")
            result = observer.account_open_order_snapshot(expected_account=self.expected_account)
            if (result.status != "COMPLETE" or result.account != self.expected_account
                    or result.scope_identity != observer.account_capital_scope(self.expected_account)
                    or result.scope_identity is None or not _fresh(result.completed_at)):
                raise RuntimeError("PAPER_RELEASE_ALL_ORDERS_UNAVAILABLE")
            return result
        except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
            raise
        except (OSError, ValueError):
            raise RuntimeError("PAPER_RELEASE_ALL_ORDERS_UNAVAILABLE") from None
        finally:
            observer.disconnect()

    def shutdown_inventory_guard(self, client, positions, matches, revision, *, owned_stop=None):
        if self.external_inventory is None:
            def recheck_flat_positions():
                with self.lock:
                    expected = 1 if positions else 0
                    if (not _fresh(positions.completed_at) or type(revision) is not int
                            or any(seq > revision and observed != expected
                                   for observed, seq in self._exclusive_position_revisions.items())):
                        raise RuntimeError("PAPER_RELEASE_SHUTDOWN_POSITION_TRUTH_UNAVAILABLE")

            recheck_flat_positions()
            return recheck_flat_positions
        if not matches or self.external_activity:
            raise RuntimeError("PAPER_RELEASE_SHUTDOWN_EXTERNAL_INVENTORY_MISMATCH")
        orders = self.observe_account_orders(client)
        if owned_stop is None:
            correct_orders = not orders.rows
        else:
            meta = owned_stop.metadata
            perm_id = meta.get("perm_id")
            correct_orders = type(perm_id) is int and 0 < perm_id < 2**63 - 1 and len(orders.rows) == 1 and any(
                type(row.perm_id) is int and _consistent_stop_quantities(row) and
                (row.account, row.order_id, row.client_id, row.perm_id, row.con_id, row.parent_id, row.order_ref,
                 row.action.upper(), row.order_type.upper(), row.status.upper(), row.total_quantity, row.stop_price)
                == (self.expected_account, int(owned_stop.order_id), meta["client_id"], perm_id, meta["con_id"],
                    int(owned_stop.parent_order_id), meta["order_ref"], "SELL", "STP", owned_stop.status.upper(),
                    meta["native_quantity"], Decimal(str(meta["stop_price"])))
                for row in orders.rows
            )
        if not correct_orders:
            raise RuntimeError("PAPER_RELEASE_SHUTDOWN_ACCOUNT_ORDERS_CONFLICT")

        def recheck():
            with self.lock:
                if (self.position_revision != revision or self.external_activity
                        or not _fresh(positions.completed_at) or not _fresh(orders.completed_at)):
                    raise RuntimeError("PAPER_RELEASE_SHUTDOWN_EXTERNAL_INVENTORY_UNCERTAIN")

        recheck()
        return recheck

    def _scope(self, client):
        if (client is None or not client.is_connected()
                or tuple(client._managed_accounts) != (self.expected_account,)):
            raise RuntimeError("PAPER_RELEASE_NATIVE_SCOPE_UNAVAILABLE")
        return (client, client.client_id, client._position_connection_epoch,
                getattr(client, "_managed_accounts_generation", 0))

    def _check(self, client, engine, now, *, require_recovery=True):
        if self.attempted:
            raise RuntimeError("PAPER_RELEASE_ENTRY_ATTEMPT_USED")
        if self.rejection:
            raise RuntimeError(self.rejection)
        if (engine._native_quarantined or engine._failsafe_block_new_entries
                or (require_recovery and not engine.startup_recovery_complete())):
            raise RuntimeError("PAPER_RELEASE_RECOVERY_NOT_CLEAR")
        window = covered_opening_window(now)
        if window is None or window.phase != "RTH_OPEN":
            raise RuntimeError("PAPER_RELEASE_REVIEWED_OPENING_REQUIRED")
        if self.entry_fee_ceiling is not None:
            self.entry_fee_ceiling.require_rth_close(window.current_close)
        try:
            scope = self._scope(client)
        except RuntimeError:
            if self.scope is None:
                raise
            scope = None
        if self.scope is not None and scope != self.scope:
            self.rejection = "PAPER_RELEASE_NATIVE_SCOPE_CHANGED"
            raise RuntimeError(self.rejection)
        return scope

    def check_start(self, client, engine, now, *, require_recovery=True, final_entry=False):
        # Do not hold the callback lock across broker reads.
        with self.lock:
            if self._refreshing:
                raise RuntimeError("PAPER_RELEASE_REFRESH_IN_PROGRESS")
            self._refreshing = True
        complete = False
        try:
            result = self._read_start(client, engine, now, require_recovery=require_recovery,
                                      final_entry=final_entry)
            complete = True
            return result
        finally:
            with self.lock:
                if not complete:
                    self._failed_refreshes += 1
                self._refreshing = False

    def _read_start(self, client, engine, now, *, require_recovery, final_entry):
        scope = self._check(client, engine, now, require_recovery=require_recovery)
        if self.scope is None:
            client.register_reconciliation_callback(self._observe)
            if self.journal is not None:
                from src.core.ross_paper_focus import PaperFocus
                client._ross_paper_journal = self.journal
                self.focus_streams = PaperFocus(self)
            self.scope = scope
        all_orders = None
        # A clean position snapshot can coexist with another client's working order.
        if not require_recovery or final_entry:
            all_orders = self.observe_account_orders(client)
            if all_orders.rows:
                self.rejection = "PAPER_RELEASE_ACCOUNT_ORDERS_PRESENT"
                raise RuntimeError(self.rejection)
        positions = collect_broker_position_snapshot(
            client, as_of=now, config=PositionTruthConfig(broker_required=True, run_mode=RunMode.PAPER))
        if positions.status != "COMPLETE" or positions.account != self.expected_account:
            raise RuntimeError("PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE")
        if self.external_inventory is not None:
            managed, matches = self.external_inventory.partition(positions)
            if not matches or managed or positions.scope_identity != scope[1:]:
                self.rejection = "PAPER_RELEASE_EXTERNAL_INVENTORY_MISMATCH"
                raise RuntimeError(self.rejection)
        elif positions.scope_identity != scope[1:]:
            raise RuntimeError("PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE")
        elif positions:
            self.rejection = "PAPER_RELEASE_START_NOT_FLAT"
            raise RuntimeError(self.rejection)
        try:
            orders = client.openOrders(require_complete=True)
        except (AcquisitionCancelled, AcquisitionDeadlineExceeded):
            raise
        except RuntimeError:
            self.rejection = "PAPER_RELEASE_CURRENT_CLIENT_ORDERS_UNAVAILABLE"
            raise RuntimeError(self.rejection) from None
        # The strict IBKR adapter returns a list. Missing/falsey data cannot certify flatness.
        if type(orders) is not list:
            self.rejection = "PAPER_RELEASE_CURRENT_CLIENT_ORDERS_UNAVAILABLE"
            raise RuntimeError(self.rejection)
        if orders:
            self.rejection = "PAPER_RELEASE_CURRENT_CLIENT_ORDERS_PRESENT"
            raise RuntimeError(self.rejection)
        self._check(client, engine, datetime.now(timezone.utc), require_recovery=require_recovery)
        if all_orders is not None and not _fresh(all_orders.completed_at):
            raise RuntimeError("PAPER_RELEASE_ALL_ORDERS_UNAVAILABLE")
        if not _fresh(positions.completed_at):
            raise RuntimeError("PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE")
        if final_entry and all_orders is not None:
            self._account_orders_observed_at = all_orders.completed_at
        return positions

    def authorize(self, request, client, contract, order, now, engine):
        entry_terms = _paper_entry_terms(request, contract, order, self.expected_account)
        if entry_terms is None:
            raise RuntimeError("PAPER_RELEASE_REQUIRES_STANDALONE_ABCD_ONE_SHARE")
        planned = Decimal(str(entry_terms.limit)) - Decimal(str(entry_terms.stop))
        from src.core.ross_paper_journal import current_journal
        recording = self.journal
        if current_journal.get() is not None and current_journal.get() is not recording:
            raise RuntimeError("PAPER_RELEASE_RECORDING_SCOPE_REQUIRED")
        if recording is not None and planned > PAPER_MAX_INITIAL_RISK_USD:
            recording.record("ENTRY_RISK_BLOCKED", symbol=entry_terms.symbol,
                             planned_usd=str(planned), cap_usd=str(PAPER_MAX_INITIAL_RISK_USD))
            raise RuntimeError("PAPER_RELEASE_INITIAL_RISK_EXCEEDED")
        with self.lock:
            failures = self._failed_refreshes
        positions = self.check_start(client, engine, now, final_entry=True)
        if _paper_entry_terms(request, contract, order, self.expected_account) != entry_terms:
            raise RuntimeError("PAPER_RELEASE_ENTRY_TERMS_CHANGED")
        if self.journal is not None:
            self.journal.record("ENTRY_REVIEW", symbol=entry_terms.symbol, con_id=entry_terms.con_id,
                                family="ABCD", quantity=1, stop=entry_terms.stop, limit=entry_terms.limit)
        orders_observed_at = self._account_orders_observed_at
        # All downstream decisions use the already-validated immutable snapshot.
        # Never re-read a mutable IB contract between fingerprint checks.
        con_id = entry_terms.con_id
        symbol = entry_terms.symbol
        if self.external_inventory is not None:
            if (con_id in dict(self.external_inventory.quantities)
                    or symbol.upper() in positions):
                raise RuntimeError("PAPER_RELEASE_ENTRY_CONTRACT_OCCUPIED")
        def consume():
            with self.lock:
                checkpoint()
                self._check(client, engine, datetime.now(timezone.utc))
                if self._refreshing:
                    raise RuntimeError("PAPER_RELEASE_REFRESH_IN_PROGRESS")
                if failures != self._failed_refreshes:
                    raise RuntimeError("PAPER_RELEASE_REFRESH_FAILED")
                if not _fresh(orders_observed_at):
                    raise RuntimeError("PAPER_RELEASE_ALL_ORDERS_UNAVAILABLE")
                if not _fresh(positions.completed_at):
                    raise RuntimeError("PAPER_RELEASE_POSITION_TRUTH_UNAVAILABLE")
                if _paper_entry_terms(request, contract, order, self.expected_account) != entry_terms:
                    raise RuntimeError("PAPER_RELEASE_ENTRY_TERMS_CHANGED")
                if self.journal is not recording:
                    raise RuntimeError("PAPER_RELEASE_RECORDING_SCOPE_REQUIRED")
                if self.journal is not None and (self.journal.failed or self.journal.closed):
                    raise RuntimeError("PAPER_RECORDING_UNAVAILABLE")
                self._entry_con_id = con_id
                self.attempted = True
        return consume
