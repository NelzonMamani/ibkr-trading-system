"""P01 in-memory SIM application commands. No order transport or runtime registration.

All money is integer cents. The caller supplies already ranked candidates,
contract resolution, historical inputs, a replay clock and a SIM risk decision.
"""
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from threading import RLock
from math import isfinite

from src.market_data.candidate_identity import CandidateIdentity


def positive(*values):
    return all(type(value) is int and value > 0 for value in values)


def resolved(stock):
    return (isinstance(stock, CandidateIdentity) and positive(stock.con_id)
            and stock.sec_type == "STK" and stock.currency == "USD"
            and bool(stock.symbol) and stock.symbol == stock.symbol.strip().upper())


class Selection:
    """Consume strict rankings. Direct watches use their own subscriptions."""

    def __init__(self):
        self.watch = ()
        self.manual = set()

    @property
    def focus(self):
        return self.watch[:5]

    def refresh(self, ranked):
        unique = {}
        for stock in ranked:
            if not resolved(stock):
                raise ValueError("unresolved ranking")
            if unique.setdefault(stock.key, stock) != stock:
                raise ValueError("conflicting contract metadata")
        self.watch = tuple(unique.values())[:15]

    def pin(self, symbol, resolve, con_id=None):
        symbol = symbol.strip().upper()
        matches = {s for s in resolve(symbol) if resolved(s) and s.symbol == symbol
                   and (con_id is None or s.con_id == con_id)}
        if len(matches) != 1:
            raise ValueError("ambiguous or missing contract")
        stock = matches.pop()
        self.manual.add(stock)
        return stock

    def sources(self, stock):
        return frozenset(name for name, members in (
            ("automatic", self.focus), ("manual", self.manual)) if stock in members)


@dataclass(frozen=True)
class Plan:
    stock: CandidateIdentity
    occurrence: str
    sources: frozenset
    created: int
    expires: int
    trigger: int
    stop: int
    limit: int
    size: int

    @property
    def key(self):
        return self.stock.key, self.occurrence


class SetupMonitor:
    def __init__(self, selection, load_inputs):
        self.selection = selection
        self.load_inputs = load_inputs

    def prepare(self, stock, *, now, expires, limit, size):
        from src.setup_engine.setup_families.micro_pullback import MicroPullbackPattern

        sources = self.selection.sources(stock)
        if not sources or not positive(now, expires, limit, size) or expires <= now:
            return None
        inputs = self.load_inputs(stock, ("1m", "10s"))
        if (inputs.candidate_identity != stock or inputs.symbol != stock.symbol
                or inputs.data_quality_flags or inputs.indicators.ema9 is None
                or not all(inputs.timeframe_candles.get(tf) for tf in ("1m", "10s"))
                or inputs.candles != inputs.timeframe_candles["10s"]):
            return None
        stamp = inputs.observed_at_utc
        if stamp is None or stamp.utcoffset() is None or stamp.timestamp() != now:
            return None
        if not isfinite(inputs.indicators.ema9) or inputs.indicators.ema9 <= 0:
            return None
        # The replay feed timestamps closed bars by start time.
        for tf, seconds in (("1m", 60), ("10s", 10)):
            bars = inputs.timeframe_candles[tf]
            for i, bar in enumerate(reversed(bars)):
                if (bar.timestamp is None or bar.timestamp.utcoffset() is None
                        or bar.timestamp.timestamp() != now - now % seconds - seconds * (i + 1)
                        or not all(isfinite(x) and x > 0 for x in
                                   (bar.open, bar.high, bar.low, bar.close, bar.volume))
                        or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
                    return None
        result = MicroPullbackPattern().evaluate_readiness(inputs)
        if not result.detected:
            return None
        high, low = (Decimal(str(x)) * 100 for x in (result.trigger_level, result.stop_level))
        if not (high.is_finite() and low.is_finite() and 0 < low < high <= limit
                and high == int(high) and low == int(low)):
            return None
        anchor = inputs.candles[-1].timestamp
        return Plan(stock, f"MICRO_PULLBACK:{anchor}", sources, now, expires,
                    int(high), int(low), limit, size)


@dataclass
class Trade:
    plan: Plan
    grant: int
    fills: dict = field(default_factory=dict)
    covered: int = 0
    cancelled: bool = False
    exiting: bool = False
    frozen: bool = False
    closed: bool = False

    @property
    def owned(self):
        return sum(q for q, price, fee in self.fills.values())

    @property
    def pending(self):
        if self.cancelled:
            return 0
        return self.grant - sum(max(0, q) for q, price, fee in self.fills.values())

    @property
    def cost(self):
        return sum(q * price + fee for q, price, fee in self.fills.values())


@dataclass(frozen=True)
class Snapshot:
    stock: CandidateIdentity
    owned: int
    pending: int
    covered: int
    stop: int
    executions: dict


class ActiveTrading:
    """Single SIM account. Keep every accepted request reserved until reconciled."""

    def __init__(self, selection, cash, risk):
        if not positive(cash):
            raise ValueError("SIM cash required")
        self.selection, self.cash, self.risk = selection, cash, risk
        self.lock = RLock()
        self.armed = set()
        self.trades = {}
        self.reasons = {}
        self.seen = set()
        self.disconnected = False

    def disconnect(self):
        """Transfer a detached in-memory SIM checkpoint. Never carry arming across restart."""
        with self.lock:
            self.disconnected = True
            self.armed.clear()
            return deepcopy((self.cash, self.trades, self.seen, self.reasons))

    @classmethod
    def resume_owned(cls, selection, risk, checkpoint, snapshots):
        """Compare every outstanding SIM root before exposing a new account instance."""
        cash, trades, seen, reasons = deepcopy(checkpoint)
        active = {k: t for k, t in trades.items() if not t.closed}
        if set(active) != set(snapshots):
            raise ValueError("unmatched SIM orders")
        for key, t in active.items():
            expected = Snapshot(t.plan.stock, t.owned, t.pending, t.owned,
                                t.plan.stop, t.fills)
            if (t.frozen or t.exiting or t.covered != t.owned or key != t.plan.key
                    or key not in seen or expected != snapshots[key]):
                raise ValueError("unreconciled SIM trade")
        restored = cls(selection, cash, risk)
        restored.trades, restored.seen, restored.reasons = trades, seen, reasons
        return restored

    @property
    def available(self):
        with self.lock:
            return self.cash - sum(t.cost + t.pending * t.plan.limit for t in self.trades.values())

    def start_trading(self, stock):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            if not resolved(stock):
                raise ValueError("unresolved instrument")
            self.armed.add(stock)

    def stop_new_entries(self, stock):
        with self.lock:
            self.armed.discard(stock)
            return [k for k, t in self.trades.items() if t.plan.stock == stock and t.pending]

    def confirm(self, plan, stock, now, price, volume_ok, reason, *, direct=False):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            if stock != plan.stock or not resolved(stock):
                return None
            key = plan.key
            self.reasons.setdefault(key, set()).add(reason)
            if key in self.seen:
                return None
            if not (positive(price, now, plan.size, plan.stop, plan.trigger, plan.limit)
                    and plan.created <= now < plan.expires
                    and plan.stop < price <= plan.limit and plan.stop < plan.trigger <= plan.limit):
                self.seen.add(key)
                return None
            if not direct and (price <= plan.trigger or volume_ok is not True):
                return None
            self.seen.add(key)
            if not direct and (stock not in self.armed or
                               not plan.sources & self.selection.sources(stock)):
                return None
            if any(t.frozen or (not t.closed and t.plan.stock.key == stock.key)
                   for t in self.trades.values()):
                return None
            grant = self.risk(plan, price, self.available)
            if not positive(grant) or grant > plan.size or grant * plan.limit > self.available:
                return None
            self.trades[key] = Trade(plan, grant)
            return key

    def buy_and_manage(self, plan, now, price):
        with self.lock:
            self.stop_new_entries(plan.stock)
            return self.confirm(plan, plan.stock, now, price, False, "direct", direct=True)

    def fill(self, key, stock, execution, quantity, price, fee=0, *, correction=False):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if t.plan.stock != stock:
                return False
            row = (quantity, price, fee)
            old = t.fills.get(execution)
            if old == row:
                return False
            if any(execution in other.fills for other in self.trades.values() if other is not t):
                t.frozen = True
                return False
            if (t.closed or not execution or (old is not None) != correction
                    or type(quantity) is not int or not quantity or not positive(price)
                    or type(fee) is not int or fee < 0
                    or (quantity > 0 and (price > t.plan.limit or (t.cancelled and not old)))
                    or (quantity < 0 and not t.exiting)
                    or (old and old[0] * quantity < 0)):
                t.frozen = True
                return False
            proposed = dict(t.fills)
            proposed[execution] = row
            if (sum(max(0, q) for q, _, _ in proposed.values()) > t.grant
                    or sum(q for q, _, _ in proposed.values()) < 0):
                t.frozen = True
                return False
            t.fills = proposed
            if correction or t.owned != t.covered:
                t.frozen = True
            return True

    def reconcile(self, key, stock, owned, pending, covered, *, verified):
        """Require an independent SIM snapshot, including confirmed cancellations."""
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            if stock != t.plan.stock:
                return False
            t.frozen = True
            if (verified is not True or any(type(n) is not int for n in (owned, pending, covered))
                    or owned != t.owned or pending not in (0, t.pending) or covered != owned):
                return False
            t.covered = covered
            t.cancelled = pending == 0
            t.closed = not (owned or pending)
            t.frozen = False
            return True

    def exit_and_end(self, key):
        with self.lock:
            if self.disconnected:
                raise RuntimeError("disconnected SIM account")
            t = self.trades[key]
            self.stop_new_entries(t.plan.stock)
            if t.pending or t.closed or t.exiting or t.frozen:
                return 0
            t.exiting = True
            return t.owned
