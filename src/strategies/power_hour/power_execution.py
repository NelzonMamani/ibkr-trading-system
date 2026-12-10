"""Fund and manage regular-session power-hour entries in the simulated ledger."""
from dataclasses import replace
from datetime import datetime, timedelta

from src.models.data_models import TradeIntent
from src.strategies.common.breakout_replay_store import BreakoutReplayStore
from src.strategies.common.intraday_replay import aware_time, covered_regular_session_window, positive_number

from .strategy_policy_v2 import POLICY_V2


class PowerHourStore(BreakoutReplayStore):
    strategy_name = "PowerHourStrategy"
    event_key = "power_hour_method"
    failure_level_key = "power_hour_trigger"
    policy = POLICY_V2

    def enter(self, intent, quote, **kwargs):
        now = aware_time(kwargs.get("as_of"))
        if now is None or not isinstance(intent, TradeIntent) or not isinstance(intent.setup_metadata, dict):
            return 0
        data = intent.setup_metadata
        window = covered_regular_session_window(now)
        if window is None:
            return 0
        close = window.current_close
        if not close - timedelta(hours=1) <= now < close - timedelta(minutes=1) + datetime.resolution:
            return 0
        if aware_time(data.get("session_close_utc")) != close:
            return 0
        for key in ("opening_cutoff_utc", "window_end"):
            if key in data and aware_time(data[key]) != close:
                return 0
        expiry = aware_time(data.get("replay_entry_expires_at_utc"))
        if "replay_entry_expires_at_utc" in data and (expiry is None or now >= expiry):
            return 0
        if not positive_number(data.get("replay_maximum_hold_seconds")):
            return 0

        method = data.get(self.event_key)
        trigger = data.get(self.failure_level_key)
        if self.event_key not in data:
            # First-generation runner receipts bind either the session or reference high.
            if intent.direction != "LONG":
                return 0
            trigger = data.get("session_high", data.get("reference_high"))
            method = intent.pattern_name
        stop = intent.stop_loss_price
        bid, ask = getattr(quote, "bid", None), getattr(quote, "ask", None)
        if not all(positive_number(v) for v in (stop, trigger, bid, ask)):
            return 0
        if intent.direction == "LONG" and not stop < trigger <= bid:
            return 0
        if intent.direction == "SHORT" and not ask <= trigger < stop:
            return 0
        metadata = {**data, self.event_key: method, self.failure_level_key: trigger,
                    "window_end": close.isoformat(),
                    "replay_minimum_target_r": data.get("replay_minimum_target_r", data.get("replay_target_r"))}
        return super().enter(replace(intent, setup_metadata=metadata), quote, **kwargs)
