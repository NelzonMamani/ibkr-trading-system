"""Transactional, single-portfolio checkpoints for synthetic rotation replay."""
from contextlib import closing
from datetime import datetime
import json
from math import isfinite
import sqlite3

from .portfolio import RotationBook, rebalance_rotation


class RotationStore:
    """One local file per modeled book. All holdings and fills commit together."""

    def __init__(self, path, *, initial_cash):
        if type(initial_cash) not in (int, float) or not isfinite(initial_cash) or initial_cash < 0:
            raise ValueError("invalid initial cash")
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS p16_book (id INTEGER PRIMARY KEY CHECK(id=1), "
                       "initial_cash REAL, cash REAL, holdings TEXT, decision TEXT, unsettled TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS p16_cycle (decision TEXT PRIMARY KEY, fills TEXT, unfilled TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS p16_execution_clock (decision TEXT PRIMARY KEY, as_of TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO p16_book VALUES (1, ?, ?, '[]', NULL, '[]')",
                       (initial_cash, initial_cash))
            if db.execute("SELECT initial_cash FROM p16_book").fetchone()[0] != initial_cash:
                raise ValueError("existing rotation book uses different initial capital")

    @staticmethod
    def _book(db):
        cash, holdings, decision, unsettled = db.execute("SELECT cash, holdings, decision, unsettled FROM p16_book WHERE id=1").fetchone()
        clock = db.execute("SELECT as_of FROM p16_execution_clock WHERE decision=?", (decision,)).fetchone()
        return RotationBook(cash, tuple(tuple(item) for item in json.loads(holdings)),
                            datetime.fromisoformat(decision) if decision else None,
                            tuple((datetime.fromisoformat(t) if t else None, value)
                                  for t, value in json.loads(unsettled)),
                            datetime.fromisoformat(clock[0]) if clock else None)

    def book(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._book(db)

    def rebalance(self, ranked, quotes, **controls):
        return self._commit_cycle(lambda book: rebalance_rotation(book, ranked, quotes, **controls))

    def execute_selection(self, selection, quotes, **controls):
        from .rotation_research import execute_rotation
        return self._commit_cycle(lambda book: execute_rotation(selection, book, quotes, **controls))

    def _commit_cycle(self, apply):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            result = apply(self._book(db))
            decision = result.book.last_ranked_at.isoformat()
            db.execute("INSERT INTO p16_execution_clock VALUES (?,?)",
                       (decision, result.book.last_as_of.isoformat()))
            fills = [(f.con_id, f.shares, f.price, f.fee) for f in result.fills]
            db.execute("INSERT INTO p16_cycle VALUES (?,?,?)",
                       (decision, json.dumps(fills), json.dumps(result.unfilled)))
            db.execute("UPDATE p16_book SET cash=?, holdings=?, decision=?, unsettled=? WHERE id=1",
                       (result.book.cash, json.dumps(result.book.holdings), decision,
                        json.dumps([(t.isoformat() if t else None, v) for t, v in result.book.unsettled])))
            return result
