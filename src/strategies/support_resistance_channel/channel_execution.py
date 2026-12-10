"""Intraday channel simulation with bounded whole-share entry and one-time scaling exits."""
from src.strategies.common.equity_replay_store import BorrowLocate, EquityReplayStore
from src.strategies.common.intraday_replay import aware_time, positive_number
from .strategy_policy_v2 import POLICY_V2


class ChannelStore(EquityReplayStore):
    strategy_name = "SupportResistanceChannelStrategy"
    event_key = "channel_branch"
    policy = POLICY_V2

    def __init__(self, path, *, cash):
        super().__init__(path, cash=cash)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS channel_management (
                decision TEXT PRIMARY KEY, failure REAL, target_taken INTEGER DEFAULT 0,
                failure_taken INTEGER DEFAULT 0, pending TEXT, remaining INTEGER DEFAULT 0,
                prior_mark REAL, last_mark REAL)""")

    def _entry_price_allowed(self, intent, price, fee):
        minimum = intent.setup_metadata.get("replay_minimum_target_r")
        risk = abs(price - intent.stop_loss_price) + 2 * fee
        reward = abs(intent.take_profit_price - price) - 2 * fee
        return positive_number(minimum) and reward >= minimum * risk

    def _record_entry(self, db, intent, quantity):
        data = intent.setup_metadata
        failure = data.get("channel_failure_level")
        if not positive_number(failure):
            failure = None
        db.execute("INSERT INTO channel_management(decision,failure) VALUES (?,?)",
                   (intent.decision_id, failure))

    def _exit_quantity(self, db, position, reason, depth, price, stamp):
        decision = position["decision"]
        short = position["side"] == "SHORT"
        qty = position["qty"]
        state = db.execute("SELECT * FROM channel_management WHERE decision=?", (decision,)).fetchone()
        if short and stamp >= aware_time(position["borrow_end"]):
            reason = reason if reason == "STOP" else "BORROW_EXPIRY"
        if stamp >= aware_time(position["deadline"]) and reason not in ("STOP", "BORROW_EXPIRY"):
            reason = "WINDOW_END"
        if reason in ("STOP", "WINDOW_END", "BORROW_EXPIRY"):
            return min(qty, depth), reason

        # A pivot in executable marks is known only after a third, later mark.
        prior, last = state["prior_mark"], state["last_mark"]
        if state["target_taken"] and prior is not None and last is not None:
            pivot = prior < last > price if short else prior > last < price
            tighter = price < last < position["stop"] if short else price > last > position["stop"]
            if pivot and tighter:
                db.execute("UPDATE p11_trade SET stop=? WHERE decision=?", (last, decision))
        db.execute("UPDATE channel_management SET prior_mark=last_mark,last_mark=? WHERE decision=?",
                   (price, decision))

        pending, remaining = state["pending"], state["remaining"]
        if pending is None:
            failure = state["failure"]
            failed = failure is not None and (price >= failure if short else price <= failure)
            if failed and not state["failure_taken"]:
                pending = "FAILURE"
            elif reason == "TARGET" and not state["target_taken"]:
                pending = "TARGET"
            else:
                return 0, None
            remaining = (qty + 1) // 2

        fill = min(qty, depth, remaining)
        remaining -= fill
        db.execute("""UPDATE channel_management SET pending=?,remaining=?,
                      target_taken=MAX(target_taken,?),failure_taken=MAX(failure_taken,?)
                      WHERE decision=?""",
                   (pending if remaining else None, remaining, int(pending == "TARGET" and not remaining),
                    int(pending == "FAILURE" and not remaining), decision))
        return fill, None
