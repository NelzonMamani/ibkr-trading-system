"""Transactional two-leg execution receipt ledger for P15 offline simulations.

Use a dedicated simulation database. Reconcile only position quantities independently
attributed to this pair. Account totals can include unrelated holdings.
"""
from contextlib import contextmanager, closing
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
import sqlite3


@dataclass(frozen=True)
class PairState:
    phase: str
    left_position: int
    right_position: int
    left_target: int
    right_target: int
    cash_flow: float
    quarantine_reason: str | None

    @property
    def unwind(self):
        """Residual signed quantities, usable only after open entry orders have terminated."""
        return (-self.left_position, -self.right_position) if self.phase == "EXITING" else (0, 0)


class PairJournal:
    def __init__(self, path):
        self.path = str(path)
        if self.path in ("", ":memory:"):
            raise ValueError("supply a durable database path")
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS p15_pair (
                    pair TEXT PRIMARY KEY, l INTEGER NOT NULL, r INTEGER NOT NULL,
                    lt INTEGER NOT NULL, rt INTEGER NOT NULL,
                    exit_requested INTEGER NOT NULL DEFAULT 0,
                    entry_terminal INTEGER NOT NULL DEFAULT 0,
                    quarantine TEXT);
                CREATE TABLE IF NOT EXISTS p15_verified_flat (
                    pair TEXT PRIMARY KEY REFERENCES p15_pair(pair));
                CREATE TABLE IF NOT EXISTS p15_deadline (
                    pair TEXT PRIMARY KEY REFERENCES p15_pair(pair), deadline_utc TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS p15_reservation (
                    pair TEXT PRIMARY KEY REFERENCES p15_pair(pair),
                    left_notional REAL NOT NULL, right_notional REAL NOT NULL, collateral REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS p15_fill (
                    execution TEXT PRIMARY KEY, pair TEXT NOT NULL REFERENCES p15_pair(pair),
                    contract INTEGER NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL,
                    stage TEXT NOT NULL);
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def _row(conn, pair_id):
        row = conn.execute("SELECT * FROM p15_pair WHERE pair=?", (pair_id,)).fetchone()
        if row is None:
            raise KeyError(pair_id)
        return row

    def _state(self, conn, pair_id):
        row = self._row(conn, pair_id)
        positions = dict(conn.execute(
            "SELECT contract, SUM(quantity) FROM p15_fill WHERE pair=? GROUP BY contract", (pair_id,)))
        left, right = positions.get(row["l"], 0), positions.get(row["r"], 0)
        cash = conn.execute(
            "SELECT TOTAL(-quantity * price) FROM p15_fill WHERE pair=?", (pair_id,)).fetchone()[0]
        if cash is None or not isfinite(cash):
            raise ValueError("nonfinite pair cash flow")
        if row["quarantine"]:
            phase = "QUARANTINED"
        elif row["exit_requested"]:
            if not row["entry_terminal"]:
                phase = "CANCEL_PENDING"
            else:
                phase = "EXITING" if left or right else "FLAT"
        elif (left, right) == (row["lt"], row["rt"]):
            phase = "OPEN"
        else:
            phase = "ENTRY_PARTIAL" if left or right else "ENTRY_PENDING"
        return PairState(phase, left, right, row["lt"], row["rt"], cash, row["quarantine"])

    @staticmethod
    def _quarantine(conn, pair_id, reason):
        conn.execute("UPDATE p15_pair SET quarantine=COALESCE(quarantine,?) WHERE pair=?", (reason, pair_id))

    def create(self, pair_id, left_con_id, right_con_id, left_target, right_target):
        if (not isinstance(pair_id, str) or not pair_id.strip()
                or not all(type(v) is int for v in (left_con_id, right_con_id, left_target, right_target))
                or min(left_con_id, right_con_id) <= 0 or left_con_id == right_con_id
                or left_target * right_target >= 0):
            raise ValueError("invalid pair identity or signed targets")
        binding = (left_con_id, right_con_id, left_target, right_target)
        with self._transaction() as conn:
            if conn.execute("SELECT 1 FROM p15_reservation LIMIT 1").fetchone():
                raise ValueError("use admit for a risk-managed journal")
            conn.execute("INSERT OR IGNORE INTO p15_pair(pair,l,r,lt,rt) VALUES(?,?,?,?,?)",
                         (pair_id, *binding))
            row = self._row(conn, pair_id)
            if tuple(row[key] for key in ("l", "r", "lt", "rt")) != binding:
                raise ValueError("pair identifier already bound")
            return self._state(conn, pair_id)

    def admit(self, pair_id, callback, *, entry_deadline=None):
        """Reserve both legs in the same transaction as creation of their pending lifecycle."""
        from .portfolio_risk import PairAdmission, PairReservation, _valid_reservation

        if not isinstance(pair_id, str) or not pair_id.strip():
            return PairAdmission("INVALID_OPPORTUNITY_ID")
        if entry_deadline is not None and (
                not isinstance(entry_deadline, datetime) or entry_deadline.utcoffset() is None):
            return PairAdmission("INVALID_ENTRY_DEADLINE")
        with self._transaction() as conn:
            if conn.execute("SELECT 1 FROM p15_pair WHERE pair=?", (pair_id,)).fetchone():
                return PairAdmission("OPPORTUNITY_ALREADY_RECORDED")
            active = []
            for row in conn.execute(
                    "SELECT p.*,r.left_notional,r.right_notional,r.collateral FROM p15_pair p "
                    "LEFT JOIN p15_reservation r ON p.pair=r.pair ORDER BY p.pair"):
                phase = self._state(conn, row["pair"]).phase
                if phase == "FLAT" and conn.execute(
                        "SELECT 1 FROM p15_verified_flat WHERE pair=?", (row["pair"],)).fetchone():
                    continue
                if phase == "QUARANTINED":
                    return PairAdmission("QUARANTINED_PORTFOLIO")
                if row["collateral"] is None:
                    return PairAdmission("UNRESERVED_ACTIVE_PAIR")
                active.append(PairReservation(row["l"], row["r"], row["lt"], row["rt"],
                                              row["left_notional"], row["right_notional"], row["collateral"]))
            result = callback(tuple(active))
            if not isinstance(result, PairAdmission):
                raise ValueError("invalid risk response")
            if result.reason != "APPROVED":
                if result.reservation is not None:
                    raise ValueError("contradictory risk response")
                return result
            item = result.reservation
            if not _valid_reservation(item):
                raise ValueError("invalid approved reservation")
            conn.execute("INSERT INTO p15_pair(pair,l,r,lt,rt) VALUES(?,?,?,?,?)",
                         (pair_id, item.left_id, item.right_id, item.left_shares, item.right_shares))
            conn.execute("INSERT INTO p15_reservation VALUES(?,?,?,?)",
                         (pair_id, item.left_notional, item.right_notional, item.collateral))
            if entry_deadline is not None:
                conn.execute("INSERT INTO p15_deadline VALUES(?,?)",
                             (pair_id, entry_deadline.astimezone(timezone.utc).isoformat()))
            return result

    def on_clock(self, pair_id, as_of):
        """Begin cancellation at the persisted deadline for incomplete pair entry."""
        if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone aware")
        with self._transaction() as conn:
            state = self._state(conn, pair_id)
            row = conn.execute("SELECT deadline_utc FROM p15_deadline WHERE pair=?", (pair_id,)).fetchone()
            if (state.phase in ("ENTRY_PARTIAL", "ENTRY_PENDING") and row is not None
                    and as_of >= datetime.fromisoformat(row[0])):
                conn.execute("UPDATE p15_pair SET exit_requested=1 WHERE pair=?", (pair_id,))
                return self._state(conn, pair_id)
            return state

    def state(self, pair_id):
        with self._transaction() as conn:
            return self._state(conn, pair_id)

    def record_fill(self, pair_id, execution_id, con_id, signed_shares, price, phase):
        if (not isinstance(execution_id, str) or not execution_id.strip()
                or type(con_id) is not int or type(signed_shares) is not int or not signed_shares
                or type(price) not in (float, int) or not isfinite(price) or price <= 0
                or phase not in ("ENTRY", "EXIT")):
            raise ValueError("invalid execution receipt")
        binding = (pair_id, con_id, signed_shares, float(price), phase)
        with self._transaction() as conn:
            row = self._row(conn, pair_id)
            existing = conn.execute("SELECT pair,contract,quantity,price,stage FROM p15_fill WHERE execution=?",
                                    (execution_id,)).fetchone()
            if existing is not None:
                if tuple(existing) != binding:
                    for owner in {pair_id, existing["pair"]}:
                        self._quarantine(conn, owner, "CONFLICTING_EXECUTION_ID")
                return self._state(conn, pair_id)
            if con_id not in (row["l"], row["r"]):
                self._quarantine(conn, pair_id, "FOREIGN_CONTRACT")
                return self._state(conn, pair_id)
            before = self._state(conn, pair_id)
            target, position = ((row["lt"], before.left_position) if con_id == row["l"]
                                else (row["rt"], before.right_position))
            conn.execute("DELETE FROM p15_verified_flat WHERE pair=?", (pair_id,))
            conn.execute("INSERT INTO p15_fill VALUES(?,?,?,?,?,?)", (execution_id, *binding))
            if phase == "ENTRY":
                if row["entry_terminal"] or signed_shares * target <= 0 or abs(position+signed_shares) > abs(target):
                    self._quarantine(conn, pair_id, "UNEXPECTED_ENTRY_FILL")
            elif (not row["exit_requested"] or not row["entry_terminal"]
                  or signed_shares * position >= 0 or abs(signed_shares) > abs(position)):
                self._quarantine(conn, pair_id, "UNEXPECTED_EXIT_FILL")
            return self._state(conn, pair_id)

    def request_exit(self, pair_id):
        with self._transaction() as conn:
            self._row(conn, pair_id)
            conn.execute("UPDATE p15_pair SET exit_requested=1 WHERE pair=?", (pair_id,))
            return self._state(conn, pair_id)

    def confirm_entry_orders_terminal(self, pair_id, *, left_terminal, right_terminal):
        """Accept simulation evidence that neither entry order can receive another fill."""
        with self._transaction() as conn:
            row = self._row(conn, pair_id)
            if not row["exit_requested"]:
                raise ValueError("exit must be requested first")
            if left_terminal is True and right_terminal is True:
                conn.execute("UPDATE p15_pair SET entry_terminal=1 WHERE pair=?", (pair_id,))
            return self._state(conn, pair_id)

    def reconcile(self, pair_id, observed_position_mapping):
        """Missing or conflicting pair-owned facts quarantine further modeled actions."""
        with self._transaction() as conn:
            row = self._row(conn, pair_id)
            state = self._state(conn, pair_id)
            expected = {row["l"]: state.left_position, row["r"]: state.right_position}
            if (not isinstance(observed_position_mapping, dict)
                    or any(type(k) is not int or type(v) is not int for k,v in observed_position_mapping.items())
                    or observed_position_mapping != expected):
                self._quarantine(conn, pair_id, "POSITION_MISMATCH")
            elif state.phase == "FLAT":
                conn.execute("INSERT OR IGNORE INTO p15_verified_flat VALUES(?)", (pair_id,))
            return self._state(conn, pair_id)
