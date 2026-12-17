"""Offline transfers of settled strategy budgets. No security positions or broker orders."""
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from math import fsum, isclose, isfinite
import json
import sqlite3

SLEEVES = frozenset(f"P{i:02d}" for i in range(1, 20))


@dataclass(frozen=True)
class SleeveMark:
    sleeve: str
    nav: float
    available: float
    as_of: datetime
    owner: str
    pnl: float = 0


@dataclass(frozen=True)
class SleeveBook:
    cash: float
    balances: tuple = ()
    fees: float = 0
    last_at: datetime | None = None


@dataclass(frozen=True)
class Transfer:
    sleeve: str
    amount: float
    cost: float


def _number(value):
    if type(value) not in (float, int):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _clock(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _weight(value):
    return _number(value) and 0 <= value <= 1


def rebalance(book, targets, marks, *, as_of, drift_band=.01, turnover_limit=.25,
              sleeve_cap=.35, cost_bps=0, forced_exit=(), retain=()):
    """Transfer dollar budgets against marks at a single instant.

    Turnover is the sum of absolute transfers divided by opening total equity.
    Forced withdrawals bypass the discretionary turnover limit, but can use only
    the sleeve's settled, unencumbered capital. Cash left over stays unallocated.
    """
    if (not isinstance(book, SleeveBook) or not _clock(as_of)
            or not _number(book.cash) or book.cash < 0 or not _number(book.fees) or book.fees < 0
            or (book.last_at is not None and (not _clock(book.last_at) or as_of <= book.last_at))
            or not isinstance(targets, dict) or not isinstance(marks, (tuple,list))
            or not all(_weight(n) for n in (drift_band,turnover_limit,sleeve_cap))
            or not _number(cost_bps) or not 0 <= cost_bps < 10000):
        raise ValueError("invalid or out-of-sequence budget decision")
    prior = dict(book.balances)
    if (len(prior) != len(book.balances) or prior.keys()-SLEEVES or targets.keys()-SLEEVES
            or any(not _number(n) or n < 0 for n in prior.values())
            or any(not _weight(w) or w > sleeve_cap for w in targets.values())
            or fsum(targets.values()) > 1+1e-12):
        raise ValueError("invalid sleeve or target weights")
    forced = set(forced_exit)
    required = prior.keys() | targets.keys()
    if forced-required or any(targets.get(key, 0) != 0 for key in forced):
        raise ValueError("forced exit requires an owned or targeted sleeve and zero weight")
    retained = set(retain)
    if retained-required or retained & forced:
        raise ValueError("invalid preserved sleeve")
    by_id = {}
    for mark in marks:
        if (not isinstance(mark, SleeveMark) or mark.sleeve not in required or mark.sleeve in by_id
                or mark.owner != mark.sleeve or not _clock(mark.as_of) or mark.as_of != as_of
                or not all(_number(v) for v in (mark.nav, mark.available, mark.pnl))
                or not 0 <= mark.available <= mark.nav
                or (not prior.get(mark.sleeve,0) and mark.pnl != 0)
                or not isclose(mark.nav, prior.get(mark.sleeve,0)+mark.pnl, rel_tol=1e-12, abs_tol=1e-9)):
            raise ValueError("unreconciled or conflicting sleeve mark")
        by_id[mark.sleeve] = mark
    if by_id.keys() != required:
        raise ValueError("missing sleeve marks")

    balances = {s:m.nav for s,m in by_id.items()}
    equity = book.cash + fsum(balances.values())
    cash, fee_rate = book.cash, cost_bps/10000
    transfers = []

    def transfer(s, amount):
        nonlocal cash
        if not amount:
            return
        cost = abs(amount)*fee_rate
        cash -= amount+cost
        balances[s] += amount
        transfers.append(Transfer(s, amount, cost))

    targets_usd = {s:equity*targets.get(s,0) for s in sorted(required)}
    sales = {}
    purchases = {}
    for s,target in targets_usd.items():
        if s in retained:
            continue
        delta = target - balances[s]
        if s in forced:
            transfer(s, -by_id[s].available)
        elif abs(delta) > equity*drift_band:
            if delta < 0:
                sales[s] = min(-delta, by_id[s].available)
            else:
                purchases[s] = delta

    remaining = equity*turnover_limit
    sale_total = fsum(sales.values())
    sale_scale = min(1., remaining/sale_total) if sale_total else 0
    for s,requested in sales.items():
        transfer(s, -requested*sale_scale)
    remaining = max(0, remaining-sale_total*sale_scale)
    buy_total = fsum(purchases.values())
    capacity = min(cash/(1+fee_rate), remaining, buy_total)
    # Reserve fees for all proposed purchases before calculating per-sleeve room.
    floor_equity = equity - fsum(t.cost for t in transfers) - fee_rate*capacity
    buy_scale = capacity/buy_total if buy_total else 0
    for s,requested in purchases.items():
        transfer(s, min(requested*buy_scale, max(0., sleeve_cap*floor_equity-balances[s])))
    if cash < -1e-8:
        raise ValueError("reallocation exceeded settled cash")
    return (SleeveBook(max(0., cash), tuple(sorted((s,b) for s,b in balances.items() if b>0)),
                       book.fees + fsum(t.cost for t in transfers), as_of), tuple(transfers))


def _encode(obj):
    def serialize(value):
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc).isoformat()
        return asdict(value)
    return json.dumps(obj, default=serialize, sort_keys=True, allow_nan=False, separators=(",",":"))


def _restore(encoded):
    value = json.loads(encoded)
    value['balances'] = tuple(tuple(it) for it in value['balances'])
    if value['last_at']:
        value['last_at'] = datetime.fromisoformat(value['last_at'])
    return SleeveBook(**value)


def persist_rebalance(path, decision_id, initial_book, targets, marks, *, permission_ends=None, **controls):
    """Atomically persist allocations, fees and instructions. Exact retries replay their receipt."""
    if type(decision_id) is not str or not decision_id.strip():
        raise ValueError("missing allocation decision identifier")
    stamp = controls.get('as_of')
    if not _clock(stamp):
        raise ValueError('missing allocation time')
    permissions = {s:stamp+timedelta(days=1) for s,w in targets.items() if w>0}
    if permission_ends is not None:
        if not isinstance(permission_ends,dict) or permissions.keys()-permission_ends.keys():
            raise ValueError('missing child permissions')
        for s in permissions:
            expiry = permission_ends[s]
            if not _clock(expiry) or expiry <= stamp:
                raise ValueError('expired child permission')
            permissions[s] = min(expiry,permissions[s])
    request = _encode([targets, sorted(marks,key=lambda m:m.sleeve),controls,permissions])
    origin = _encode(initial_book)
    with closing(sqlite3.connect(path,timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS p20_book (id INTEGER PRIMARY KEY CHECK(id=1), "
                   "origin TEXT NOT NULL,state TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS p20_receipt (decision TEXT PRIMARY KEY, "
                   "request TEXT NOT NULL,state TEXT NOT NULL,transfers TEXT NOT NULL)")
        row = db.execute("SELECT origin,state FROM p20_book WHERE id=1").fetchone()
        if row and row[0] != origin:
            raise ValueError("conflicting starting capital")
        previous = db.execute("SELECT request,state,transfers FROM p20_receipt WHERE decision=?",
                              (decision_id,)).fetchone()
        if previous:
            if previous[0] != request:
                raise ValueError("conflicting duplicate decision")
            return _restore(previous[1]), tuple(Transfer(**v) for v in json.loads(previous[2]))
        from .child_budget import schema, committed, settled_child_pnl
        schema(db)
        # SQLite julianday loses sub-millisecond ordering. Compare the stored
        # aware clocks directly before cancelling any child reservations.
        actions = db.execute("SELECT last_at FROM p20_child")
        if any(datetime.fromisoformat(last_at) > stamp for (last_at,) in actions):
            raise ValueError("budget predates a child action")
        # Cancel outstanding synthetic buys before recalling unused cash. Filled
        # lots and unsettled sale proceeds remain encumbered under the same lock.
        for mark in marks:
            if not targets.get(mark.sleeve,0):
                db.execute("UPDATE p20_child SET remaining=0 WHERE sleeve=?", (mark.sleeve,))
        realized = settled_child_pnl(db, controls["as_of"])
        restricted = [replace(m, pnl=m.pnl+realized.get(m.sleeve,0),
                              available=min(m.available,max(0.,m.nav-committed(db,m.sleeve)))) for m in marks]
        new, moves = rebalance(_restore(row[1]) if row else initial_book, targets, restricted, **controls)
        flow = {m.sleeve:m.amount for m in moves}
        db.execute("DELETE FROM p20_capacity")
        db.execute("DELETE FROM p20_permission")
        db.executemany("INSERT INTO p20_permission VALUES (?,?)",[(s,t.isoformat()) for s,t in permissions.items()])
        post_cost_equity = new.cash + fsum(v for _,v in new.balances)
        for mark in marks:
            # Even when the turnover limit delays withdrawing cash, a lower
            # target immediately caps the child spending authority. Existing
            # filled equity lots cannot be cancelled.
            authority = min(max(0.,mark.available+flow.get(mark.sleeve,0)),
                            post_cost_equity*targets.get(mark.sleeve,0))
            if committed(db,mark.sleeve) > authority:
                db.execute("UPDATE p20_child SET remaining=0 WHERE sleeve=?", (mark.sleeve,))
            db.execute("INSERT INTO p20_capacity VALUES (?,?,?,?)",(mark.sleeve,
                       authority,new.last_at.isoformat(),
                       int(targets.get(mark.sleeve,0)>0)))
        encoded = _encode(new)
        db.execute("INSERT OR REPLACE INTO p20_book VALUES (1,?,?)", (origin,encoded))
        db.execute("INSERT INTO p20_receipt VALUES (?,?,?,?)",(decision_id,request,encoded,_encode(moves)))
        return new, moves
