"""Atomic single-issuer SIM campaign state and fill ledger, using the rotation-store pattern."""
from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, timezone
import json
import sqlite3
from math import isfinite

from .quality_portfolio import QualityBook, step_quality_book

from .quality_replay import QualityPosition, open_quality, review_quality


def _restore_position(values):
    for key in ('entered_at', 'last_quote_at', 'last_decision'):
        values[key] = datetime.fromisoformat(values[key])
    if values.get('last_assessed_at') is not None:
        values['last_assessed_at'] = datetime.fromisoformat(values['last_assessed_at'])
    return QualityPosition(**values)


class QualityStore:
    """One file per synthetic campaign. A fully exited campaign remains closed."""
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS p19_campaign (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS p19_campaign_fills "
                       "(seq INTEGER PRIMARY KEY, contract INTEGER, stamp TEXT, shares INTEGER, cash_change REAL)")

    @staticmethod
    def _read(db):
        record = db.execute("SELECT state FROM p19_campaign WHERE id=1").fetchone()
        if record is None:
            return None
        return _restore_position(json.loads(record[0]))

    def position(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._read(db)

    def enter(self, intent, quote, **controls):
        return self._apply(lambda old: old if old is not None else open_quality(intent, quote, **controls))

    def review(self, quote, **controls):
        return self._apply(lambda old: review_quality(old, quote, **controls) if old is not None else None)

    def _apply(self, operate):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db)
            new = operate(old)
            if new == old:
                return old
            qty = new.shares - (old.shares if old else 0)
            if qty:
                delta = new.cash - (old.cash if old else new.starting_cash)
                db.execute("INSERT INTO p19_campaign_fills (contract,stamp,shares,cash_change) VALUES (?,?,?,?)",
                           (new.con_id, new.last_quote_at.isoformat(), qty, delta))
            values = asdict(new)
            db.execute("INSERT OR REPLACE INTO p19_campaign VALUES (1,?)",
                       (json.dumps(values, default=lambda t: t.isoformat(), allow_nan=False, sort_keys=True),))
            return new


def _encode_book(book):
    return json.dumps(asdict(book), default=lambda t: t.isoformat(), allow_nan=False, sort_keys=True)


class QualityBookStore:
    """Transactions cover holdings, account cash, loss lock, settlements and execution receipts."""
    def __init__(self, path, *, initial_cash):
        if type(initial_cash) not in (int,float) or not isfinite(initial_cash) or initial_cash <= 0:
            raise ValueError('invalid initial quality-account cash')
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS p19_book (id INTEGER PRIMARY KEY CHECK(id=1), "
                       "initial_cash REAL NOT NULL, state TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS p19_book_receipt "
                       "(contract INTEGER, assessed TEXT, shares INTEGER, cash_change REAL, "
                       "PRIMARY KEY(contract, assessed))")
            db.execute("INSERT OR IGNORE INTO p19_book VALUES (1,?,?)",
                       (initial_cash,_encode_book(QualityBook(initial_cash))))
            if db.execute("SELECT initial_cash FROM p19_book WHERE id=1").fetchone()[0] != initial_cash:
                raise ValueError('stored account has different initial cash')

    @staticmethod
    def _read(db):
        values = json.loads(db.execute("SELECT state FROM p19_book WHERE id=1").fetchone()[0])
        values['campaigns'] = tuple(_restore_position(p) for p in values['campaigns'])
        values['settlements'] = tuple((datetime.fromisoformat(t) if t else None, n)
                                      for t,n in values['settlements'])
        if values['last_execution']:
            values['last_execution'] = datetime.fromisoformat(values['last_execution'])
        if values['day']:
            values['day'] = date.fromisoformat(values['day'])
        return QualityBook(**values)

    def book(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._read(db)

    def step(self, quotes, *, con_id=None, as_of, **controls):
        if (con_id is not None and (type(con_id) is not int or con_id <= 0) or not isinstance(as_of,datetime)
                or as_of.utcoffset() is None):
            raise ValueError('invalid portfolio receipt')
        key = (con_id or 0,as_of.astimezone(timezone.utc).isoformat())
        with closing(sqlite3.connect(self.path,timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = self._read(db)
            if db.execute("SELECT 1 FROM p19_book_receipt WHERE contract=? AND assessed=?",key).fetchone():
                return old
            new = step_quality_book(old,quotes,con_id=con_id,as_of=as_of,**controls)
            def shares(book):
                return next((p.shares for p in book.campaigns if p.con_id==con_id),0)
            db.execute("INSERT INTO p19_book_receipt VALUES (?,?,?,?)",
                       (*key, shares(new)-shares(old), new.cash-old.cash))
            db.execute("UPDATE p19_book SET state=? WHERE id=1",(_encode_book(new),))
            return new
