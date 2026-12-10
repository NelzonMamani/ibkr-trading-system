"""Fund and manage one intraday rotation using observable equity quotes."""

from src.strategies.common.equity_replay_store import EquityReplayStore
from src.strategies.common.intraday_replay import aware_time, positive_number

from .strategy_policy_v2 import POLICY_V2


class RangeFadeStore(EquityReplayStore):
    strategy_name = "RangeBoundFadeStrategy"
    event_key = "box_setup_family_id"
    policy = POLICY_V2

    def __init__(self, path, *, cash):
        super().__init__(path, cash=cash)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS fade_rotation (
                decision TEXT PRIMARY KEY, near_rail REAL NOT NULL, far_rail REAL NOT NULL,
                first_remaining INTEGER NOT NULL, first_triggered INTEGER NOT NULL)""")

    def enter(self, intent, quote, **kwargs):
        data = getattr(intent, "setup_metadata", None)
        if not isinstance(data, dict):
            return 0
        lower, upper = data.get("range_lower"), data.get("range_upper")
        bid, ask = getattr(quote, "bid", None), getattr(quote, "ask", None)
        if not all(positive_number(v) for v in (lower, upper, bid, ask)) or not lower < bid <= ask < upper:
            return 0
        return super().enter(intent, quote, **kwargs)

    def _entry_price_allowed(self, intent, price, fee):
        metadata = intent.setup_metadata
        lower = metadata.get("range_lower")
        upper = metadata.get("range_upper")
        minimum = metadata.get("replay_minimum_target_r")
        if not all(positive_number(v) for v in (lower, upper, minimum)) or not lower < price < upper:
            return False
        target = intent.take_profit_price
        if not lower <= target <= upper:
            return False
        risk = abs(price - intent.stop_loss_price) + 2 * fee
        reward = abs(target - price) - 2 * fee
        return reward >= minimum * risk

    def _record_entry(self, db, intent, quantity):
        lower, upper = (intent.setup_metadata[k] for k in ("range_lower", "range_upper"))
        near, far = (lower, upper) if intent.direction == "LONG" else (upper, lower)
        db.execute("INSERT INTO fade_rotation VALUES (?, ?, ?, ?, 0)",
                   (intent.decision_id, near, far, (quantity + 1) // 2))

    def _exit_quantity(self, db, position, reason, depth, price, stamp):
        decision = position["decision"]
        short = position["side"] == "SHORT"
        qty = position["qty"]
        rotation = db.execute("SELECT * FROM fade_rotation WHERE decision=?", (decision,)).fetchone()
        # Latch terminal exits across quote replays, partial fills and restarts.
        if reason and reason != "TARGET":
            return min(qty, depth), reason
        if short and stamp >= aware_time(position["borrow_end"]):
            return min(qty, depth), "BORROW_EXPIRY"
        if stamp >= aware_time(position["deadline"]):
            return min(qty, depth), "WINDOW_END"
        escaped = price > rotation["near_rail"] if short else price < rotation["near_rail"]
        if escaped:
            return min(qty, depth), "RANGE_LOST"
        crossed = price <= rotation["far_rail"] if short else price >= rotation["far_rail"]
        if crossed:
            return min(qty, depth), "OPPOSITE_RAIL"
        remaining = rotation["first_remaining"]
        if remaining and (reason == "TARGET" or rotation["first_triggered"]):
            fill = min(remaining, depth)
            db.execute("UPDATE fade_rotation SET first_remaining=?, first_triggered=1 WHERE decision=?",
                       (remaining - fill, decision))
            return fill, None
        return 0, None
