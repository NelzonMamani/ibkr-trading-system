"""One long seasonal SIM trade. Every price comes from a supplied two-sided quote."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import floor, isfinite

from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import aware_time, positive_number


@dataclass(frozen=True)
class SeasonalPosition:
    con_id: int
    symbol: str
    entered_at: datetime
    last_observation: datetime
    window_end: datetime
    entry_price: float
    stop: float
    target: float
    initial_shares: int
    shares: int
    fee_per_share: float
    net_realized: float
    exit_reason: str | None = None


def _known_quote(quote, clock, symbol, con_id):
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


def _depth(size):
    return floor(size) if positive_number(size) else 0


def open_seasonal(intent, quote, *, cash, max_risk, fee_per_share, as_of):
    """Fill at ask. Reserve estimated round-trip fees in the risk budget."""
    if (not isinstance(intent, TradeIntent) or intent.synthetic is not True or intent.direction != "LONG"
            or intent.strategy_name != "TimeBasedSeasonalityStrategy" or not isinstance(intent.setup_metadata, dict)
            or not positive_number(cash) or not positive_number(max_risk)
            or type(fee_per_share) not in (int, float) or not isfinite(fee_per_share) or fee_per_share < 0):
        return None
    facts = intent.setup_metadata
    start, end, decided = (aware_time(facts.get(key)) for key in ("window_start", "window_end", "decision_at"))
    if (any(value is None for value in (start, end, decided))
            or not _known_quote(quote, as_of, intent.symbol, facts.get("con_id"))
            or not start <= decided <= aware_time(quote.market_timestamp_utc) <= as_of < end
            or not positive_number(intent.stop_loss_price) or not positive_number(intent.take_profit_price)
            or not intent.stop_loss_price < quote.bid <= quote.ask < intent.take_profit_price):
        return None
    unit_risk = quote.ask - intent.stop_loss_price + 2 * fee_per_share
    count = min(floor(cash / (quote.ask+fee_per_share)), floor(max_risk / unit_risk), _depth(quote.ask_size))
    if not count:
        return None
    return SeasonalPosition(quote.con_id, quote.symbol, as_of, as_of, end, quote.ask,
                            intent.stop_loss_price, intent.take_profit_price, count, count,
                            fee_per_share, -count*fee_per_share)


def manage_seasonal(position, quote, *, as_of, invalidated=False):
    """Return updated inventory. Unfilled exit shares keep their first exit reason.

    A missing or stale quote cannot book a sale. The caller must supply another
    fresh observation; delayed liquidation can move the realized price past the stop.
    """
    if not isinstance(position, SeasonalPosition) or type(invalidated) is not bool:
        raise ValueError("invalid simulated position or invalidation flag")
    if position.shares == 0:
        return position
    if not _known_quote(quote, as_of, position.symbol, position.con_id):
        return position
    stamp = aware_time(quote.market_timestamp_utc)
    if stamp <= position.last_observation:
        return position
    reason = position.exit_reason
    if reason is None:
        if quote.bid <= position.stop:
            reason = "STOP"
        elif invalidated:
            reason = "INVALIDATION"
        elif stamp >= position.window_end:
            reason = "WINDOW_END"
        elif quote.bid >= position.target:
            reason = "TARGET"
    qty = min(position.shares, _depth(quote.bid_size)) if reason else 0
    return replace(position, last_observation=stamp, exit_reason=reason, shares=position.shares-qty,
                   net_realized=position.net_realized + qty*(quote.bid-position.entry_price-position.fee_per_share))
