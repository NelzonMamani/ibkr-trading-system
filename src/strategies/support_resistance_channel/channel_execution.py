"""Fund and manage support/resistance channel replay positions."""
from src.strategies.common.breakout_replay_store import BreakoutReplayStore
from src.strategies.common.equity_replay_store import BorrowLocate
from .strategy_policy_v2 import POLICY_V2


class ChannelStore(BreakoutReplayStore):
    strategy_name = "SupportResistanceChannelStrategy"
    event_key = "channel_branch"
    failure_level_key = "channel_failure_level"
    policy = POLICY_V2
