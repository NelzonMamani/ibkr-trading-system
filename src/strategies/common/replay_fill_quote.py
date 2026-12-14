"""Contract-bound execution quotes and board-share depth for offline replays."""
from datetime import datetime, timedelta
from math import floor

from src.domain.market_snapshot import MarketSnapshot
from src.strategies.common.intraday_replay import aware_time, positive_number


def fresh_replay_quote(quote, clock, symbol, con_id):
    if (not isinstance(quote, MarketSnapshot) or not isinstance(clock, datetime) or aware_time(clock) is None
            or quote.symbol != symbol or type(con_id) is not int or con_id <= 0 or quote.con_id != con_id
            or type(quote.con_id) is not int or quote.snapshot_complete is not True or quote.data_quality_flags
            or quote.broker_errors or not positive_number(quote.bid) or not positive_number(quote.ask)
            or quote.bid > quote.ask):
        return False
    market = aware_time(quote.market_timestamp_utc)
    acquired = aware_time(quote.asof_utc)
    return (market is not None and acquired is not None and market <= acquired <= clock
            and clock-market <= timedelta(seconds=5))


def displayed_shares(size):
    return floor(size) if positive_number(size) else 0
