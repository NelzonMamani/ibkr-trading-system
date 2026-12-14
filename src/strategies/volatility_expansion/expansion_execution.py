"""Finance a simulated expansion trade only while its executable breakout holds."""
from dataclasses import replace

from src.models.data_models import TradeIntent
from src.strategies.common.breakout_replay_store import BreakoutReplayStore
from src.strategies.common.intraday_replay import positive_number

from .strategy_policy_v2 import POLICY_V2


_LEGACY_LEVELS = {
    "SF_BULL_FLAG": "flag_resistance",
    "SF_TIGHT_FLAG": "flag_resistance",
    "SF_COMPRESSION_COIL": "coil_high",
    "SF_RANGE_EXPANSION": "range_high",
    "SF_VOLATILITY_EXPANSION": "prior_hod",
    "SF_VOLATILITY_SQUEEZE": "prior_hod",
}


class ExpansionStore(BreakoutReplayStore):
    strategy_name = "VolatilityExpansionStrategy"
    event_key = "expansion_method"
    failure_level_key = "expansion_trigger"
    policy = POLICY_V2

    def enter(self, intent, quote, **kwargs):
        if not isinstance(intent, TradeIntent) or not isinstance(intent.setup_metadata, dict):
            return 0
        data = intent.setup_metadata
        # Older strategy-runner receipts retain their original per-family anchor names.
        if self.event_key not in data:
            field = _LEGACY_LEVELS.get(intent.setup_family_id)
            if field is None or field not in data or intent.direction != "LONG":
                return 0
            data = {**data, self.event_key: intent.pattern_name, self.failure_level_key: data[field],
                    "replay_minimum_target_r": data.get("replay_target_r")}
            intent = replace(intent, setup_metadata=data)
        trigger = data.get(self.failure_level_key)
        bid, ask = getattr(quote, "bid", None), getattr(quote, "ask", None)
        stop = intent.stop_loss_price
        if not all(positive_number(v) for v in (stop, trigger, bid, ask)):
            return 0
        if intent.direction == "LONG" and not stop < trigger < bid:
            return 0
        if intent.direction == "SHORT" and not ask < trigger < stop:
            return 0
        return super().enter(intent, quote, **kwargs)
